"""v1.2.1 permission-bounded parallel writers, integration and recovery.

The model boundary is faked; worktrees, patches and the canonical checkout are
real Git state, so skipped launches, double integration and lost edits are
observable.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


def writer(writer_id, path=None, component=None):
    return {
        "id": writer_id,
        "goal": f"Implement {writer_id}",
        "paths": [path] if path else [],
        "components": [component] if component else [],
        "completion_criteria": f"{writer_id} slice is complete",
        "role": "implementer",
    }


def report(summary="writer complete"):
    return {"contract_version": 2, "status": "complete", "summary": summary,
            "files": [], "tests": [], "evidence": ["writer evidence"],
            "unknowns": [], "blocker": ""}


class ParallelWriterTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def prepare(self, writers, max_writers=3):
        plan = {"contract_version": 2, "status": "complete",
                "summary": "plan", "invariants": ["Keep behavior"],
                "batches": [{"title": "feature", "goal": "change app",
                             "acceptance": ["works"],
                             "checks": [[sys.executable, "-c",
                                         "raise SystemExit(0)"]],
                             "risk": "ordinary",
                             "verification_purpose": None,
                             "repeat_checks": None,
                             "writers": writers}],
                "blocker": "", "required_exploration": {
                    "job_id": "", "scope_satisfied": True}}
        self.state.update({
            "status": "running", "phase": "implement",
            "plan_version": orc.content_hash(plan), "plan_revision": 1,
            "batch_index": 0, "corrections": 0, "correction": "",
            "parallel_permission": {"max_writers": max_writers,
                                    "enabled": max_writers > 1},
            "plan": plan,
            "completed_jobs": [], "failed_jobs": [], "batch_deltas": [],
        })
        orc.save(self.rundir, self.state)
        batch = self.state["plan"]["batches"][0]
        resolved = orc.resolve_parallel_batch(self.state, self.project, batch)
        return batch, resolved

    def fake_model(self, writes, starts=None, fail=None, interrupt=None):
        starts = starts if starts is not None else []
        count = {"n": 0}

        def fake(run_dir, state, cfg, role, kind, prompt, project, **kwargs):
            count["n"] += 1
            writer_id = kwargs.get("assignment")
            starts.append(writer_id)
            project = Path(project)
            if interrupt and writer_id in interrupt:
                (project / f"{writer_id}.py").write_text("partial\n")
                raise InterruptedError("run pause requested")
            if fail and writer_id in fail:
                (project / f"{writer_id}.py").write_text("partial\n")
                raise RuntimeError(f"{writer_id} failed after partial work")
            for relative, data in writes.get(writer_id, {}).items():
                path = project / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(data)
            job = {"id": f"job-{writer_id}", "role": "implementer",
                   "kind": "implementer",
                   "path": str(Path(run_dir) / "jobs" / f"implementer-{writer_id}"),
                   "status": "complete", "assignment": writer_id}
            return report(f"{writer_id} finished"), job

        fake.starts = starts
        fake.count = count
        return fake

    def test_full_parallel_lifecycle_reviews_combined_candidate_once(self):
        batch, resolved = self.prepare([writer("a", path="a.py"),
                                        writer("b", path="b.py")])
        self.state.update({"single_batch_fast_path": True,
                           "review": None, "implementation": None,
                           "verification": None})
        orc.save(self.rundir, self.state)
        reviewer_calls = []

        def fake_model(run_dir, state, cfg, role, kind, prompt, project, **kwargs):
            project = Path(project)
            if role == "reviewer":
                reviewer_calls.append(str(project))
                self.assertIn("a = 1", (project / "a.py").read_text())
                self.assertIn("b = 2", (project / "b.py").read_text())
                return ({"contract_version": 2, "status": "complete",
                         "summary": "reviewed combined source", "files": ["a.py", "b.py"],
                         "tests": [], "evidence": ["a.py", "b.py"],
                         "unknowns": [], "blocker": "", "findings": []},
                        {"id": f"review-{len(reviewer_calls)}", "role": "reviewer",
                         "kind": "reviewer", "status": "complete",
                         "path": str(Path(run_dir) / "jobs" / "reviewer-1"),
                         "route": {"provider": "opencode"}})
            writer_id = kwargs.get("assignment")
            writes = {"a": {"a.py": "a = 1\n"}, "b": {"b.py": "b = 2\n"}}
            for relative, data in writes[writer_id].items():
                (project / relative).write_text(data)
            return report(f"{writer_id} finished"), {
                "id": f"job-{writer_id}", "role": "implementer",
                "kind": "implementer",
                "path": str(Path(run_dir) / "jobs" / f"implementer-{writer_id}")}

        def approve(run_dir, state, cfg, kind, extra=None, **kwargs):
            references = ([state["single_batch_verification"], state["verification"]]
                          if state.get("single_batch_verification")
                          else [state["verification"]])
            state["decision_binding"] = orc.make_decision_binding(
                state, self.project, references)
            return {"contract_version": 2, "verdict": "approved",
                    "reason": "combined candidate inspected",
                    "inspected": ["a.py", "b.py"], "correction": "",
                    "dismissed_findings": []}

        with patch.object(orc, "call_model", side_effect=fake_model), \
                patch.object(orc, "strong_call", side_effect=approve):
            orc.advance(self.rundir, self.state, self.cfg)  # implement
            self.assertEqual(self.state["phase"], "verify")
            orc.advance(self.rundir, self.state, self.cfg)  # verify combined source
            self.assertEqual(self.state["phase"], "review")
            orc.advance(self.rundir, self.state, self.cfg)  # fresh reviewer
            self.assertEqual(self.state["phase"], "accept",
                             self.state.get("pause_reason"))
            orc.advance(self.rundir, self.state, self.cfg)  # strong decision
        self.assertEqual(self.state["status"], "complete")
        self.assertEqual(len(reviewer_calls), 1)
        self.assertEqual(self.state["final_acceptance"]["mode"],
                         "reused_supervisor_verification")
        source = self.state["final_evidence"]["reuse"]["sources"][0]
        self.assertTrue(source["path"])
        self.assertTrue(source["sha256"])
        self.assertEqual(sorted(self.state["parallel_writers"]["lanes"]), ["a", "b"])

    def test_overlap_duplicate_and_unsafe_paths_fail_before_launch(self):
        with self.assertRaisesRegex(ValueError, "overlapping"):
            orc._writer_assignment_records([
                writer("a", component="pkg"), writer("b", path="pkg/x.py")])
        with self.assertRaisesRegex(ValueError, "Duplicate writer id"):
            orc._writer_assignment_records([
                writer("a", path="a.py"), writer("a", path="b.py")])
        with self.assertRaisesRegex(ValueError, "relative"):
            orc._writer_assignment_records([writer("a", path="/etc/passwd")])
        with self.assertRaisesRegex(ValueError, "inside the checkout"):
            orc._writer_assignment_records([writer("a", path="../escape.py")])
        with self.assertRaisesRegex(ValueError, "at least one"):
            orc._writer_assignment_records([writer("a")])


def blocked_report(blocker="shared contract decision is missing"):
    return {"contract_version": 2, "status": "blocked", "summary": blocker,
            "files": [], "tests": [], "evidence": ["partial writer evidence"],
            "unknowns": [], "blocker": blocker}


def escalation_report(question="Which shared contract should win?"):
    return {"contract_version": 2, "status": "needs_architect",
            "summary": question, "files": [], "tests": [],
            "evidence": ["both slices touch the same public API"],
            "unknowns": ["no approved precedence"], "blocker": question}


def writer_job(run_dir, writer_id):
    return {"id": f"job-{writer_id}", "role": "implementer",
            "kind": "implementer",
            "path": str(Path(run_dir) / "jobs" / f"implementer-{writer_id}")}


class ParallelWriterRecoveryTests(unittest.TestCase):
    """Corrections for completed-process vs completed-work and transaction recovery."""

    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def prepare(self, writers, max_writers=3):
        return ParallelWriterTests.prepare(self, writers, max_writers)

    def fake_model(self, writes, starts=None, fail=None, interrupt=None):
        return ParallelWriterTests.fake_model(
            self, writes, starts=starts, fail=fail, interrupt=interrupt)

    def test_crash_after_apply_advances_without_another_writer(self):
        batch, resolved = self.prepare([writer("a", path="a.py"),
                                        writer("b", path="b.py")])
        fake = self.fake_model({"a": {"a.py": "a = 1\n"},
                                "b": {"b.py": "b = 2\n"}})
        with patch.object(orc, "call_model", side_effect=fake):
            orc.run_parallel_batch(self.rundir, self.state, self.cfg,
                                   self.project, batch, resolved, None)
        # Simulate process loss after the exact apply but before phase advance.
        self.state["phase"] = "implement"
        self.state["implementation"] = None
        self.state["parallel_active"] = None
        orc.save(self.rundir, self.state)
        calls = []

        def must_not_run(*args, **kwargs):
            calls.append("model")
            raise AssertionError("a fresh writer was dispatched after a complete apply")

        with patch.object(orc, "call_model", side_effect=must_not_run):
            orc.advance(self.rundir, self.state, self.cfg)
        self.assertEqual(calls, [])
        self.assertEqual(self.state["phase"], "verify")
        self.assertIn("integrated", self.state["implementation"]["summary"])
        self.assertEqual(self.state["parallel_integration"]["phase"], "complete")

    def test_uncertain_lane_blocks_resume_until_exact_execution_stops(self):
        batch, resolved = self.prepare([writer("a", path="a.py"),
                                        writer("b", path="b.py")])
        lane_dir = orc._parallel_batch_dir(self.rundir, 0) / "a"
        lane_dir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen([sys.executable, "-c",
                                 "import time; time.sleep(120)"],
                                start_new_session=True)
        self.addCleanup(lambda: proc.kill() if proc.poll() is None else None)
        identity = orc.process_identity(proc.pid) or {"pid": proc.pid}
        active = {"id": "old-lane-job", "role": "implementer",
                  "kind": "implementer", "status": "uncertain",
                  **identity}
        lane_state = copy.deepcopy(self.state)
        lane_state.update({"id": "test-run00--a", "phase": "implement",
                           "status": "running", "active_job": active,
                           "active_check": None, "parallel_writers": None})
        orc.atomic_json(lane_dir / "state.json", lane_state)
        self.state["parallel_writers"] = {
            "batch_index": 0, "lanes": {"a": {
                "status": "failed", "batch_index": 0,
                "lane_dir": str(lane_dir),
                "plan_version": self.state["plan_version"], "plan_revision": 1,
                "amendment_epoch": 0, "attempt": 1}}}
        self.state["permission_blocked"] = {
            "version": 1, "role": "implementer", "assignment": "a",
            "action": "credential required", "reason": "provider prompt",
            "cause": "recognized", "resume_step": "correct and resume",
            "raw_text_persisted": False}
        self.state["status"] = "blocked"
        orc.save(self.rundir, self.state)
        before = orc._checkout_content_sha(self.project)
        calls = []

        def must_not_run(*args, **kwargs):
            calls.append("model")
            raise AssertionError("a replacement writer started while old execution lived")

        with patch.object(orc, "call_model", side_effect=must_not_run):
            with self.assertRaisesRegex(RuntimeError, "not proven stopped"):
                orc.resume_run(self.state["id"])
        self.assertEqual(calls, [])
        self.assertEqual(self.state["status"], "blocked")
        self.assertEqual(orc._checkout_content_sha(self.project), before)
        self.assertFalse((self.project / "a.py").exists())
        proc.terminate()
        proc.wait(timeout=10)
        self.assertTrue(orc.modify_locked(self.rundir, self.state,
                                          self.state["id"], "resume"))
        resumed = self.fake_model({"a": {"a.py": "a = 1\n"},
                                   "b": {"b.py": "b = 2\n"}})
        with patch.object(orc, "call_model", side_effect=resumed):
            orc.advance(self.rundir, self.state, self.cfg)
        self.assertEqual(resumed.starts, ["a", "b"])
        self.assertEqual(self.state["phase"], "verify")
        self.assertEqual((self.project / "a.py").read_text(), "a = 1\n")

if __name__ == "__main__":
    unittest.main()
