"""v1.3.2 correction 06: acknowledged-stop projection, lane keys, terminal recovery."""
from __future__ import annotations

import copy
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc

AUTOMATIC = {"version": orc.CONTINUATION_VERSION, "enabled": True,
             "mode": "per_run_local_supervisor",
             "created_at": "2026-01-01T00:00:00+00:00",
             "reason": "test automatic"}


def _plan():
    return {"contract_version": 2, "status": "complete", "summary": "plan",
            "invariants": [], "blocker": "",
            "batches": [{"title": "batch", "goal": "change",
                         "acceptance": ["done"], "checks": [["true"]],
                         "risk": "ordinary"}]}


def transient_attempt(key, attempt_id="a1", *, stopped=True,
                      source_intact=True):
    finished = orc.now()
    return {"attempt_id": attempt_id, "boundary_key": key, "at": finished,
            "finished_at": finished, "job_id": "job-" + attempt_id,
            "reason_code": "transient_error", "attempt_state": "incomplete",
            "dispatched": True, "outcome": "failed", "budgeted": True,
            "failure_class": "transient", "stopped": stopped,
            "source_intact": source_intact}


class Correction06Tests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        baseline.fast_route_resolution(self)

    def reload(self):
        return orc.read_json(self.rundir / "state.json")

    def paused_automatic(self):
        self.state.update(
            status="paused", phase="review", pause_reason="proven transient",
            automatic_continuation=copy.deepcopy(AUTOMATIC),
            plan=_plan(), plan_version="plan-version", plan_revision=1,
            amendment_epoch=0,
            plan_authority={"approved": True, "plan_version": "plan-version",
                            "plan_revision": 1, "amendment_epoch": 0},
            active_job=None, active_check=None)
        orc.save(self.rundir, self.state)

    def recovery_record(self, key, *, state="cooling", attempts=1,
                        next_attempt_at=None, expires_at=None,
                        exhausted=False):
        record = {
            "version": orc.AUTOMATIC_RECOVERY_POLICY_VERSION,
            "enabled": True, "policy": orc._recovery_policy_descriptor(),
            "boundary_key": key, "attempts": attempts,
            "window_started_at": orc._timestamp_at(
                orc._clock_moment() - orc.dt.timedelta(hours=1)),
            "window_expires_at": expires_at or orc._timestamp_at(
                orc._clock_moment() + orc.dt.timedelta(hours=1)),
            "next_attempt_at": next_attempt_at,
            "last_failure_class": "transient", "last_failure_at": orc.now(),
            "exhausted": exhausted, "state": state}
        state_now = self.reload()
        state_now["automatic_recovery"] = record
        state_now["automatic_recovery_by_boundary"] = {key: record}
        orc.save(self.rundir, state_now)
        return record

    # -- 1. acknowledged stop projection --------------------------------
    def _publisher(self, payload):
        receipt = threading.Event()
        release = threading.Event()
        real_atomic = orc.atomic_json
        blocked = {"done": False}

        def delayed_atomic(path, value):
            path = Path(path)
            result = real_atomic(path, value)
            if (path.name == getattr(orc, "RUN_STOP_FILE", "run-stop.json")
                    and value.get("action") == "pause"
                    and not blocked["done"]):
                blocked["done"] = True
                receipt.set()
                release.wait(10)
            return result

        def run():
            orc._atomic_control_json(self.rundir, payload)

        with patch.object(orc, "atomic_json", side_effect=delayed_atomic):
            thread = threading.Thread(target=run)
            thread.start()
            self.assertTrue(receipt.wait(5), "durable receipt was not written")
            return thread, release

    def test_delayed_copy_of_acknowledged_stop_is_inert(self):
        self.paused_automatic()
        payload = {"action": "pause", "request_id": None,
                   "interrupt": {"reason": "operator stop",
                                 "at": "2026-01-01T00:00:00+00:00"}}
        thread, release = self._publisher(payload)
        try:
            with patch.object(orc, "permission_preflight",
                              return_value={"ok": True, "missing": []}):
                resumed = orc.resume_run("test-run00")
            self.assertTrue(resumed["ok"], resumed)
        finally:
            release.set()
            thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(orc._run_cancel_action(self.rundir), "run")
        status = orc.status_run("test-run00")
        self.assertEqual(status["status"], "running")
        self.assertEqual(status["next_action"], "orchestrator_stage")
        with patch.object(orc, "advance") as advance:
            admitted = orc.stage_run("test-run00", _owner=True)
        advance.assert_called_once()
        self.assertNotEqual(admitted.get("outcome"), "paused")

    def test_distinct_stop_during_the_same_interval_stays_authoritative(self):
        self.paused_automatic()
        payload = {"action": "pause",
                   "interrupt": {"reason": "same text",
                                 "at": "2026-01-01T00:00:00+00:00"}}
        thread, release = self._publisher(payload)
        try:
            with patch.object(orc, "permission_preflight",
                              return_value={"ok": True, "missing": []}):
                resumed = orc.resume_run("test-run00")
            self.assertTrue(resumed["ok"], resumed)
            # Identical content and timestamp, but a distinct publication.
            orc._atomic_control_json(self.rundir, copy.deepcopy(payload))
            self.assertEqual(orc._run_cancel_action(self.rundir), "pause")
        finally:
            release.set()
            thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(orc._run_cancel_action(self.rundir), "pause")
        with patch.object(orc, "advance") as advance:
            blocked = orc.stage_run("test-run00", _owner=True)
        advance.assert_not_called()
        self.assertTrue((blocked.get("error") or ""), blocked)

    # -- 2. exact lane key propagation ----------------------------------
    def _automatic_implement(self):
        self.state.update(
            status="paused", phase="implement", pause_reason="transient",
            automatic_continuation=copy.deepcopy(AUTOMATIC),
            plan=_plan(), plan_version="plan-version", plan_revision=1,
            amendment_epoch=0,
            plan_authority={"approved": True, "plan_version": "plan-version",
                            "plan_revision": 1, "amendment_epoch": 0},
            active_job=None, active_check=None)
        orc.save(self.rundir, self.state)

    def test_lane_cooldown_never_moves_to_the_phase_key(self):
        self._automatic_implement()
        state = self.reload()
        lane_a = orc.retry_boundary_key(state, lane="lane-a")
        reservation = orc.reserve_stage_attempt(
            state, phase="implement", batch_index=0, lane="lane-a")
        self.assertTrue(reservation["allowed"], reservation)
        self.assertEqual(reservation["boundary_key"], lane_a)
        orc.save(self.rundir, state)
        orc.record_stage_attempt_outcome(
            state, reservation["attempt"], outcome="failed",
            failure_class="transient", reason_code="transient_error",
            stopped=True, source_intact=True, budgeted=True,
            attempt_state="incomplete")
        record = state["automatic_recovery_by_boundary"][lane_a]
        record["next_attempt_at"] = orc._timestamp_at(
            orc._clock_moment() + orc.dt.timedelta(minutes=5))
        record["window_expires_at"] = orc._timestamp_at(
            orc._clock_moment() + orc.dt.timedelta(hours=1))
        orc.save(self.rundir, state)

        state = self.reload()
        refused = orc.reserve_stage_attempt(
            state, phase="implement", batch_index=0, lane="lane-a")
        self.assertEqual(refused["reason_code"], "recovery_cooling")

        lane_b = orc.retry_boundary_key(state, lane="lane-b")
        reservation_b = orc.reserve_stage_attempt(
            state, phase="implement", batch_index=0, lane="lane-b")
        self.assertTrue(reservation_b["allowed"], reservation_b)
        orc.save(self.rundir, state)
        orc.record_stage_attempt_outcome(
            state, reservation_b["attempt"], outcome="complete",
            reason_code="complete", attempt_state="completed")
        orc.save(self.rundir, state)

        after_b = self.reload()
        self.assertIn(lane_a, after_b["automatic_recovery_by_boundary"])
        self.assertNotIn(orc.retry_boundary_key(after_b), 
                         after_b["automatic_recovery_by_boundary"],
                         "lane timing must not collapse to the phase key")
        still = orc.reserve_stage_attempt(
            after_b, phase="implement", batch_index=0, lane="lane-a")
        self.assertEqual(still["reason_code"], "recovery_cooling",
                         "lane B completion must not release lane A")
        self.assertNotIn(lane_b, after_b["automatic_recovery_by_boundary"])
        orc.reset_retry_boundary(
            after_b, lane="lane-a", reason="operator approved lane A")
        self.assertEqual(
            after_b["retry_ledger"]["boundaries"][lane_a]["attempts"], [])
        self.assertEqual(
            after_b["automatic_recovery_by_boundary"][lane_a]["attempts"], 0)
        reopened = orc.reserve_stage_attempt(
            after_b, phase="implement", batch_index=0, lane="lane-a")
        self.assertTrue(reopened["allowed"], reopened)

    def test_late_lane_closure_uses_the_producing_boundary(self):
        self._automatic_implement()
        state = self.reload()
        lane_a = orc.retry_boundary_key(state, lane="lane-a")
        reservation = orc.reserve_stage_attempt(
            state, phase="implement", batch_index=0, lane="lane-a")
        attempt = reservation["attempt"]
        orc.save(self.rundir, state)
        state["phase"] = "review"
        orc.save(self.rundir, state)
        state = self.reload()
        orc.record_stage_attempt_outcome(
            state, attempt, outcome="failed", failure_class="transient",
            reason_code="transient_error", stopped=True, source_intact=True,
            budgeted=True, attempt_state="incomplete")
        orc.save(self.rundir, state)
        state = self.reload()
        self.assertIn(lane_a, state["automatic_recovery_by_boundary"])
        self.assertNotIn(orc.retry_boundary_key(state),
                         state["automatic_recovery_by_boundary"])

    # -- 3. terminal expired recovery -----------------------------------
    def _terminal_state(self, *, state_name="expired", exhausted=False):
        self.paused_automatic()
        self.state["status"] = "blocked"
        self.state["pause_reason"] = "Automatic recovery is unavailable"
        self.state["verification"] = {"path": str(self.rundir / "verify.json"),
                                      "digest": "v" * 64, "candidate_hash": "c" * 64}
        key = orc.retry_boundary_key(self.state)
        expires = (orc._timestamp_at(orc._clock_moment()
                                     - orc.dt.timedelta(minutes=1))
                   if state_name == "expired" else None)
        record = {
            "version": orc.AUTOMATIC_RECOVERY_POLICY_VERSION,
            "enabled": True, "policy": orc._recovery_policy_descriptor(),
            "boundary_key": key, "attempts": 5 if exhausted else 1,
            "window_started_at": orc._timestamp_at(
                orc._clock_moment() - orc.dt.timedelta(hours=2)),
            "window_expires_at": expires or orc._timestamp_at(
                orc._clock_moment() + orc.dt.timedelta(hours=1)),
            "next_attempt_at": None, "last_failure_class": "transient",
            "last_failure_at": orc.now(), "exhausted": exhausted,
            "state": state_name}
        self.state["retry_ledger"] = {
            "version": orc.RETRY_LEDGER_VERSION,
            "boundaries": {key: {
                "version": orc.RETRY_LEDGER_VERSION,
                "attempts": [transient_attempt(key, "a%d" % i)
                             for i in range(5 if exhausted else 1)],
                "exhausted": exhausted,
                "exhausted_reason": "retry_budget" if exhausted else None,
                "auto_redispatches": 1}}}
        self.state["automatic_recovery_by_boundary"] = {key: record}
        self.state["automatic_recovery"] = record
        orc.save(self.rundir, self.state)
        return key

    def test_expired_and_exhausted_recovery_allow_one_terminal_answer(self):
        for state_name, exhausted, reason in (
                ("expired", False, "recovery_expired"),
                ("exhausted", True, "retry_exhausted")):
            with self.subTest(state_name=state_name):
                key = self._terminal_state(state_name=state_name,
                                           exhausted=exhausted)
                status = orc.status_run("test-run00")
                self.assertEqual(status["status"], "blocked")
                self.assertEqual(status["next_action"], "none")
                self.assertTrue(status["final_allowed"])
                self.assertEqual(status["decision"]["action"], "none")
                self.assertEqual(status["decision"]["reason_code"], reason)
                self.assertEqual(status["verification"],
                                 self.reload()["verification"])
                waited = orc.wait_run("test-run00", timeout_seconds=0.2)
                self.assertEqual(waited.get("next_action"), "none")
                self.assertTrue(waited.get("final_allowed"))
                self.assertNotIn("operator:",
                                 str(status["decision"].get("action")))

    def test_cooldown_and_live_attempt_stay_monitor_only(self):
        self.paused_automatic()
        key = orc.retry_boundary_key(self.state)
        record = {
            "version": orc.AUTOMATIC_RECOVERY_POLICY_VERSION,
            "enabled": True, "policy": orc._recovery_policy_descriptor(),
            "boundary_key": key, "attempts": 1,
            "window_started_at": orc._timestamp_at(
                orc._clock_moment() - orc.dt.timedelta(minutes=1)),
            "window_expires_at": orc._timestamp_at(
                orc._clock_moment() + orc.dt.timedelta(hours=1)),
            "next_attempt_at": orc._timestamp_at(
                orc._clock_moment() + orc.dt.timedelta(minutes=5)),
            "last_failure_class": "transient", "last_failure_at": orc.now(),
            "exhausted": False, "state": "cooling"}
        self.state["retry_ledger"] = {
            "version": orc.RETRY_LEDGER_VERSION,
            "boundaries": {key: {
                "version": orc.RETRY_LEDGER_VERSION,
                "attempts": [transient_attempt(key)], "exhausted": False,
                "auto_redispatches": 1}}}
        self.state["automatic_recovery_by_boundary"] = {key: record}
        self.state["automatic_recovery"] = record
        orc.save(self.rundir, self.state)
        status = orc.status_run("test-run00")
        self.assertEqual(status["next_action"], "orchestrator_status")
        self.assertFalse(status["final_allowed"])
        self.assertEqual(status["decision"]["reason_code"], "recovery_cooling")


if __name__ == "__main__":
    unittest.main()
