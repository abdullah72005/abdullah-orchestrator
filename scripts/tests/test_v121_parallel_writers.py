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

if __name__ == "__main__":
    unittest.main()
