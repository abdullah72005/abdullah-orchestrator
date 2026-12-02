"""Batch 01 correction R01: retry reservations close atomically.

Covers Finding 4: a lost supervisor must not strand a dispatched attempt; a
genuine result is recovered without another paid call; proved-incomplete and
unresolved ownership are distinguished; the exhausted/action-blocked boundary
has a real operator command; and the two-attempt ceiling plus deterministic
refusal stay bounded.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_orchestrator as baseline  # noqa: E402

orc = baseline.orc

PLAN_REPORT = {
    "contract_version": 2, "status": "complete", "summary": "plan",
    "invariants": ["keep working"],
    "batches": [{
        "title": "batch", "goal": "change app", "acceptance": ["works"],
        "checks": [["true"]], "risk": "ordinary",
        "verification_purpose": None, "repeat_checks": None, "writers": []}],
    "blocker": "",
    "required_exploration": {"job_id": "", "scope_satisfied": True},
}

FAKE_CLI = '''#!/usr/bin/env python3
import json, os, pathlib, sys
args = sys.argv[1:]
pathlib.Path(os.environ["FAKE_COUNT"]).open("a").write("call\\n")
if os.environ.get("FAKE_MODE") == "crash":
    sys.exit(1)
if os.environ.get("FAKE_MODE") == "bad_contract":
    report = json.loads(os.environ["FAKE_REPORT"])
    report["contract_version"] = 1
else:
    report = json.loads(os.environ["FAKE_REPORT"])
out = pathlib.Path(args[args.index("--output-last-message") + 1])
out.write_text(json.dumps(report))
'''

AGENT_MARKERS = ("ABDULLAH_JOB_ID", "ABDULLAH_RUN_ID", "ABDULLAH_CHECK_TOKEN",
                 "ABDULLAH_PARENT_JOB", "ABDULLAH_AGENT_CONTEXT")


class _FakeTty:
    def isatty(self):
        return True


def _human_operator_env():
    return patch.dict(os.environ, {marker: "" for marker in AGENT_MARKERS})


class RetryRecoveryTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        baseline.fast_route_resolution(self)
        fakebin = self.root / "retry-bin"
        fakebin.mkdir()
        script = fakebin / "fake_cli.py"
        script.write_text(FAKE_CLI)
        script.chmod(0o755)
        (fakebin / "codex").symlink_to(script)
        self.fake_bin = fakebin
        self.count_file = self.root / "paid-calls.txt"
        self.state.update({
            "phase": "plan", "plan": None, "plan_approval": True,
            "contract_version_required": 2, "retry_ledger":
                {"version": orc.RETRY_LEDGER_VERSION, "boundaries": {}}})
        orc.save(self.rundir, self.state)

    def _env(self, mode="ok", report=None):
        return patch.dict(os.environ, {
            "PATH": f"{self.fake_bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE_COUNT": str(self.count_file),
            "FAKE_REPORT": json.dumps(report or PLAN_REPORT),
            "FAKE_MODE": mode, "OPENAI_API_KEY": ""})

    def paid_calls(self):
        if not self.count_file.exists():
            return 0
        return len([line for line in self.count_file.read_text().splitlines()
                    if line.strip()])

    def reload(self):
        return orc.read_json(self.rundir / "state.json")

    def attempts(self, state=None):
        state = state or self.reload()
        records = []
        for boundary in ((state.get("retry_ledger") or {})
                         .get("boundaries") or {}).values():
            records.extend(boundary.get("attempts") or [])
        return records

    def boundary(self, state=None):
        state = state or self.reload()
        key = orc.retry_boundary_key(state)
        ledger = state.get("retry_ledger") or {}
        return key, (ledger.get("boundaries") or {}).get(key) or {}

    def stage(self, mode="ok"):
        with self._env(mode):
            return orc.stage_run("test-run00")

    def resume(self):
        return orc.resume_run("test-run00")

    def write_call(self):
        self.count_file.write_text("call\n")

    def stopped(self):
        return patch.object(
            orc, "inspect_execution",
            return_value={"stopped": True, "survivors": [], "reasons": [],
                          "liveness": {"alive": False}})

    def test_stage_dispatches_once_and_closes_the_reservation(self):
        result = self.stage()
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(self.paid_calls(), 1)
        state = self.reload()
        records = self.attempts(state)
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual(record["outcome"], "complete")
        self.assertEqual(record["attempt_state"], "completed")
        self.assertEqual(record["job_id"], state["completed_jobs"][-1]["id"])

    def test_lost_result_with_durable_completion_is_recovered_without_call(self):
        self.stage()
        self.assertEqual(self.paid_calls(), 1)
        state = self.reload()
        job = state["completed_jobs"][-1]
        record = self.attempts(state)[0]
        # Simulate the supervisor dying after the child completed but before it
        # recorded either the completion or the ledger outcome.
        state["completed_jobs"] = []
        state.update({
            "status": "running", "phase": "plan", "plan": None,
            "plan_version": None, "plan_revision": 0, "batch_index": 0,
            "last_consumed_job_id": None,
            "active_job": {**job, "status": "dispatched"}})
        record.update({
            "outcome": None, "attempt_state": "dispatched",
            "failure_class": None, "budgeted": None})
        record.pop("finished_at", None)
        orc.save(self.rundir, state)

        with self.stopped():
            result = self.stage()
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(self.paid_calls(), 1)
        state = self.reload()
        record = self.attempts(state)[0]
        self.assertEqual(record["outcome"], "complete")
        self.assertEqual(record["attempt_state"], "recovered")
        self.assertEqual(record["reason_code"], "recovered_result")
        self.assertFalse(record["budgeted"])
        self.assertIsNone(state.get("active_job"))

    def test_abrupt_exit_without_completion_is_reconciled_then_one_retry(self):
        self.stage("crash")
        self.assertEqual(self.paid_calls(), 1)
        state = self.reload()
        # Rewind the closure to the exact crash window: the child had launched
        # (and was paid) but the supervisor never recorded an outcome.
        record = self.attempts(state)[0]
        record.update({
            "outcome": None, "attempt_state": "dispatched",
            "failure_class": None, "budgeted": None})
        record.pop("finished_at", None)
        state["status"] = "uncertain"
        orc.save(self.rundir, state)

        with self.stopped():
            reconciled = orc.reconcile_run("test-run00")
        self.assertEqual(reconciled["status"], "paused")
        state = self.reload()
        record = self.attempts(state)[0]
        self.assertEqual(record["outcome"], "failed")
        self.assertEqual(record["attempt_state"], "incomplete")
        self.assertEqual(record["failure_class"], "transient")
        self.assertTrue(record["budgeted"])
        self.assertIsNone(state.get("active_job"))

        self.resume()
        self.stage()
        self.assertEqual(self.paid_calls(), 2)

    def test_no_active_job_pending_record_is_unresolved_not_stranded(self):
        state = self.reload()
        key = orc.retry_boundary_key(state)
        state["status"] = "uncertain"
        state["active_job"] = None
        state["active_check"] = None
        state["retry_ledger"] = {
            "version": orc.RETRY_LEDGER_VERSION,
            "boundaries": {key: {
                "version": orc.RETRY_LEDGER_VERSION, "attempts": [{
                    "attempt_id": "ghost-attempt", "boundary_key": key,
                    "at": orc.now(), "job_id": "ghost-job",
                    "reason_code": "reserved", "attempt_state": "dispatched",
                    "dispatched": True, "outcome": None, "budgeted": None,
                    "failure_class": None}],
                "exhausted": False, "auto_redispatches": 0}}}
        orc.save(self.rundir, state)
        self.assertEqual(orc.next_action_for(state), "orchestrator_reconcile")

        result = orc.reconcile_run("test-run00")
        self.assertEqual(result["status"], "paused")
        state = self.reload()
        record = self.attempts(state)[0]
        self.assertEqual(record["attempt_state"], "unresolved")
        self.assertEqual(record["reason_code"], "no_active_job_ownership")
        self.assertFalse(record["budgeted"])
        self.assertEqual(orc.next_action_for(state), "orchestrator_resume")

        self.resume()
        self.stage()
        self.assertEqual(self.paid_calls(), 1)

    def test_two_attempt_ceiling_and_real_operator_resolution(self):
        self.stage("crash")
        with self.stopped():
            orc.reconcile_run("test-run00")
        self.resume()
        self.stage("crash")
        self.assertEqual(self.paid_calls(), 2)
        with self.stopped():
            orc.reconcile_run("test-run00")
        state = self.reload()
        record = self.attempts(state)[0]
        self.assertTrue(record["budgeted"])
        self.assertTrue((record.get("boundary_key") and
                         ((state["retry_ledger"]["boundaries"]
                           [record["boundary_key"]]).get("exhausted"))))

        decision = orc.decision_view(state)
        self.assertEqual(decision["reason_code"], "retry_exhausted")
        self.assertIn("retry-boundary", decision["action"])
        self.assertIn("--confirm retry-boundary:test-run00", decision["action"])

        self.resume()
        blocked = self.stage()
        self.assertFalse(blocked.get("ok", False), blocked)
        self.assertIn("retry", str(blocked.get("error")).casefold())
        self.assertEqual(self.paid_calls(), 2)

        token = "retry-boundary:test-run00"
        with _human_operator_env(), patch.object(orc.sys, "stdin", _FakeTty()):
            with self.assertRaisesRegex(RuntimeError, "Confirmation mismatch"):
                orc.reset_retry_boundary_run(
                    "test-run00", "material change", "retry-boundary:wrong")
            reset = orc.reset_retry_boundary_run(
                "test-run00", "material change", token)
        self.assertTrue(reset["ok"])
        state = self.reload()
        self.assertFalse(state["retry_ledger"]["boundaries"][
            record["boundary_key"]]["exhausted"])
        self.assertEqual(state["retry_ledger"]["boundaries"][
            record["boundary_key"]]["attempts"], [])
        self.resume()
        self.stage()
        self.assertEqual(self.paid_calls(), 3)

    def test_deterministic_refusal_does_not_become_a_resume_loop(self):
        result = self.stage("bad_contract")
        self.assertFalse(result.get("ok", False), result)
        self.assertEqual(self.paid_calls(), 1)
        state = self.reload()
        record = self.attempts(state)[0]
        self.assertEqual(record["failure_class"], "deterministic")
        self.assertTrue(record["budgeted"])
        self.assertTrue(state["retry_ledger"]["boundaries"][
            record["boundary_key"]]["exhausted"])
        decision = orc.decision_view(state)
        self.assertEqual(decision["reason_code"], "retry_exhausted")
        self.assertIn("operator: retry-boundary", decision["action"])

        with self.stopped():
            orc.reconcile_run("test-run00")
        self.resume()
        blocked = self.stage()
        self.assertFalse(blocked.get("ok", False), blocked)
        self.assertEqual(self.paid_calls(), 1)

    def test_existing_correction_budget_is_not_reset(self):
        maximum = self.cfg["limits"]["max_corrections_per_batch"]
        self.state.update({"phase": "implement", "status": "running",
                           "corrections": maximum})
        orc.save(self.rundir, self.state)
        state = self.reload()
        with patch.object(orc, "save"):
            orc.handle_repair(self.rundir, state, self.cfg, "fix the parser")
        self.assertEqual(state["corrections"], maximum + 1)
        self.assertIn("Correction budget exhausted", state["pause_reason"])
        result = orc.reset_retry_boundary(state, reason="material replan")
        self.assertTrue(result["ok"])
        self.assertEqual(state["corrections"], maximum + 1)

    def test_status_uses_typed_source_evidence_not_pause_prose(self):
        state = self.reload()
        state.update({"status": "paused",
                      "pause_reason": "source changed during verification"})
        self.assertNotEqual(orc.decision_view(state)["reason_code"],
                            "source_changed")
        state["source_boundary_conflict"] = {
            "version": 1, "batch_index": 0, "reason": "typed conflict"}
        self.assertEqual(orc.decision_view(state)["reason_code"],
                         "source_changed")


if __name__ == "__main__":
    unittest.main()
