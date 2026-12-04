"""v1.3.2 correction 08: receipt-derived binding and one owner observation."""
from __future__ import annotations

import copy
import inspect
import subprocess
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


def _transient(key, attempt_id="a1"):
    finished = orc.now()
    return {"attempt_id": attempt_id, "boundary_key": key, "at": finished,
            "finished_at": finished, "job_id": "job-" + attempt_id,
            "reason_code": "transient_error", "attempt_state": "incomplete",
            "dispatched": True, "outcome": "failed", "budgeted": True,
            "failure_class": "transient", "stopped": True,
            "source_intact": True}


class Correction08Tests(unittest.TestCase):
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

    def resume(self, preflight=None):
        with patch.object(orc, "_ensure_continuation_owner"):
            if preflight is None:
                with patch.object(orc, "permission_preflight",
                                  return_value={"ok": True, "missing": []}):
                    return orc.resume_run("test-run00")
            with patch.object(orc, "permission_preflight",
                              side_effect=preflight):
                return orc.resume_run("test-run00")

    def start_delayed_publisher(self, reason):
        receipt = threading.Event()
        release = threading.Event()
        real_atomic = orc.atomic_json
        seen = {"blocked": False}

        def hook(path, value):
            path = Path(path)
            result = real_atomic(path, value)
            if (not seen["blocked"]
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
        self.assertTrue(receipt.wait(5), "durable receipt was not written")
        return thread, release, context

    def publish(self, reason):
        orc._atomic_control_json(self.rundir, {
            "action": "pause",
            "interrupt": {"reason": reason,
                          "at": "2026-01-01T00:00:00+00:00"}})

    # -- 1. admission binding from the authoritative receipt -------------
    def test_delayed_a_raw_during_b_preflight_does_not_refuse_b(self):
        self.paused_automatic()
        thread_a, release_a, context = self.start_delayed_publisher("A")
        try:
            self.assertTrue(self.resume()["ok"])
            self.publish("B")
            self.assertEqual(orc._run_cancel_action(self.rundir), "pause")

            def release_delayed_a(*_args, **_kwargs):
                release_a.set()
                thread_a.join(timeout=10)
                return {"ok": True, "missing": []}

            resumed = self.resume(preflight=release_delayed_a)
        finally:
            release_a.set()
            context.stop()
        self.assertFalse(thread_a.is_alive())
        self.assertTrue(resumed["ok"], resumed)
        self.assertEqual(orc._run_cancel_action(self.rundir), "run")

    def test_new_receipt_during_b_preflight_stays_authoritative(self):
        self.paused_automatic()
        thread_a, release_a, context = self.start_delayed_publisher("A")
        try:
            self.assertTrue(self.resume()["ok"])
            self.publish("B")

            def publish_c(*_args, **_kwargs):
                self.publish("C")
                return {"ok": True, "missing": []}

            refused = self.resume(preflight=publish_c)
        finally:
            release_a.set()
            context.stop()
        thread_a.join(timeout=10)
        self.assertFalse(refused["ok"], refused)
        self.assertEqual(refused["reason_code"], "newer_stop")
        effective = orc._effective_control(self.rundir)
        self.assertEqual(effective.get("action"), "pause")
        self.assertEqual((effective.get("interrupt") or {}).get("reason"), "C")
        with patch.object(orc, "advance") as advance:
            blocked = orc.stage_run("test-run00", _owner=True)
        advance.assert_not_called()
        self.assertTrue(blocked.get("error"), blocked)

    # -- 2. one owner observation per response --------------------------
    def _exhausted_state(self):
        self.paused_automatic()
        self.state["status"] = "blocked"
        self.state["pause_reason"] = "Automatic recovery is unavailable"
        self.state["verification"] = {"path": str(self.rundir / "verify.json"),
                                      "digest": "v" * 64,
                                      "candidate_hash": "c" * 64}
        key = orc.retry_boundary_key(self.state)
        record = {
            "version": orc.AUTOMATIC_RECOVERY_POLICY_VERSION,
            "enabled": True, "policy": orc._recovery_policy_descriptor(),
            "boundary_key": key, "attempts": 5,
            "window_started_at": orc._timestamp_at(
                orc._clock_moment() - orc.dt.timedelta(hours=2)),
            "window_expires_at": orc._timestamp_at(
                orc._clock_moment() + orc.dt.timedelta(hours=1)),
            "next_attempt_at": None, "last_failure_class": "transient",
            "last_failure_at": orc.now(), "exhausted": True,
            "state": "exhausted"}
        self.state["retry_ledger"] = {
            "version": orc.RETRY_LEDGER_VERSION,
            "boundaries": {key: {
                "version": orc.RETRY_LEDGER_VERSION,
                "attempts": [_transient(key, "a%d" % i) for i in range(5)],
                "exhausted": True, "exhausted_reason": "retry_budget",
                "auto_redispatches": 1}}}
        self.state["automatic_recovery_by_boundary"] = {key: record}
        self.state["automatic_recovery"] = record
        orc.save(self.rundir, self.state)

    def _write_owner(self, pid, *, status="live"):
        identity = orc.process_identity(pid) or {}
        orc.atomic_json(self.rundir / orc.CONTINUATION_OWNER_FILE, {
            "version": orc.CONTINUATION_VERSION,
            "mode": "per_run_local_supervisor", "run_id": "test-run00",
            "pid": pid, "pid_start": identity.get("pid_start"),
            "boot_id": orc._boot_identity(), "status": status,
            "started_at": orc.now(), "heartbeat_at": orc.now(),
            "updated_at": orc.now()})

    def test_owner_write_during_status_construction_keeps_one_observation(self):
        self._exhausted_state()
        owner = subprocess.Popen(["sleep", "30"])
        self._write_owner(owner.pid)
        real_snapshot = orc.stage_snapshot
        stopped = {"done": False}

        def snapshot_then_stop(folder, state, *, owner_view=None):
            if "owner_view" in inspect.signature(real_snapshot).parameters:
                result = real_snapshot(folder, state, owner_view=owner_view)
            else:
                result = real_snapshot(folder, state)
            if not stopped["done"]:
                stopped["done"] = True
                self._write_owner(owner.pid, status="stopped")
            return result

        try:
            with patch.object(orc, "stage_snapshot",
                              side_effect=snapshot_then_stop):
                first = orc.status_run("test-run00")
            self.assertTrue(stopped["done"])
            self.assertEqual(first["next_action"], "orchestrator_status")
            self.assertFalse(first["final_allowed"])
            self.assertEqual(first["decision"]["action"],
                             "orchestrator_status")
            self.assertEqual(first["decision"]["class"],
                             "recovery_finalizing")
            self.assertEqual(first["next"]["decision"]["action"],
                             "orchestrator_status")
            self.assertTrue(first["continuation"]["live"])
            second = orc.status_run("test-run00")
            self.assertEqual(second["next_action"], "none")
            self.assertTrue(second["final_allowed"])
            self.assertEqual(second["decision"]["action"], "none")
            self.assertEqual(second["decision"]["class"],
                             "recovery_terminal")
            self.assertEqual(second["verification"],
                             self.reload()["verification"])
        finally:
            owner.terminate()
            owner.wait(timeout=5)

    def test_owner_write_during_wait_construction_keeps_one_observation(self):
        self._exhausted_state()
        owner = subprocess.Popen(["sleep", "30"])
        self._write_owner(owner.pid)
        real_snapshot = orc.stage_snapshot
        stopped = {"done": False}

        def snapshot_then_stop(folder, state, *, owner_view=None):
            if "owner_view" in inspect.signature(real_snapshot).parameters:
                result = real_snapshot(folder, state, owner_view=owner_view)
            else:
                result = real_snapshot(folder, state)
            if not stopped["done"]:
                stopped["done"] = True
                self._write_owner(owner.pid, status="stopped")
            return result

        try:
            with patch.object(orc, "stage_snapshot",
                              side_effect=snapshot_then_stop):
                first = orc.wait_run("test-run00", timeout_seconds=0.2)
            self.assertTrue(stopped["done"])
            self.assertEqual(first.get("next_action"),
                             "orchestrator_status")
            self.assertFalse(first.get("final_allowed"))
            self.assertTrue(first.get("continuation", {}).get("live"))
            second = orc.wait_run("test-run00", timeout_seconds=0.2)
            self.assertEqual(second.get("next_action"), "none")
            self.assertTrue(second.get("final_allowed"))
        finally:
            owner.terminate()
            owner.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
