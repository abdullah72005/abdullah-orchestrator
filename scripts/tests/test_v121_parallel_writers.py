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

    def test_two_writers_integrate_on_one_pinned_base(self):
        batch, resolved = self.prepare([writer("a", path="a.py"),
                                        writer("b", path="b.py")])
        self.assertEqual(resolved["mode"], "parallel")
        fake = self.fake_model({"a": {"a.py": "a = 1\n"},
                                "b": {"b.py": "b = 2\n"}})
        with patch.object(orc, "call_model", side_effect=fake):
            result = orc.run_parallel_batch(
                self.rundir, self.state, self.cfg, self.project, batch, resolved,
                None)
        self.assertIsNotNone(result)
        self.assertEqual(fake.count["n"], 2)
        self.assertEqual(sorted(fake.starts), ["a", "b"])
        self.assertEqual((self.project / "a.py").read_text(), "a = 1\n")
        self.assertEqual((self.project / "b.py").read_text(), "b = 2\n")
        self.assertEqual(self.state["parallel_integration"]["phase"], "complete")
        self.assertEqual(sorted(self.state["parallel_writers"]["lanes"]), ["a", "b"])
        for lane in self.state["parallel_writers"]["lanes"].values():
            self.assertEqual(lane["status"], "complete")
            self.assertTrue(lane["patch"]["sha256"])
            self.assertTrue(lane["worktree_removed"])
        self.assertEqual(len(self.state["batch_deltas"]), 1)
        self.assertEqual({item["path"] for item in
                          self.state["batch_deltas"][0]["paths"]},
                         {"a.py", "b.py"})
        self.assertTrue(self.state["batch_deltas"][0]["complete"])
        self.assertIn("parallel_writer_attribution",
                      orc.batch_delta_index(self.state))



    def test_one_writer_permission_falls_back_with_reason(self):
        batch, resolved = self.prepare([writer("a", path="a.py"),
                                        writer("b", path="b.py")],
                                       max_writers=1)
        self.assertEqual(resolved["mode"], "single")
        self.assertIn("permits 1", resolved["reason"])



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


    def test_one_failure_after_sibling_finishes_preserves_sibling(self):
        batch, resolved = self.prepare([writer("a", path="a.py"),
                                        writer("b", path="b.py")])
        fake = self.fake_model({"a": {"a.py": "a = 1\n"}}, fail={"b"})
        with patch.object(orc, "call_model", side_effect=fake):
            result = orc.run_parallel_batch(
                self.rundir, self.state, self.cfg, self.project, batch, resolved,
                None)
        self.assertIsNone(result)
        self.assertEqual(self.state["parallel_writers"]["lanes"]["a"]["status"],
                         "complete")
        self.assertEqual(self.state["parallel_writers"]["lanes"]["b"]["status"],
                         "failed")
        # Completed sibling output is durable; failed output is preserved only
        # in its worktree and never applied as an accepted candidate.
        self.assertEqual((self.project / "a.py").read_text(), "a = 1\n")
        self.assertFalse((self.project / "b.py").exists())
        self.assertEqual(self.state["phase"], "implement")
        self.assertTrue(Path(self.state["parallel_writers"]["lanes"]["b"][
                                 "worktree"]).is_dir())
        self.assertEqual(self.state["parallel_fallback_batches"]["0"][
                             "incomplete"], ["b"])


    def test_completed_integration_is_never_applied_twice(self):
        batch, resolved = self.prepare([writer("a", path="a.py"),
                                        writer("b", path="b.py")])
        fake = self.fake_model({"a": {"a.py": "a = 1\n"},
                                "b": {"b.py": "b = 2\n"}})
        with patch.object(orc, "call_model", side_effect=fake):
            orc.run_parallel_batch(self.rundir, self.state, self.cfg, self.project,
                                   batch, resolved, None)
        record_path = orc._integration_record_path(self.rundir, 0)
        first = json.loads(record_path.read_text())
        calls = {"n": 0}
        real_apply = orc._apply_writer_patch

        def counting(*args, **kwargs):
            calls["n"] += 1
            return real_apply(*args, **kwargs)

        with patch.object(orc, "_apply_writer_patch", side_effect=counting):
            again = orc._parallel_integrate(
                self.rundir, self.state, self.project, 0,
                {writer_id: lane for writer_id, lane in
                 self.state["parallel_writers"]["lanes"].items()},
                first["base_head"])
        self.assertEqual(again["phase"], "complete")
        self.assertEqual(calls["n"], 0, "completed integration was replayed")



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




    def test_interruption_during_startup_has_no_duplicate_launch(self):
        batch, resolved = self.prepare([writer("a", path="a.py"),
                                        writer("b", path="b.py")])
        base_head = orc.git(self.project, ["rev-parse", "HEAD"]).decode().strip()
        # Lane a was journaled/admitted but its execution slot never existed
        # because the parent stopped during startup.
        lane_dir = orc._parallel_batch_dir(self.rundir, 0) / "a"
        lane_dir.mkdir(parents=True, exist_ok=True)
        worktree = orc.create_writer_worktree(
            self.project, lane_dir / "worktree", base_head)
        self.state["parallel_writers"] = {
            "batch_index": 0, "lanes": {"a": {
                "status": "starting", "batch_index": 0,
                "worktree": str(worktree), "lane_dir": str(lane_dir),
                "base_head": base_head, "plan_version": self.state["plan_version"],
                "plan_revision": 1, "amendment_epoch": 0, "attempt": 1,
                "intent": orc._lane_provenance(
                    self.state, 0, writer("a"), base_head, "attempt-start")}}}
        orc.save(self.rundir, self.state)
        fake = self.fake_model({"a": {"a.py": "a = 1\n"},
                                "b": {"b.py": "b = 2\n"}})
        with patch.object(orc, "call_model", side_effect=fake):
            result = orc.run_parallel_batch(
                self.rundir, self.state, self.cfg, self.project, batch, resolved,
                None)
        self.assertIsNotNone(result)
        self.assertEqual(sorted(fake.starts), ["a", "b"])
        self.assertEqual(fake.count["n"], 2, "a lane was launched more than once")
        self.assertEqual(self.state["parallel_integration"]["phase"], "complete")






    def test_source_change_while_waiting_to_apply_blocks_before_verification(self):
        batch, resolved = self.prepare([writer("a", path="a.py"),
                                        writer("b", path="b.py")])
        base_head = orc.git(self.project, ["rev-parse", "HEAD"]).decode().strip()

        def fake(run_dir, state, cfg, role, kind, prompt, project, **kwargs):
            writer_id = kwargs.get("assignment")
            project = Path(project)
            if writer_id == "a":
                (project / "a.py").write_text("a = 1\n")
                return report("a finished"), writer_job(run_dir, "a")
            (project / "b.py").write_text("b = 2\n")
            if writer_id == "b":
                (self.project / "shared.txt").write_text("operator change\n")
                orc.git(self.project, ["add", "shared.txt"])
                orc.git(self.project, ["commit", "-qm", "change before apply"])
            return report("b finished"), writer_job(run_dir, "b")

        with patch.object(orc, "call_model", side_effect=fake):
            result = orc.run_parallel_batch(
                self.rundir, self.state, self.cfg, self.project, batch, resolved,
                None)
        self.assertIsNone(result)
        self.assertEqual(self.state["status"], "blocked")
        self.assertEqual(self.state["phase"], "implement")
        self.assertIn("source changed", self.state["pause_reason"])
        self.assertFalse((self.project / "a.py").exists())
        self.assertFalse((self.project / "b.py").exists())
        # Both completed lanes are still durable; restoring the admitted base
        # integrates them without another model call.
        orc.git(self.project, ["reset", "--hard", base_head])
        self.state["status"] = "running"
        orc.atomic_json(self.rundir / "control.json", {"action": "run"})
        calls = []

        def must_not_run(*args, **kwargs):
            calls.append("model")
            raise AssertionError("a completed lane was dispatched again")

        with patch.object(orc, "call_model", side_effect=must_not_run):
            result = orc.run_parallel_batch(
                self.rundir, self.state, self.cfg, self.project, batch, resolved,
                None)
        self.assertIsNotNone(result)
        self.assertEqual(calls, [])
        self.assertEqual((self.project / "a.py").read_text(), "a = 1\n")
        self.assertEqual((self.project / "b.py").read_text(), "b = 2\n")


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
