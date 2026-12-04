"""v1.3.2 correction 07: receipt authority and owner-finalization projection."""
from __future__ import annotations

import copy
import subprocess
import threading
import time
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


def _transient(key, attempt_id="a1"):
    finished = orc.now()
    return {"attempt_id": attempt_id, "boundary_key": key, "at": finished,
            "finished_at": finished, "job_id": "job-" + attempt_id,
            "reason_code": "transient_error", "attempt_state": "incomplete",
            "dispatched": True, "outcome": "failed", "budgeted": True,
            "failure_class": "transient", "stopped": True,
            "source_intact": True}


class Correction07Tests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
    tearDown = baseline.ControlTests.tearDown

    def setUp(self):
        baseline.ControlTests.setUp(self)
        baseline.fast_route_resolution(self)

    def reload(self):
        return orc.read_json(self.rundir / "state.json")

    def paused_automatic(self, *, phase="review"):
        self.state.update(
            status="paused", phase=phase, pause_reason="proven transient",
            automatic_continuation=copy.deepcopy(AUTOMATIC),
            plan=_plan(), plan_version="plan-version", plan_revision=1,
            amendment_epoch=0,
            plan_authority={"approved": True, "plan_version": "plan-version",
                            "plan_revision": 1, "amendment_epoch": 0},
            active_job=None, active_check=None)
        orc.save(self.rundir, self.state)

    def resume(self):
        with patch.object(orc, "permission_preflight",
                          return_value={"ok": True, "missing": []}), \
                patch.object(orc, "_ensure_continuation_owner"):
            return orc.resume_run("test-run00")

    def start_delayed_publisher(self, reason, *, block):
        """Publish a real Stop; optionally hold after its durable receipt."""
        receipt = threading.Event()
        release = threading.Event()
        real_atomic = orc.atomic_json
        seen = {"blocked": False}

        def hook(path, value):
            path = Path(path)
            result = real_atomic(path, value)
            if (block and not seen["blocked"]
                    and path.name == getattr(orc, "RUN_STOP_FILE",
                                             "run-stop.json")
                    and value.get("action") == "pause"
                    and (value.get("interrupt") or {}).get("reason") == reason):
                seen["blocked"] = True
                receipt.set()
                release.wait(10)
            return result

        context = patch.object(orc, "atomic_json", side_effect=hook)
        context.start()
        payload = {"action": "pause",
                   "interrupt": {"reason": reason,
                                 "at": "2026-01-01T00:00:00+00:00"}}
        thread = threading.Thread(
            target=lambda: orc._atomic_control_json(self.rundir, payload))
        thread.start()
        if block:
            self.assertTrue(receipt.wait(5), "durable receipt was not written")
        return thread, release, context

    # -- 1. durable receipt authority -----------------------------------
    def test_two_acks_then_delayed_a_copy_stays_inert(self):
        self.paused_automatic()
        thread_a, release_a, context = self.start_delayed_publisher(
            "A", block=True)
        try:
            self.assertTrue(self.resume()["ok"])
            thread_b, release_b, context_b = self.start_delayed_publisher(
                "B", block=False)
            thread_b.join(timeout=5)
            release_b.set()
            context_b.stop()
            self.assertTrue(self.resume()["ok"])
            self.assertEqual(orc._run_cancel_action(self.rundir), "run")
            release_a.set()
            thread_a.join(timeout=10)
        finally:
            release_a.set()
            context.stop()
        self.assertFalse(thread_a.is_alive())
        self.assertEqual(orc._run_cancel_action(self.rundir), "run")
        ack = orc._read_control_ack(self.rundir)
        reasons = [(entry.get("request_id") or "") for entry
                   in ack.get("acknowledged") or []]
        self.assertGreaterEqual(len(reasons), 2)
        status = orc.status_run("test-run00")
        self.assertEqual(status["next_action"], "orchestrator_stage")
        with patch.object(orc, "advance") as advance:
            orc.stage_run("test-run00", _owner=True)
        advance.assert_called_once()

    def test_delayed_a_copy_while_b_is_unacked_names_b(self):
        self.paused_automatic()
        thread_a, release_a, context = self.start_delayed_publisher(
            "A", block=True)
        try:
            self.assertTrue(self.resume()["ok"])
            thread_b, release_b, context_b = self.start_delayed_publisher(
                "B", block=False)
            thread_b.join(timeout=5)
            release_b.set()
            context_b.stop()
            self.assertEqual(orc._run_cancel_action(self.rundir), "pause")
            release_a.set()
            thread_a.join(timeout=10)
        finally:
            release_a.set()
            context.stop()
        self.assertFalse(thread_a.is_alive())
        effective = orc._effective_control(self.rundir)
        self.assertEqual(effective.get("action"), "pause")
        self.assertEqual((effective.get("interrupt") or {}).get("reason"), "B")
        status = orc.status_run("test-run00")
        self.assertEqual(status["status"], "running")
        with patch.object(orc, "advance") as advance:
            blocked = orc.stage_run("test-run00", _owner=True)
        advance.assert_not_called()
        self.assertTrue(blocked.get("error"), blocked)

    def test_delayed_copy_does_not_block_explicit_resume_of_b(self):
        self.paused_automatic()
        thread_a, release_a, context = self.start_delayed_publisher(
            "A", block=True)
        try:
            self.assertTrue(self.resume()["ok"])
            thread_b, release_b, context_b = self.start_delayed_publisher(
                "B", block=False)
            thread_b.join(timeout=5)
            release_b.set()
            context_b.stop()
            release_a.set()
            thread_a.join(timeout=10)
            self.assertTrue(self.resume()["ok"],
                            "delayed A copy must not refuse B's resume")
        finally:
            release_a.set()
            context.stop()
        self.assertFalse(thread_a.is_alive())
        self.assertEqual(orc._run_cancel_action(self.rundir), "run")

    # -- 2. exhausted owner finalization --------------------------------
    def _exhausted_state(self, *, state_name="exhausted", exhausted=True):
        self.paused_automatic(phase="review")
        self.state["status"] = "blocked"
        self.state["pause_reason"] = "Automatic recovery is unavailable"
        self.state["verification"] = {"path": str(self.rundir / "verify.json"),
                                      "digest": "v" * 64,
                                      "candidate_hash": "c" * 64}
        key = orc.retry_boundary_key(self.state)
        record = {
            "version": orc.AUTOMATIC_RECOVERY_POLICY_VERSION,
            "enabled": True, "policy": orc._recovery_policy_descriptor(),
            "boundary_key": key, "attempts": 5 if exhausted else 1,
            "window_started_at": orc._timestamp_at(
                orc._clock_moment() - orc.dt.timedelta(hours=2)),
            "window_expires_at": orc._timestamp_at(
                orc._clock_moment() - orc.dt.timedelta(minutes=1)
                if state_name == "expired" else
                orc._clock_moment() + orc.dt.timedelta(hours=1)),
            "next_attempt_at": None, "last_failure_class": "transient",
            "last_failure_at": orc.now(), "exhausted": exhausted,
            "state": state_name}
        self.state["retry_ledger"] = {
            "version": orc.RETRY_LEDGER_VERSION,
            "boundaries": {key: {
                "version": orc.RETRY_LEDGER_VERSION,
                "attempts": [_transient(key, "a%d" % i)
                             for i in range(5 if exhausted else 1)],
                "exhausted": exhausted,
                "exhausted_reason": "retry_budget" if exhausted else None,
                "auto_redispatches": 1}}}
        self.state["automatic_recovery_by_boundary"] = {key: record}
        self.state["automatic_recovery"] = record
        orc.save(self.rundir, self.state)
        return key

    def _owner_record(self, pid, *, status="live"):
        identity = orc.process_identity(pid) or {}
        return {"version": orc.CONTINUATION_VERSION,
                "mode": "per_run_local_supervisor", "run_id": "test-run00",
                "pid": pid, "pid_start": identity.get("pid_start"),
                "boot_id": orc._boot_identity(), "status": status,
                "started_at": orc.now(), "heartbeat_at": orc.now(),
                "updated_at": orc.now()}

    def test_exhausted_owner_is_monitor_only_until_it_stops(self):
        for state_name, exhausted, reason in (
                ("exhausted", True, "retry_exhausted"),
                ("expired", False, "recovery_expired")):
            with self.subTest(state_name=state_name):
                self._exhausted_state(state_name=state_name,
                                      exhausted=exhausted)
                owner = subprocess.Popen(["sleep", "30"])
                try:
                    orc.atomic_json(
                        self.rundir / orc.CONTINUATION_OWNER_FILE,
                        self._owner_record(owner.pid))
                    before = orc.status_run("test-run00")
                    self.assertEqual(before["next_action"],
                                     "orchestrator_status")
                    self.assertFalse(before["final_allowed"])
                    self.assertEqual(before["decision"]["action"],
                                     "orchestrator_status")
                    self.assertEqual(before["decision"]["reason_code"], reason)
                    self.assertEqual(before["decision"]["class"],
                                     "recovery_finalizing")
                    self.assertNotIn(
                        "retry-boundary",
                        (before.get("pause_reason") or "").casefold())
                    waiting = orc.wait_run("test-run00", timeout_seconds=0.2)
                    self.assertEqual(waiting.get("next_action"),
                                     "orchestrator_status")
                    self.assertFalse(waiting.get("final_allowed"))
                finally:
                    owner.terminate()
                    owner.wait(timeout=5)
                after = orc.status_run("test-run00")
                self.assertEqual(after["next_action"], "none")
                self.assertTrue(after["final_allowed"])
                self.assertEqual(after["decision"]["action"], "none")
                self.assertEqual(after["decision"]["reason_code"], reason)
                self.assertEqual(after["decision"]["class"],
                                 "recovery_terminal")
                self.assertEqual(after["verification"],
                                 self.reload()["verification"])
                self.assertTrue(
                    str(after["decision"]["action"]).startswith("none"))

    def test_manual_exhausted_run_keeps_operator_gate(self):
        self._exhausted_state()
        self.state.pop("automatic_continuation", None)
        orc.save(self.rundir, self.state)
        status = orc.status_run("test-run00")
        self.assertTrue(str(status["next_action"]).startswith("operator:"))


if __name__ == "__main__":
    unittest.main()
