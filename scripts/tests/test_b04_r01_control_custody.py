"""B04-R01: run-wide and attempt stops keep independent custody.

The operator/run-wide stop stays in ``control.json``; attempt stops live in
an attempt-keyed directory behind their own short lock.  An attempt publish or
cleanup must never create, overwrite or delete the run-wide record, and a
published attempt request never proves that a process stopped.
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


class ControlCustodyTests(unittest.TestCase):
    def setUp(self):
        baseline.ControlTests.setUp(self)
        self.addCleanup(orc._join_attempt_finalizers, 10)

    tearDown = baseline.ControlTests.tearDown

    def _start_attempt(self, attempt):
        identity = orc.process_identity(os.getpid()) or {}
        orc.journal_event(
            self.rundir, self.state, "stage_start", stage="plan",
            role="architect", attempt=attempt,
            boot_id=orc._boot_identity(), owner_pid=os.getpid(),
            owner_pid_start=identity.get("pid_start"),
            monotonic_started=time.monotonic())

    def _control(self):
        return json.loads(
            (self.rundir / "control.json").read_text(encoding="utf-8"))

    def _attempt_stop(self, attempt):
        path = orc._attempt_stop_path(self.rundir, attempt)
        return json.loads(path.read_text(encoding="utf-8"))

    def _attempt_stop_exists(self, attempt):
        path = orc._attempt_stop_path(self.rundir, attempt)
        return bool(path and path.exists())

    def _hold_run_lock(self, ready, release):
        def hold():
            with orc.exclusive(self.rundir):
                ready.set()
                release.wait(10)
        thread = threading.Thread(target=hold, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        return thread

    def test_attempt_publish_confines_itself_to_the_attempt_store(self):
        self._start_attempt("attempt-a")

        result = orc.publish_attempt_cancel(self.rundir, "attempt-a", "cancel")
        self.assertTrue(result["accepted"], result)
        self.assertIsNone(result.get("ignored"))
        self.assertEqual(result["control"],
                         str(orc._attempt_stop_path(self.rundir, "attempt-a")))
        self.assertEqual(self._control(), {"action": "run"})
        self.assertEqual(self._attempt_stop("attempt-a")["attempt"], "attempt-a")
        self.assertEqual(orc._run_cancel_action(self.rundir, "attempt-a"),
                         "pause")
        self.assertEqual(orc._run_cancel_action(self.rundir, "attempt-b"),
                         "run")

        self.assertTrue(orc.consume_attempt_control(self.rundir, "attempt-a"))
        self.assertFalse(
            self._attempt_stop_exists("attempt-a"))
        self.assertEqual(self._control(), {"action": "run"})
        self.assertFalse(orc._run_cancel_requested(self.rundir, "attempt-a"))

    def test_run_wide_stop_precedes_and_is_never_deleted_by_attempt_custody(self):
        self._start_attempt("attempt-a")
        self.assertTrue(orc.publish_attempt_cancel(
            self.rundir, "attempt-a", "attempt cancel")["accepted"])
        # An operator writes the run-wide stop afterwards; it must win even
        # while the attempt-scoped record still exists.
        orc.atomic_json(self.rundir / "control.json", {
            "action": "cancel",
            "interrupt": {"reason": "user pressed interrupt",
                          "at": orc.now()}})

        self.assertEqual(orc._run_cancel_action(self.rundir, "attempt-a"),
                         "cancel")
        self.assertEqual(orc._run_cancel_action(self.rundir, "attempt-b"),
                         "cancel")
        self.assertTrue(orc._run_cancel_requested(self.rundir))
        # Attempt cleanup must not remove the operator's run-wide stop.
        self.assertTrue(orc.consume_attempt_control(self.rundir, "attempt-a"))
        record = self._control()
        self.assertEqual(record["action"], "cancel")
        self.assertNotIn("attempt", record)

    def test_publish_reports_run_wide_control_without_writing(self):
        orc.atomic_json(self.rundir / "control.json", {
            "action": "pause",
            "interrupt": {"reason": "operator", "at": orc.now()}})

        result = orc.publish_attempt_cancel(self.rundir, "attempt-a", "eof")
        self.assertTrue(result["accepted"], result)
        self.assertEqual(result["ignored"], "run_wide_control")
        self.assertFalse(self._attempt_stop_exists("attempt-a"))
        record = self._control()
        self.assertEqual(record["action"], "pause")
        self.assertNotIn("attempt", record)

    def test_timeout_bypass_run_wide_write_survives_concurrent_attempt_custody(self):
        self._start_attempt("attempt-race")
        stop = threading.Event()

        def write_run_wide():
            while not stop.is_set():
                orc._atomic_control_json(self.rundir, {
                    "action": "pause",
                    "interrupt": {"reason": "operator", "at": orc.now()}})

        # Simulate a contended short control lock so every run-wide write takes
        # the documented bare-atomic timeout-bypass path.
        with patch.object(orc, "_control_write_lock",
                          side_effect=TimeoutError("simulated contention")):
            writer = threading.Thread(target=write_run_wide, daemon=True)
            writer.start()
            try:
                for _ in range(40):
                    self.assertTrue(orc.publish_attempt_cancel(
                        self.rundir, "attempt-race", "race")["accepted"])
                    orc.consume_attempt_control(self.rundir, "attempt-race")
            finally:
                stop.set()
                writer.join(5)
                orc._atomic_control_json(self.rundir, {
                    "action": "pause",
                    "interrupt": {"reason": "operator", "at": orc.now()}})

        record = self._control()
        self.assertEqual(record["action"], "pause")
        self.assertNotIn("attempt", record)
        self.assertEqual(record["interrupt"]["reason"], "operator")
        self.assertFalse(self._attempt_stop_exists("attempt-race"))

    def test_run_wide_write_during_attempt_publish_keeps_both_custodies(self):
        real_atomic = orc.atomic_json
        injected = {"done": False}

        def racing_atomic(path, value):
            if (Path(path).parent.name == orc.ATTEMPT_STOP_DIR
                    and not injected["done"]):
                injected["done"] = True
                # The operator's run-wide write reaches disk mid-publish via
                # the timeout-bypass path.
                orc._atomic_control_json(self.rundir, {
                    "action": "pause",
                    "interrupt": {"reason": "operator", "at": orc.now()}})
            return real_atomic(path, value)

        with patch.object(orc, "_control_write_lock",
                          side_effect=TimeoutError("simulated contention")), \
                patch.object(orc, "atomic_json", side_effect=racing_atomic):
            result = orc.publish_attempt_cancel(
                self.rundir, "attempt-x", "attempt cancel")
        self.assertTrue(result["accepted"], result)
        self.assertTrue(injected["done"])

        control = self._control()
        self.assertEqual(control["action"], "pause")
        self.assertEqual(control["interrupt"]["reason"], "operator")
        self.assertNotIn("attempt", control)
        stop = self._attempt_stop("attempt-x")
        self.assertEqual(stop["attempt"], "attempt-x")
        self.assertEqual(stop["source"], "mcp_cancel")

        # Cleanup of the attempt record still leaves the run-wide record.
        self.assertTrue(orc.consume_attempt_control(self.rundir, "attempt-x"))
        self.assertEqual(self._control(), control)
        self.assertFalse(self._attempt_stop_exists("attempt-x"))

    def test_run_wide_write_during_attempt_cleanup_keeps_the_operator_stop(self):
        self.assertTrue(orc.publish_attempt_cancel(
            self.rundir, "attempt-y", "host closed")["accepted"])
        real_attempt_lock = orc._attempt_stop_write_lock
        injected = {"done": False}

        @contextlib.contextmanager
        def racing_lock(folder, timeout=None):
            if not injected["done"]:
                injected["done"] = True
                orc._atomic_control_json(self.rundir, {
                    "action": "cancel",
                    "interrupt": {"reason": "operator", "at": orc.now()}})
            with real_attempt_lock(folder):
                yield

        with patch.object(orc, "_control_write_lock",
                          side_effect=TimeoutError("simulated contention")), \
                patch.object(orc, "_attempt_stop_write_lock",
                             side_effect=racing_lock):
            self.assertTrue(
                orc.consume_attempt_control(self.rundir, "attempt-y"))
        self.assertTrue(injected["done"])

        control = self._control()
        self.assertEqual(control["action"], "cancel")
        self.assertEqual(control["interrupt"]["reason"], "operator")
        self.assertNotIn("attempt", control)
        self.assertFalse(self._attempt_stop_exists("attempt-y"))

    def test_attempt_finalizer_never_deletes_a_run_wide_stop(self):
        self._start_attempt("attempt-a")
        orc.atomic_json(self.rundir / "control.json", {
            "action": "pause",
            "interrupt": {"reason": "operator", "at": orc.now()}})

        with patch.object(orc, "_state_containment_survivors",
                          return_value=[]), \
                patch.object(orc, "_terminate_state_identities",
                             return_value=[]):
            # This is the exact background finalizer an attempt publish spawns.
            orc._finalize_stopped_attempt(
                self.state["id"], "attempt-a", "host closed")

        record = self._control()
        self.assertEqual(record["action"], "pause")
        self.assertEqual(record["interrupt"]["reason"], "operator")
        self.assertNotIn("attempt", record)
        self.assertFalse(self._attempt_stop_exists("attempt-a"))

    def test_duplicate_cancel_with_a_live_owner_never_claims_a_verified_stop(self):
        ready = threading.Event()
        release = threading.Event()
        self._hold_run_lock(ready, release)
        self.assertTrue(ready.wait(3))
        self._start_attempt("attempt-live")

        first = orc.interrupt_run(
            self.state["id"], "host cancelled the foreground call",
            expected_attempt="attempt-live")
        second = orc.interrupt_run(
            self.state["id"], "host cancelled the foreground call again",
            expected_attempt="attempt-live")

        for result in (first, second):
            self.assertTrue(result["ok"], result)
            self.assertTrue(result["accepted"], result)
            self.assertTrue(result["pending_finalize"], result)
            self.assertEqual(
                result["termination"],
                {"stopped": False, "details": [], "method": "request_published"})
            self.assertEqual(result["next_action"], "orchestrator_status")
            self.assertIn("verify", result["message"])
        # A pending request is durable and bound to the exact attempt, but it
        # is never mistaken for a run-wide control.
        self.assertEqual(self._attempt_stop("attempt-live")["attempt"], "attempt-live")
        self.assertEqual(self._control(), {"action": "run"})
        release.set()

    def test_legacy_attempt_bound_control_record_stays_owner_scoped(self):
        orc.atomic_json(self.rundir / "control.json", {
            "action": "pause", "attempt": "attempt-a",
            "interrupt": {"reason": "legacy mcp cancel", "at": orc.now()}})

        self.assertEqual(orc._run_cancel_action(self.rundir, "attempt-a"),
                         "pause")
        self.assertEqual(orc._run_cancel_action(self.rundir, "attempt-b"),
                         "run")
        self.assertFalse(orc._run_cancel_requested(self.rundir, "attempt-b"))
        # A non-owner cleanup leaves the legacy record for its owner.
        self.assertFalse(orc.consume_attempt_control(self.rundir, "attempt-b"))
        self.assertEqual(self._control()["attempt"], "attempt-a")
        # The owner's acknowledgement never mutates the shared file: unlinking
        # it could race with the operator's timeout-bypass write. The receipt
        # stays owner-scoped and cannot affect attempt-b.
        self.assertTrue(orc.consume_attempt_control(self.rundir, "attempt-a"))
        self.assertEqual(self._control()["attempt"], "attempt-a")
        self.assertEqual(orc._run_cancel_action(self.rundir, "attempt-b"),
                         "run")


if __name__ == "__main__":
    unittest.main()
