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

    def test_reviewer_refresh_epoch_rewinds_before_reviewer_launch(self):
        self.prepare(phase="review")
        self.state["authority_epoch"] = 1  # same-selection Reviewer refresh
        orc.save(self.rundir, self.state)
        with patch.object(orc, "call_model") as model:
            orc.advance(self.rundir, self.state, self.cfg)
        model.assert_not_called()
        state = self.reload()
        self.assertEqual(state["phase"], "verify")
        self.assertIsNone(state["verification"])
        self.assertTrue(state["review_recovery"])
        self.assertEqual(state["review_recovery"]["dimensions"],
                         ["authority_epoch"])

        # Fresh verification runs once, then exactly one independent review
        # and acceptance in that order.
        calls = []

        def reviewer_call(*args, **kwargs):
            calls.append("reviewer")
            return self.reviewer_report(), {
                "id": "reviewer-new", "kind": "reviewer", "role": "reviewer",
                "status": "complete",
                "path": str(self.rundir / "jobs/reviewer-new")}

        def decision_call(*args, **kwargs):
            calls.append("decision")
            return {"contract_version": 2, "verdict": "approved",
                    "reason": "inspected", "inspected": ["app.py"],
                    "correction": "", "dismissed_findings": []}

        with patch.object(orc, "run_checks", wraps=orc.run_checks) as checks:
            orc.advance(self.rundir, self.state, self.cfg)
        self.assertEqual(checks.call_count, 1)
        self.assertEqual(self.reload()["phase"], "review")
        stubs = self.review_stubs()
        with stubs[0], stubs[1], stubs[2], patch.object(
                orc, "call_model", side_effect=reviewer_call), patch.object(
                orc, "strong_call", side_effect=decision_call):
            orc.advance(self.rundir, self.state, self.cfg)
            orc.advance(self.rundir, self.state, self.cfg)
        self.assertEqual(calls, ["reviewer", "decision"])
        state = self.reload()
        self.assertEqual(state["phase"], "integrate")
        self.assertEqual(state["accepted_batches"][0]["index"], 0)

    def test_accept_epoch_stale_blocks_before_architect_and_checks(self):
        self.prepare(phase="accept")
        self.state["review"] = {"status": "complete", "findings": [],
                                "summary": "reviewed"}
        self.state["authority_epoch"] = 1
        orc.save(self.rundir, self.state)
        with patch.object(orc, "strong_call") as strong, \
                patch.object(orc, "run_checks") as checks:
            orc.advance(self.rundir, self.state, self.cfg)
        strong.assert_not_called()
        checks.assert_not_called()
        state = self.reload()
        self.assertEqual(state["phase"], "verify")
        self.assertIsNone(state["verification"])
        self.assertEqual(state["invalidated_decisions"][-1]["kind"],
                         "acceptance-evidence")
        self.assertIn("epoch", state["invalidated_decisions"][-1]["reason"])

    def test_legacy_plan_authority_shape_rewinds_instead_of_blocking(self):
        self.prepare(phase="review")
        self.state["authority_epoch"] = 1
        # A v1.3.1-shaped authority record without an ``approval`` dict.
        self.state["plan_authority"] = {
            "approved": True,
            "plan_version": self.state["plan_version"],
            "plan_revision": 1, "amendment_epoch": 0,
            "authority_epoch": 0}
        orc.save(self.rundir, self.state)
        with patch.object(orc, "call_model") as model:
            orc.advance(self.rundir, self.state, self.cfg)
        model.assert_not_called()
        state = self.reload()
        self.assertEqual(state["phase"], "verify")
        self.assertIsNone(state["verification"])
        self.assertIsNone(state.get("verification_rejection"))

    def test_proven_stopped_reviewer_reset_is_ordinary_resume(self):
        self.prepare(phase="review")
        plan = self.state["plan"]
        key = orc.retry_boundary_key(self.state)
        attempt = {"attempt_id": "review-attempt", "boundary_key": key,
                   "at": orc.now(), "job_id": "reviewer-stopped",
                   "reason_code": "reserved", "attempt_state": "dispatched",
                   "dispatched": True, "outcome": None, "budgeted": None,
                   "failure_class": None}
        self.state["retry_ledger"] = {
            "version": orc.RETRY_LEDGER_VERSION,
            "boundaries": {key: {
                "version": orc.RETRY_LEDGER_VERSION,
                "attempts": [attempt], "exhausted": False,
                "auto_redispatches": 0}}}
        identity = baseline.dead_process_identity()
        self.state["active_job"] = {
            "id": "reviewer-stopped", "kind": "reviewer", "role": "reviewer",
            "status": "dispatched", "path": str(self.rundir / "jobs/reviewer-stopped"),
            "created_at": orc.now(), "error": "connection reset by peer",
            "pid": identity["pid"], "pid_start": identity.get("pid_start"),
            **identity}
        self.state["status"] = "uncertain"
        verified = copy.deepcopy(self.state["verification"])
        orc.save(self.rundir, self.state)

        reconciled = orc.reconcile_run("test-run00")
        self.assertEqual(reconciled["status"], "paused")
        state = self.reload()
        self.assertIn("Reviewer", state["pause_reason"])
        self.assertIn("resume", state["pause_reason"].casefold())
        self.assertNotIn("approval required", state["pause_reason"].casefold())
        self.assertEqual(state["verification"], verified)
        decision = orc.decision_view(state)
        self.assertEqual(decision["action"], "orchestrator_resume")
        self.assertEqual(decision["class"], "retry_stage")
        self.assertEqual(
            orc.recovery_classification(state)["class"], "resume")

        resumed = orc.resume_run("test-run00")
        self.assertTrue(resumed["ok"], resumed)
        self.assertEqual(self.reload()["verification"], verified)
        stubs = self.review_stubs()
        with stubs[0], stubs[1], stubs[2], \
                patch.object(orc, "call_model") as model, \
                patch.object(orc, "run_checks") as checks:
            model.return_value = (self.reviewer_report(), {
                "id": "reviewer-new", "kind": "reviewer", "role": "reviewer",
                "status": "complete",
                "path": str(self.rundir / "jobs/reviewer-new")})
            orc.advance(self.rundir, self.state, self.cfg)
        model.assert_called_once()
        checks.assert_not_called()
        state = self.reload()
        self.assertEqual(state["phase"], "accept")
        self.assertEqual(state["verification"], verified)

    def test_legacy_generic_pause_copy_is_truthful_without_rewriting_state(self):
        self.prepare(phase="review")
        self.state.update({
            "status": "paused",
            "pause_reason": "Reconciled by operator; approval required before resume",
            "active_job": None, "active_check": None,
            "retry_ledger": {"version": orc.RETRY_LEDGER_VERSION,
                             "boundaries": {}}})
        key = orc.retry_boundary_key(self.state)
        self.state["retry_ledger"]["boundaries"][key] = {
            "version": orc.RETRY_LEDGER_VERSION, "exhausted": False,
            "auto_redispatches": 0,
            "attempts": [{"attempt_id": "old", "boundary_key": key,
                          "at": orc.now(), "job_id": "old",
                          "reason_code": "crash", "attempt_state": "incomplete",
                          "dispatched": True, "outcome": "failed",
                          "budgeted": True, "failure_class": "transient"}]}
        orc.save(self.rundir, self.state)
        status = orc.status_run("test-run00")
        self.assertNotIn("approval required",
                         status["pause_reason"].casefold())
        self.assertEqual(
            orc.recovery_classification(status and self.reload())["class"],
            "resume")
        resumed = orc.resume_run("test-run00")
        self.assertTrue(resumed["ok"], resumed)

    def test_second_reviewer_reset_keeps_budget_gate(self):
        self.prepare(phase="review")
        key = orc.retry_boundary_key(self.state)
        exhausted = {
            "version": orc.RETRY_LEDGER_VERSION,
            "exhausted": True, "exhausted_reason": "retry_budget",
            "auto_redispatches": 1,
            "attempts": [
                {"attempt_id": "a1", "boundary_key": key, "at": orc.now(),
                 "job_id": "r1", "reason_code": "crash",
                 "attempt_state": "incomplete", "dispatched": True,
                 "outcome": "failed", "budgeted": True,
                 "failure_class": "transient"},
                {"attempt_id": "a2", "boundary_key": key, "at": orc.now(),
                 "job_id": "r2", "reason_code": "crash",
                 "attempt_state": "incomplete", "dispatched": True,
                 "outcome": "failed", "budgeted": True,
                 "failure_class": "transient"}]}
        self.state["retry_ledger"] = {
            "version": orc.RETRY_LEDGER_VERSION,
            "boundaries": {key: exhausted}}
        identity = baseline.dead_process_identity()
        self.state["active_job"] = {
            "id": "r2", "kind": "reviewer", "role": "reviewer",
            "status": "dispatched", "path": str(self.rundir / "jobs/r2"),
            "created_at": orc.now(), **identity}
        self.state["status"] = "uncertain"
        orc.save(self.rundir, self.state)
        with patch.object(orc, "inspect_execution",
                          return_value={"stopped": True, "survivors": [],
                                        "reasons": [],
                                        "liveness": {"alive": False}}):
            orc.reconcile_run("test-run00")
        state = self.reload()
        self.assertIn("no automatic retry", state["pause_reason"].casefold())
        refused = orc.resume_run("test-run00")
        self.assertFalse(refused["ok"], refused)
        self.assertEqual(refused["reason_code"], "retry_exhausted")
        with patch.object(orc, "call_model") as model, \
                patch.object(orc, "run_checks") as checks:
            blocked = orc.stage_run("test-run00")
        self.assertFalse(blocked.get("ok", False), blocked)
        model.assert_not_called()
        checks.assert_not_called()

    def test_status_and_wait_expose_ordered_progress_and_check_completion(self):
        self.prepare(phase="verify")
        identity = orc.process_identity(os.getpid()) or {}
        attempt = "verify-attempt"
        self.state.update({
            "status": "running", "active_attempt": attempt,
            "active_job": None, "active_check": None,
            "check_progress": {
                "identity": {"argv": [["true"] for _ in range(7)],
                             "batch_index": 0},
                "evidence": {"commands": [{"argv": ["true"]}
                                          for _ in range(7)]},
                "finished": True}})
        orc.save(self.rundir, self.state)
        orc.journal_event(
            self.rundir, self.state, "stage_start", stage="verify", role=None,
            agent_label="Supervisor", task="Run approved checks",
            expected="Supervisor verification result", attempt=attempt,
            started_at=orc.local_stamp(), started_at_utc=orc.now(),
            batch={"label": "batch one"}, model=None, effort=None,
            owner_pid=os.getpid(), owner_pid_start=identity.get("pid_start"),
            boot_id=orc._boot_identity(), monotonic_started=0)
        for index in range(7):
            orc.journal_event(
                self.rundir, self.state, "stage_milestone",
                milestone=f"supervisor check {index + 1}/7 finished "
                          f"(returncode 0)",
                source="supervisor", attempt=attempt, version=1,
                next_action=("remaining supervisor checks" if index < 6
                             else "verification result"))

        first = orc.status_run("test-run00")
        second = orc.status_run("test-run00")
        self.assertEqual(first["launch"]["state"], "verification")
        self.assertFalse(first["launch"]["model_active"])
        self.assertIn("no model is active", first["launch"]["statement"])
        self.assertEqual(first["check_progress"],
                         {"completed": 7, "total": 7, "ordinal": 7,
                          "finished": True})
        events = first["progress"]["events"]
        self.assertEqual(events[0]["kind"], "announcement")
        self.assertEqual(len([item for item in events
                              if item["kind"] == "milestone"]), 7)
        first_ids = [item["event_id"] for item in events]
        second_ids = [item["event_id"] for item in second["progress"]["events"]]
        self.assertEqual(first_ids, second_ids)
        self.assertEqual(len(first_ids), len(set(first_ids)))
        self.assertIn("Checks 7/7 complete", first["status_line"]["detail"])
        self.assertEqual(first["status_line"]["lifecycle"], "verifying")

        waited = orc.wait_run("test-run00", attempt_id=attempt,
                              timeout_seconds=0.05)
        self.assertTrue(waited["pending"])
        self.assertEqual(waited["progress"]["events"][0]["kind"],
                         "announcement")
        self.assertEqual(
            [item["event_id"] for item in waited["progress"]["events"]],
            first_ids)


if __name__ == "__main__":
    unittest.main()
