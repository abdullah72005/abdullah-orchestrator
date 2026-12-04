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

    def test_evidence_rewind_is_reported_as_skipped_not_completed(self):
        self.prepare(phase="review")
        self.state["authority_epoch"] = 1
        orc.save(self.rundir, self.state)
        with patch.object(orc, "call_model") as model:
            result = orc.stage_run("test-run00")
        model.assert_not_called()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["outcome"], "rewound")
        self.assertNotIn("no findings", result["summary"])
        self.assertIn("rewound", result["summary"].casefold())
        self.assertEqual(result["launch"]["state"], "rewound")
        self.assertEqual(result["launch"]["model_calls"], 0)
        self.assertFalse(result["launch"]["worker_started"])
        self.assertEqual(result["progress"]["outcome"]["outcome"], "rewound")
        self.assertEqual(result["progress"]["outcome"]["reason_code"],
                         "authority_epoch_changed")
        self.assertEqual(result["next_action"], "orchestrator_stage")
        status = orc.status_run("test-run00")
        self.assertEqual(status["stage_progress"]["outcome"], "rewound")
        self.assertEqual(status["status_line"]["lifecycle"], "rewound")
        self.assertIn("zero launches", status["launch"]["statement"])

    def test_terminal_check_totals_survive_stage_status_and_exact_wait(self):
        self.prepare(phase="verify")
        result = orc.stage_run("test-run00")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["outcome"], "complete")
        self.assertEqual(result["stage"], "verify")
        self.assertEqual(result["progress"]["check_progress"],
                         {"completed": 1, "total": 1, "ordinal": 1,
                          "finished": True, "terminal": True, "passed": True})
        status = orc.status_run("test-run00")
        attempt = status["stage_progress"]["attempt_id"]
        self.assertEqual(status["check_progress"],
                         {"completed": 1, "total": 1, "ordinal": 1,
                          "finished": True, "terminal": True, "passed": True})
        waited = orc.wait_run("test-run00", attempt_id=attempt,
                              timeout_seconds=0.05)
        self.assertFalse(waited["pending"])
        self.assertEqual(waited["check_progress"],
                         status["check_progress"])
        self.assertEqual(status["phase"], "review")

    def test_progress_ids_match_journal_and_worker_prose_is_not_projected(self):
        self.prepare(phase="verify")
        identity = orc.process_identity(os.getpid()) or {}
        attempt = "safe-progress-attempt"
        self.state.update({"status": "running", "active_attempt": attempt,
                           "active_job": None, "active_check": None,
                           "check_progress": None})
        orc.save(self.rundir, self.state)
        orc.journal_event(
            self.rundir, self.state, "stage_start", stage="verify", role=None,
            agent_label="Supervisor", task="Run approved checks",
            expected="Supervisor verification result", attempt=attempt,
            started_at=orc.local_stamp(), started_at_utc=orc.now(),
            owner_pid=os.getpid(), owner_pid_start=identity.get("pid_start"),
            boot_id=orc._boot_identity(), monotonic_started=0)
        marker = "FICTIONAL_PROVIDER_STDERR_MARKER"
        orc.journal_event(
            self.rundir, self.state, "stage_milestone",
            milestone=marker, source="worker_reported", attempt=attempt)
        orc.journal_event(
            self.rundir, self.state, "stage_end", stage="verify", role=None,
            outcome="complete", elapsed_seconds=1.0, attempt=attempt,
            summary=marker, error=marker, next_action="orchestrator_stage",
            verdict="passed", reason_code="complete")
        progress = orc.stage_snapshot(self.rundir, self.state)["progress"]
        start = next(event for event in
                     orc.journal_tail(self.rundir, 20)
                     if event.get("event") == "stage_start")
        end = next(event for event in
                   orc.journal_tail(self.rundir, 20)
                   if event.get("event") == "stage_end")
        self.assertEqual(progress["announcement"]["event_id"],
                         start["event_id"])
        self.assertEqual(progress["outcome"]["event_id"], end["event_id"])
        self.assertEqual(
            [item["event_id"] for item in progress["replay_events"]],
            [item["event_id"] for item in progress["events"]
             if item["kind"] in {"milestone", "outcome"}][-12:])
        projected = json.dumps(progress, ensure_ascii=False)
        self.assertNotIn(marker, projected)
        self.assertIn("worker reported progress", projected)
        self.assertIn(marker, (self.rundir / "journal.jsonl").read_text())

    def test_legacy_reconcile_suffix_and_unchanged_authorization_agree(self):
        self.prepare(phase="review")
        key = orc.retry_boundary_key(self.state)
        self.state["retry_ledger"] = {
            "version": orc.RETRY_LEDGER_VERSION,
            "boundaries": {key: {
                "version": orc.RETRY_LEDGER_VERSION, "exhausted": False,
                "auto_redispatches": 0, "attempts": [{
                    "attempt_id": "old", "boundary_key": key, "at": orc.now(),
                    "job_id": "old", "reason_code": "crash",
                    "attempt_state": "incomplete", "dispatched": True,
                    "outcome": "failed", "budgeted": True,
                    "failure_class": "transient"}]}}}
        self.state.update({
            "status": "paused", "active_job": None, "active_check": None,
            "pause_reason": ("Reconciled by operator; approval required before "
                             "resume; proven-stopped lane(s) writer-a will "
                             "resume only unfinished work")})
        orc.save(self.rundir, self.state)
        status = orc.status_run("test-run00")
        self.assertNotIn("approval required",
                         status["pause_reason"].casefold())
        self.assertIn("writer-a", status["pause_reason"])
        self.assertEqual(status["decision"]["action"], "orchestrator_resume")
        recovery = orc.recovery_classification(self.reload())
        self.assertEqual(recovery["class"], "resume")
        self.assertEqual(recovery["next_action"], "orchestrator_resume")

        self.prepare(phase="review")
        self.state["retry_ledger"] = {
            "version": orc.RETRY_LEDGER_VERSION,
            "boundaries": {orc.retry_boundary_key(self.state): {
                "version": orc.RETRY_LEDGER_VERSION, "exhausted": False,
                "auto_redispatches": 0, "attempts": [{
                    "attempt_id": "old2",
                    "boundary_key": orc.retry_boundary_key(self.state),
                    "at": orc.now(), "job_id": "old2",
                    "reason_code": "crash", "attempt_state": "incomplete",
                    "dispatched": True, "outcome": "failed",
                    "budgeted": True, "failure_class": "transient"}]}}}
        self.state.update({
            "status": "paused", "active_job": None, "active_check": None,
            "pause_reason": ("Reconciled a proven-stopped attempt; resume to "
                             "revalidate the pending stage; existing "
                             "authorization is unchanged")})
        orc.save(self.rundir, self.state)
        recovery = orc.recovery_classification(self.reload())
        self.assertEqual(recovery["class"], "resume")
        self.assertEqual(recovery["next_action"], "orchestrator_resume")
        self.assertEqual(orc.decision_view(self.reload())["action"],
                         "orchestrator_resume")
        staged = orc.stage_run("test-run00")
        self.assertNotIn("approval required",
                         str(staged.get("pause_reason") or "").casefold())
        recap = orc.recap_run("test-run00")
        self.assertNotIn("approval required",
                         str(recap.get("pause_reason") or "").casefold())

    def test_out_of_run_evidence_blocks_without_models_or_checks(self):
        self.prepare(phase="review")
        import shutil
        outside = self.root / "outside-evidence"
        outside.mkdir()
        original = Path(self.state["verification"]["path"])
        copied = outside / "environment-copy.json"
        shutil.copy2(original, copied)
        record = orc.read_json(copied)
        for command in record.get("commands") or []:
            log = Path(command["log"])
            target = outside / log.name
            shutil.copy2(log, target)
            command["log"] = str(target)
        orc.atomic_json(copied, record)
        self.state["verification"] = {
            "path": str(copied), "passed": True,
            "candidate_hash": record["after_hash"],
            "evidence_version": record["evidence_version"],
            "record_sha256": orc._sha256_file(copied)}
        orc.save(self.rundir, self.state)
        with patch.object(orc, "call_model") as model, \
                patch.object(orc, "run_checks") as checks:
            result = orc.stage_run("test-run00")
        model.assert_not_called()
        checks.assert_not_called()
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["outcome"], "refused")
        self.assertEqual(result["launch"]["state"], "refused")
        self.assertEqual(result["launch"]["model_calls"], 0)
        self.assertFalse(result["launch"]["worker_started"])
        self.assertIn("zero launches", result["launch"]["statement"])
        state = self.reload()
        self.assertIn(state["status"], {"blocked", "paused"})
        self.assertEqual(state["verification_rejection"]["code"],
                         "evidence_outside_run")
        self.assertIn("outside the run", state["pause_reason"])

    def test_foreign_and_missing_evidence_keep_classified_blocks(self):
        self.prepare(phase="review")
        original = Path(self.state["verification"]["path"])
        foreign = self.rundir / "jobs" / "foreign-verification.json"
        record = orc.read_json(original)
        record["run_id"] = "another-run"
        orc.atomic_json(foreign, record)
        self.state["verification"] = {
            "path": str(foreign), "passed": True,
            "candidate_hash": record["after_hash"],
            "evidence_version": record["evidence_version"],
            "record_sha256": orc._sha256_file(foreign)}
        orc.save(self.rundir, self.state)
        with patch.object(orc, "call_model") as model, \
                patch.object(orc, "run_checks") as checks:
            result = orc.stage_run("test-run00")
        model.assert_not_called()
        checks.assert_not_called()
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.reload()["verification_rejection"]["code"],
                         "foreign_run")

        self.prepare(phase="review")
        missing = self.rundir / "jobs" / "missing-verification.json"
        self.state["verification"] = {
            "path": str(missing), "passed": True,
            "candidate_hash": self.state["verification"]["candidate_hash"],
            "evidence_version": orc.VERIFICATION_EVIDENCE_VERSION,
            "record_sha256": "0" * 64}
        orc.save(self.rundir, self.state)
        with patch.object(orc, "call_model") as model, \
                patch.object(orc, "run_checks") as checks:
            result = orc.stage_run("test-run00")
        model.assert_not_called()
        checks.assert_not_called()
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.reload()["verification_rejection"]["code"],
                         "record_missing")

    def test_preterminal_disposition_status_wait_and_terminal_identity(self):
        self.prepare(phase="review")
        attempt = "preterminal-attempt"
        identity = orc.process_identity(os.getpid()) or {}
        self.state.update({"status": "running", "active_attempt": attempt,
                           "active_job": None, "active_check": None})
        orc.save(self.rundir, self.state)
        start_id = "ev-start"
        end_id = "ev-end"
        orc.journal_event(
            self.rundir, self.state, "stage_start", event_id=start_id,
            terminal_event_id=end_id,
            stage="review", role="reviewer", agent_label="Reviewer",
            task="Review", expected="Review result", attempt=attempt,
            owner_pid=os.getpid(), owner_pid_start=identity.get("pid_start"),
            boot_id=orc._boot_identity(), monotonic_started=0)
        source = self.state.get("stage_disposition")
        self.state["stage_disposition"] = {
            "attempt": attempt, "stage": "review", "kind": "rewound",
            "code": "authority_epoch_changed", "reason": "epoch changed",
            "next_action": "orchestrator_stage", "model_calls": 0,
            "at": orc.now()}
        orc.save(self.rundir, self.state)
        status = orc.status_run("test-run00")
        self.assertEqual(status["stage_progress"]["outcome"], "rewound")
        self.assertEqual(status["progress"]["outcome"]["event_id"], end_id)
        waited = orc.wait_run("test-run00", attempt_id=attempt,
                              timeout_seconds=0.05)
        self.assertTrue(waited["pending"])
        self.assertEqual(waited["progress"]["outcome"]["outcome"], "rewound")
        self.assertEqual(waited["progress"]["outcome"]["event_id"], end_id)
        orc.journal_event(
            self.rundir, self.state, "stage_end", event_id=end_id,
            stage="review", role="reviewer", outcome="rewound",
            attempt=attempt, elapsed_seconds=1.0,
            next_action="orchestrator_stage", verdict=None,
            reason_code="authority_epoch_changed")
        after = orc.status_run("test-run00")
        self.assertEqual(after["progress"]["announcement"]["event_id"], start_id)
        self.assertEqual(after["progress"]["outcome"]["event_id"], end_id)
        self.assertEqual(after["stage_progress"]["outcome"], "rewound")

    def test_journal_rotation_preserves_identity_and_typed_outcome(self):
        self.prepare(phase="verify")
        result = orc.stage_run("test-run00")
        self.assertTrue(result["ok"], result)
        status = orc.status_run("test-run00")
        attempt = status["stage_progress"]["attempt_id"]
        before = status["progress"]
        waited_before = orc.wait_run("test-run00", attempt_id=attempt,
                                     timeout_seconds=0.05)
        for index in range(220):
            orc.journal_event(self.rundir, self.state, "stage_heartbeat",
                              heartbeat=index, attempt=attempt)
        after = orc.status_run("test-run00")
        waited_after = orc.wait_run("test-run00", attempt_id=attempt,
                                    timeout_seconds=0.05)
        self.assertEqual(before["announcement"]["event_id"],
                         after["progress"]["announcement"]["event_id"])
        self.assertEqual(before["outcome"]["event_id"],
                         after["progress"]["outcome"]["event_id"])
        self.assertEqual(before["outcome"]["outcome"],
                         after["progress"]["outcome"]["outcome"])
        self.assertEqual(before["outcome"]["reason_code"],
                         after["progress"]["outcome"]["reason_code"])
        self.assertEqual(before["outcome"]["elapsed_seconds"],
                         after["progress"]["outcome"]["elapsed_seconds"])
        self.assertEqual(waited_before["progress"]["outcome"]["event_id"],
                         waited_after["progress"]["outcome"]["event_id"])

    def test_acceptance_epoch_rewind_is_rewound_not_complete(self):
        self.prepare(phase="accept")
        self.state["review"] = {"status": "complete", "findings": [],
                                "summary": "reviewed"}
        self.state["authority_epoch"] = 1
        orc.save(self.rundir, self.state)
        with patch.object(orc, "strong_call") as strong, \
                patch.object(orc, "run_checks") as checks:
            result = orc.stage_run("test-run00")
        strong.assert_not_called()
        checks.assert_not_called()
        self.assertEqual(result["outcome"], "rewound")
        self.assertEqual(result["launch"]["state"], "rewound")
        self.assertEqual(result["launch"]["model_calls"], 0)
        self.assertFalse(result["launch"]["worker_started"])
        self.assertIn("zero launches", result["launch"]["statement"])
        self.assertNotIn("no verdict", result["summary"])
        self.assertEqual(result["next_action"], "orchestrator_stage")
        status = orc.status_run("test-run00")
        self.assertEqual(status["stage_progress"]["outcome"], "rewound")
        self.assertEqual(status["status_line"]["lifecycle"], "rewound")
        self.assertEqual(status["launch"]["statement"],
                         result["launch"]["statement"])
        attempt = status["stage_progress"]["attempt_id"]
        waited = orc.wait_run("test-run00", attempt_id=attempt,
                              timeout_seconds=0.05)
        self.assertEqual(waited["outcome"], "rewound")
        self.assertEqual(waited["launch"]["model_calls"], 0)
        self.assertIn("zero launches", waited["launch"]["statement"])

    def test_late_acceptance_invalidation_is_distinct_from_rewind(self):
        check = self.root / "late-check"
        check.write_text("#!/bin/sh\nexit 0\n")
        check.chmod(0o755)
        self.prepare(phase="accept", checks=[[str(check)]])
        self.state["review"] = {"status": "complete", "findings": [],
                                "summary": "reviewed"}
        orc.save(self.rundir, self.state)

        def approve(*_args, **_kwargs):
            check.write_text("#!/bin/sh\nexit 0\n# changed\n")
            return {"contract_version": 2, "verdict": "approved",
                    "reason": "inspected", "inspected": ["app.py"],
                    "correction": "", "dismissed_findings": []}

        with patch.object(orc, "strong_call", side_effect=approve):
            result = orc.stage_run("test-run00")
        self.assertEqual(result["outcome"], "invalidated")
        self.assertEqual(result["launch"]["state"], "invalidated")
        self.assertEqual(result["launch"]["model_calls"], 1)
        self.assertTrue(result["launch"]["worker_started"])
        self.assertIn("1 model call", result["launch"]["statement"])
        self.assertIn("no model is active", result["launch"]["statement"])
        self.assertNotIn("zero launches", result["launch"]["statement"])
        status = orc.status_run("test-run00")
        self.assertEqual(status["launch"]["model_calls"], 1)
        self.assertTrue(status["launch"]["worker_started"])
        self.assertIn("model call", status["launch"]["statement"])
        attempt = status["stage_progress"]["attempt_id"]
        waited = orc.wait_run("test-run00", attempt_id=attempt,
                              timeout_seconds=0.05)
        self.assertFalse(waited["pending"])
        self.assertEqual(waited["outcome"], "invalidated")
        self.assertEqual(waited["launch"]["model_calls"], 1)
        self.assertEqual(waited["launch"]["statement"],
                         status["launch"]["statement"])
        self.assertEqual(self.reload()["phase"], "verify")

    def test_check_only_invalidation_is_distinct_from_a_model_launch(self):
        self.prepare(phase="integrate")
        attempt = "integration-invalidated"
        identity = orc.process_identity(os.getpid()) or {}
        self.state.update({"status": "blocked", "active_attempt": attempt,
                           "active_job": None, "active_check": None})
        orc.save(self.rundir, self.state)
        orc.journal_event(
            self.rundir, self.state, "stage_start", event_id="int-start",
            terminal_event_id="int-end", stage="integrate", role="architect",
            agent_label="Architect", task="Integrate", expected="Verdict",
            attempt=attempt, owner_pid=os.getpid(),
            owner_pid_start=identity.get("pid_start"),
            boot_id=orc._boot_identity(), monotonic_started=0)
        self.state["stage_disposition"] = {
            "attempt": attempt, "stage": "integrate", "kind": "invalidated",
            "code": "log_bytes_changed", "reason": "check log changed",
            "next_action": "orchestrator_stage", "model_calls": 0,
            "at": orc.now()}
        orc.save(self.rundir, self.state)
        status = orc.status_run("test-run00")
        launch = status["launch"]
        self.assertEqual(launch["state"], "invalidated")
        self.assertFalse(launch["worker_started"])
        self.assertEqual(launch["model_calls"], 0)
        self.assertIn("integration/check", launch["statement"])
        self.assertNotIn("zero launches", launch["statement"])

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

    def test_superseded_batch_evidence_allows_one_fresh_integration_pass(self):
        self._accept_two_batches()
        approved = {"contract_version": 2, "verdict": "approved",
                    "reason": "integrated", "inspected": ["app.py"],
                    "correction": "", "dismissed_findings": []}
        with patch.object(orc, "run_checks", wraps=orc.run_checks) as checks, \
                patch.object(orc, "strong_call",
                             return_value=dict(approved)) as strong:
            result = orc.stage_run("test-run00")
        self.assertTrue(result["ok"], result)
        self.assertEqual(checks.call_count, 1)
        self.assertEqual(strong.call_count, 1)
        state = self.reload()
        self.assertEqual(state["status"], "complete")
        self.assertEqual(result["outcome"], "complete")

    def test_tampered_superseded_batch_log_blocks_before_integration_checks(self):
        state = self._accept_two_batches()
        reference = state["accepted_batches"][0]["verification"]
        record = orc.read_json(Path(reference["path"]))
        log = Path(record["commands"][0]["log"])
        log.write_bytes(log.read_bytes() + b"\ntampered\n")
        approved = {"contract_version": 2, "verdict": "approved",
                    "reason": "integrated", "inspected": ["app.py"],
                    "correction": "", "dismissed_findings": []}
        with patch.object(orc, "run_checks") as checks, \
                patch.object(orc, "strong_call") as strong:
            result = orc.stage_run("test-run00")
        checks.assert_not_called()
        strong.assert_not_called()
        self.assertFalse(result["ok"], result)
        state = self.reload()
        self.assertEqual(state["verification_rejection"]["code"],
                         "log_bytes_changed")
        self.assertEqual(state["phase"], "integrate")

    def test_acceptance_missing_record_blocks_before_load_rewind(self):
        self.prepare(phase="accept")
        self.state["review"] = {"status": "complete", "findings": [],
                                "summary": "reviewed"}
        missing = self.rundir / "jobs" / "missing-accept.json"
        self.state["verification"] = {
            "path": str(missing), "passed": True,
            "candidate_hash": self.state["verification"]["candidate_hash"],
            "evidence_version": orc.VERIFICATION_EVIDENCE_VERSION,
            "record_sha256": "0" * 64}
        orc.save(self.rundir, self.state)
        with patch.object(orc, "strong_call") as strong, \
                patch.object(orc, "run_checks") as checks:
            result = orc.stage_run("test-run00")
        strong.assert_not_called()
        checks.assert_not_called()
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["outcome"], "refused")
        self.assertEqual(result["launch"]["model_calls"], 0)
        state = self.reload()
        self.assertIn(state["status"], {"blocked", "paused"})
        self.assertEqual(state["verification_rejection"]["code"],
                         "record_missing")
        self.assertEqual(state["phase"], "accept")

    def test_integration_out_of_run_or_missing_source_blocks_before_checks(self):
        self.prepare(phase="integrate")
        self.state.update({
            "phase": "integrate", "batch_index": 1,
            "accepted_batches": [{
                "index": 0, "verification": dict(self.state["verification"])}],
            "single_batch_fast_path": False})
        outside = self.root / "outside-integration"
        outside.mkdir()
        source = Path(self.state["verification"]["path"])
        copied = outside / "environment-copy.json"
        import shutil
        shutil.copy2(source, copied)
        record = orc.read_json(copied)
        for command in record.get("commands") or []:
            log = Path(command["log"])
            target = outside / log.name
            shutil.copy2(log, target)
            command["log"] = str(target)
        orc.atomic_json(copied, record)
        self.state["accepted_batches"][0]["verification"] = {
            "path": str(copied), "passed": True,
            "candidate_hash": record["after_hash"],
            "evidence_version": record["evidence_version"],
            "record_sha256": orc._sha256_file(copied)}
        orc.save(self.rundir, self.state)
        with patch.object(orc, "strong_call") as strong, \
                patch.object(orc, "run_checks") as checks:
            result = orc.stage_run("test-run00")
        strong.assert_not_called()
        checks.assert_not_called()
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["outcome"], "refused")
        state = self.reload()
        self.assertEqual(state["verification_rejection"]["code"],
                         "evidence_outside_run")
        self.assertEqual(state["phase"], "integrate")

        self.prepare(phase="integrate")
        self.state.update({
            "phase": "integrate", "batch_index": 1,
            "accepted_batches": [{
                "index": 0, "verification": {
                    "path": str(self.rundir / "jobs" / "gone.json"),
                    "passed": True, "record_sha256": "0" * 64,
                    "candidate_hash": self.state["verification"]["candidate_hash"],
                    "evidence_version": orc.VERIFICATION_EVIDENCE_VERSION}}],
            "single_batch_fast_path": False})
        orc.save(self.rundir, self.state)
        with patch.object(orc, "strong_call") as strong, \
                patch.object(orc, "run_checks") as checks:
            result = orc.stage_run("test-run00")
        strong.assert_not_called()
        checks.assert_not_called()
        self.assertFalse(result["ok"], result)
        self.assertEqual(self.reload()["verification_rejection"]["code"],
                         "record_missing")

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
