"""v1.3.2 coordinator: continuation recovery, evidence ordering and progress.

Every verification record is produced by the real supervisor ``run_checks``;
patched model calls only model an independent Reviewer/Architect report.  The
tests exercise the public stage/recovery entry points, not prompt wording alone.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


def make_plan(checks=None, title="batch one"):
    return {"contract_version": 2, "status": "complete", "summary": "plan",
            "invariants": ["Keep behavior"],
            "batches": [{"title": title, "goal": "change app",
                         "acceptance": ["works"],
                         "checks": checks or [[sys.executable, "-c", "pass"]],
                         "risk": "ordinary"}],
            "blocker": "",
            "required_exploration": {"job_id": "", "scope_satisfied": True}}


class CoordinatorV132Tests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        baseline.fast_route_resolution(self)

    def prepare(self, *, phase="review", checks=None):
        plan = make_plan(checks)
        self.state.update({
            "phase": "verify", "plan": plan,
            "plan_version": orc.content_hash(plan), "plan_revision": 1,
            "amendment_epoch": 0, "authority_epoch": 0, "batch_index": 0,
            "corrections": 0, "correction": "",
            "single_batch_fast_path": False,
            "plan_authority": {
                "approved": True,
                "approval": {"plan_version": orc.content_hash(plan),
                             "plan_revision": 1, "amendment_epoch": 0}},
            "review": None, "verification": None,
        })
        orc.save(self.rundir, self.state)
        evidence = orc.run_checks(self.rundir, self.state, self.cfg,
                                  self.project, plan["batches"][0])
        self.assertTrue(evidence["passed"], evidence)
        self.state["check_progress"] = None
        self.state["phase"] = phase
        orc.save(self.rundir, self.state)
        return plan, evidence

    def reload(self):
        return orc.read_json(self.rundir / "state.json")

    @staticmethod
    def reviewer_report():
        return {"contract_version": 2, "status": "complete",
                "summary": "reviewed independently", "findings": [],
                "evidence": ["app.py:1"], "files": ["app.py"],
                "tests": ["focused"], "unknowns": [], "blocker": ""}

    def review_stubs(self):
        projection = {
            "binding": {"stub": "binding"}, "binding_version":
                orc.REVIEW_PACKET_BINDING_VERSION,
            "projection_sha256": "p" * 64,
            "manifest_sha256": "m" * 64,
            "verification_sha256": None,
            "files": {}, "root": str(self.rundir),
            "manifest": {"files": []}, "limitations": [],
        }
        job = {"id": "reviewer-new", "kind": "reviewer", "role": "reviewer",
               "status": "complete", "path": str(self.rundir / "jobs/reviewer-new")}
        return (
            patch.object(orc, "prepare_review_projection",
                         return_value=(projection, None)),
            patch.object(orc, "review_packet_problem", return_value=None),
            patch.object(orc, "review_delta_index_reference",
                         return_value=None),
            patch.object(orc, "call_model",
                         return_value=(self.reviewer_report(), job)),
        )

    def _accept_two_batches(self):
        plan = make_plan()
        plan["batches"].append({
            "title": "batch two", "goal": "change app again",
            "acceptance": ["still works"],
            "checks": [[sys.executable, "-c", "pass"]], "risk": "ordinary"})
        state = self.reload()
        state.update({
            "phase": "verify", "plan": plan,
            "plan_version": orc.content_hash(plan), "plan_revision": 1,
            "amendment_epoch": 0, "authority_epoch": 0, "batch_index": 0,
            "corrections": 0, "correction": "", "review": None,
            "verification": None, "single_batch_fast_path": False,
            "plan_authority": {
                "approved": True,
                "approval": {"plan_version": orc.content_hash(plan),
                             "plan_revision": 1, "amendment_epoch": 0}}})
        orc.save(self.rundir, state)
        first = orc.run_checks(self.rundir, state, self.cfg, self.project,
                               plan["batches"][0])
        self.assertTrue(first["passed"], first)
        state = self.reload()
        state.update({"phase": "accept", "check_progress": None,
                      "review": {"status": "complete", "findings": [],
                                 "summary": "first batch reviewed"}})
        orc.save(self.rundir, state)
        approved = {"contract_version": 2, "verdict": "approved",
                    "reason": "inspected", "inspected": ["app.py"],
                    "correction": "", "dismissed_findings": []}
        with patch.object(orc, "strong_call", return_value=dict(approved)):
            one = orc.stage_run("test-run00")
        self.assertTrue(one["ok"], one)
        self.assertEqual(self.reload()["phase"], "implement")

        (self.project / "app.py").write_text("value = 2\n")
        state = self.reload()
        state.update({"phase": "verify", "batch_index": 1, "review": None,
                      "verification": None, "check_progress": None,
                      "correction": "", "corrections": 0})
        orc.save(self.rundir, state)
        second = orc.run_checks(self.rundir, state, self.cfg, self.project,
                                plan["batches"][1])
        self.assertTrue(second["passed"], second)
        state = self.reload()
        state.update({"phase": "accept", "check_progress": None,
                      "review": {"status": "complete", "findings": [],
                                 "summary": "second batch reviewed"}})
        orc.save(self.rundir, state)
        with patch.object(orc, "strong_call", return_value=dict(approved)):
            two = orc.stage_run("test-run00")
        self.assertTrue(two["ok"], two)
        state = self.reload()
        self.assertEqual(state["phase"], "integrate")
        self.assertEqual(len(state["accepted_batches"]), 2)
        return state

if __name__ == "__main__":
    unittest.main()
