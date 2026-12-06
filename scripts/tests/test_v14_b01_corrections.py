"""v1.4 batch 01: correction budget 7, one automatic replan, no re-accept."""
from __future__ import annotations

import copy
import json
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc

PLAN = {
    "contract_version": 2, "status": "complete", "summary": "plan",
    "invariants": ["keep behavior"], "blocker": "",
    "batches": [{
        "title": "batch", "goal": "change app", "acceptance": ["done"],
        "checks": [["true"]], "risk": "ordinary"}]}


class CorrectionBudgetTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def state_for_repair(self, corrections):
        self.state.update({
            "status": "running", "phase": "accept", "plan": copy.deepcopy(PLAN),
            "plan_version": orc.content_hash(PLAN), "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0, "corrections": corrections,
            "verification": {"candidate_hash": orc.signature(
                orc.source_snapshot(self.project))}})
        orc.save(self.rundir, self.state)
        return self.state

    def test_seventh_correction_runs_and_eighth_replans_once(self):
        state = self.state_for_repair(6)
        orc.handle_repair(self.rundir, state, self.cfg, "seventh")
        self.assertEqual(state["corrections"], 7)
        self.assertEqual(state["phase"], "diagnose")
        self.assertNotIn("budget_replan_used", state)

        state["phase"] = "accept"
        orc.handle_repair(self.rundir, state, self.cfg, "eighth")
        self.assertEqual(state["corrections"], 0)
        self.assertEqual(state["phase"], "diagnose")
        self.assertTrue(state["correction_replan"])
        self.assertEqual(state["diagnosis_source"], "correction_budget")
        self.assertIn("Correction budget exhausted.",
                      state["diagnosis_reason"])
        self.assertIn("replanning", orc.CORRECTION_REPLAN_PAUSE_REASON)
        self.assertNotIn("Material amendment",
                         orc.CORRECTION_REPLAN_PAUSE_REASON)
        self.assertIn("0", state["budget_replan_used"])
        self.assertEqual(state["acceptance_exhaustion"]["outcome"], "replan")

        # A second exhaustion for the same batch pauses, with the existing
        # redesign/human-direction reason.
        state["phase"] = "accept"
        state["corrections"] = 7
        orc.handle_repair(self.rundir, state, self.cfg, "ninth")
        self.assertEqual(state["status"], "blocked")
        self.assertIn("strong redesign or human direction",
                      state["pause_reason"])
        self.assertEqual(state["acceptance_exhaustion"]["outcome"], "paused")

    def test_default_config_is_seven(self):
        cfg = orc.read_json(orc.HERE / "config.example.json")
        self.assertEqual(cfg["limits"]["max_corrections_per_batch"], 7)
        self.assertEqual(cfg["limits"]["max_quota_wait_hours"], 48)
        self.assertEqual(orc._max_corrections_per_batch({}), 7)

    def test_resume_does_not_dispatch_accept_on_exhausted_candidate(self):
        signature = orc.signature(orc.source_snapshot(self.project))
        self.state.update({
            "status": "blocked", "phase": "accept", "plan": copy.deepcopy(PLAN),
            "plan_version": orc.content_hash(PLAN), "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0, "corrections": 8,
            "acceptance_exhaustion": {
                "at": orc.now(), "outcome": "paused",
                "reason": "Correction budget exhausted; strong redesign or "
                          "human direction required",
                "candidate_signature": signature, "batch_index": 0,
                "plan_version": orc.content_hash(PLAN), "plan_revision": 1,
                "amendment_epoch": 0}})
        orc.save(self.rundir, self.state)
        with patch.object(orc, "strong_call") as strong_call:
            orc.advance(self.rundir, self.state, self.cfg)
            strong_call.assert_not_called()
        self.assertEqual(self.state["status"], "blocked")
        self.assertIn("strong redesign or human direction",
                      self.state["pause_reason"])

    def test_replan_stops_at_configured_plan_approval_gate(self):
        self.state.update({
            "status": "running", "phase": "plan", "plan": None,
            "plan_version": None, "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0, "corrections": 0,
            "plan_approval": True})
        orc.save(self.rundir, self.state)
        with patch.object(orc, "strong_call", return_value=copy.deepcopy(PLAN)):
            orc.advance(self.rundir, self.state, self.cfg)
        self.assertEqual(self.state["status"], "awaiting_plan_approval")
        self.assertEqual(self.state["phase"], "implement")
        self.assertFalse(self.state["plan_authority"]["approved"])

    def test_diagnose_after_correction_replan_names_the_correction_reason(self):
        verdict = {"verdict": "changes_required", "reason": "unmet criteria",
                   "correction": "fix the remaining slice"}
        self.state.update({
            "status": "running", "phase": "diagnose", "plan": copy.deepcopy(PLAN),
            "plan_version": orc.content_hash(PLAN), "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0, "corrections": 0,
            "correction_replan": True,
            "diagnosis_reason": orc.CORRECTION_REPLAN_INSTRUCTION})
        orc.save(self.rundir, self.state)
        with patch.object(orc, "strong_call", return_value=verdict):
            orc.advance(self.rundir, self.state, self.cfg)
        self.assertEqual(self.state["status"], "running")
        self.assertEqual(self.state["phase"], "plan")
        self.assertEqual(self.state["pause_reason"],
                         orc.CORRECTION_REPLAN_PAUSE_REASON)
        self.assertNotIn("Material amendment", self.state["pause_reason"])

    def test_correction_replan_reason_clears_once_planning_succeeds(self):
        self.state.update({
            "status": "running", "phase": "plan", "plan": None,
            "plan_version": None, "plan_revision": 1,
            "amendment_epoch": 0, "batch_index": 0, "corrections": 0,
            "correction_replan": True,
            "pause_reason": orc.CORRECTION_REPLAN_PAUSE_REASON})
        orc.save(self.rundir, self.state)
        with patch.object(orc, "strong_call", return_value=copy.deepcopy(PLAN)):
            orc.advance(self.rundir, self.state, self.cfg)
        self.assertEqual(self.state["status"], "running")
        self.assertEqual(self.state["phase"], "implement")
        self.assertIsNone(self.state.get("pause_reason"))


if __name__ == "__main__":
    unittest.main()
