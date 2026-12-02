"""B05-R01: an accepted attempt stop stays bound to its own attempt.

Attempt receipts are attempt-keyed. A delayed ownership window, publisher,
finalizer or cleanup for attempt A must never replace, consume or hide an
accepted stop for attempt B. The operator/run-wide ``control.json`` remains
independent and authoritative for every attempt.
"""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


class AttemptStopCustodyTests(unittest.TestCase):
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

    def _receipt(self, attempt):
        path = orc._attempt_stop_path(self.rundir, attempt)
        return path, (json.loads(path.read_text(encoding="utf-8"))
                      if path and path.exists() else None)

    def test_late_a_publish_and_cleanup_leave_b_accepted_stop_intact(self):
        """Pause A after its ownership check, admit B, then resume A."""
        self._start_attempt("attempt-a")
        real_publish = orc.publish_attempt_cancel
        entered = threading.Event()
        release = threading.Event()
        gate = {"armed": True}

        def gated_publish(folder, attempt, reason, source="mcp_cancel"):
            if attempt == "attempt-a" and gate["armed"]:
                gate["armed"] = False
                entered.set()
                if not release.wait(10):
                    raise TimeoutError("test gate was never released")
            return real_publish(folder, attempt, reason, source)

        with patch.object(orc, "publish_attempt_cancel",
                          side_effect=gated_publish):
            worker = threading.Thread(
                target=orc.interrupt_run,
                args=(self.state["id"],
                      "host cancelled the foreground call"),
                kwargs={"expected_attempt": "attempt-a"}, daemon=True)
            worker.start()
            self.assertTrue(entered.wait(5),
                            "attempt A never reached its publish boundary")

            # A is now delayed after its ownership check. B is admitted and
            # accepts its own stop while A's publisher is still suspended.
            self._start_attempt("attempt-b")
            self.assertEqual(
                orc._run_cancel_action(self.rundir, "attempt-b"), "run")
            accepted_b = real_publish(self.rundir, "attempt-b", "stop B")
            self.assertTrue(accepted_b.get("accepted"), accepted_b)
            self.assertEqual(
                orc._run_cancel_action(self.rundir, "attempt-b"), "pause")

            release.set()
            worker.join(10)
            self.assertFalse(worker.is_alive())

        # A's late publish wrote only A's receipt, and its stale-ownership
        # cleanup removed only that receipt. B's accepted stop survives.
        path_a, receipt_a = self._receipt("attempt-a")
        path_b, receipt_b = self._receipt("attempt-b")
        self.assertFalse(path_a.exists())
        self.assertIsNone(receipt_a)
        self.assertEqual(receipt_b["attempt"], "attempt-b")
        self.assertEqual(
            orc._run_cancel_action(self.rundir, "attempt-b"), "pause")
        self.assertEqual(self._control(), {"action": "run"})

        # B consumes only its own receipt.
        self.assertTrue(orc.consume_attempt_control(self.rundir, "attempt-b"))
        self.assertEqual(
            orc._run_cancel_action(self.rundir, "attempt-b"), "run")
        self.assertFalse(path_b.exists())

    def test_b_without_a_stop_never_inherits_a_retained_receipt(self):
        self._start_attempt("attempt-a")
        self.assertTrue(orc.publish_attempt_cancel(
            self.rundir, "attempt-a", "stop A")["accepted"])
        self._start_attempt("attempt-b")

        self.assertEqual(orc._run_cancel_action(self.rundir, "attempt-a"),
                         "pause")
        self.assertEqual(orc._run_cancel_action(self.rundir, "attempt-b"),
                         "run")
        self.assertFalse(orc._run_cancel_requested(self.rundir, "attempt-b"))

    def test_late_a_publish_after_cleanup_does_not_replace_b(self):
        self._start_attempt("attempt-b")
        self.assertTrue(orc.publish_attempt_cancel(
            self.rundir, "attempt-b", "stop B")["accepted"])

        # A delayed finalizer for an already-cleaned attempt republishes.
        self.assertTrue(orc.publish_attempt_cancel(
            self.rundir, "attempt-a", "late A")["accepted"])
        self.assertTrue(orc.consume_attempt_control(self.rundir, "attempt-a"))

        path_a, _ = self._receipt("attempt-a")
        path_b, receipt_b = self._receipt("attempt-b")
        self.assertFalse(path_a.exists())
        self.assertEqual(receipt_b["attempt"], "attempt-b")
        self.assertEqual(
            orc._run_cancel_action(self.rundir, "attempt-b"), "pause")

    def test_late_a_finalizer_does_not_consume_b(self):
        self._start_attempt("attempt-b")
        self.assertTrue(orc.publish_attempt_cancel(
            self.rundir, "attempt-b", "stop B")["accepted"])

        with patch.object(orc, "_state_containment_survivors",
                          return_value=[]), \
                patch.object(orc, "_terminate_state_identities",
                             return_value=[]):
            orc._finalize_stopped_attempt(
                self.state["id"], "attempt-a", "late A finalize")

        path_b, receipt_b = self._receipt("attempt-b")
        self.assertEqual(receipt_b["attempt"], "attempt-b")
        self.assertEqual(
            orc._run_cancel_action(self.rundir, "attempt-b"), "pause")

    def test_legacy_cleanup_cannot_remove_a_concurrent_run_wide_write(self):
        orc.atomic_json(self.rundir / "control.json", {
            "action": "pause", "attempt": "attempt-a",
            "interrupt": {"reason": "legacy cancel", "at": orc.now()}})

        # Every run-wide write takes the documented timeout-bypass path. The
        # legacy acknowledgement must not unlink the shared file.
        with patch.object(orc, "_control_write_lock",
                          side_effect=TimeoutError("simulated contention")):
            self.assertTrue(
                orc.consume_attempt_control(self.rundir, "attempt-a"))
            orc._atomic_control_json(self.rundir, {
                "action": "cancel",
                "interrupt": {"reason": "operator", "at": orc.now()}})

        control = self._control()
        self.assertEqual(control["action"], "cancel")
        self.assertNotIn("attempt", control)
        self.assertEqual(orc._run_cancel_action(self.rundir, "attempt-a"),
                         "cancel")
        self.assertEqual(orc._run_cancel_action(self.rundir, "attempt-b"),
                         "cancel")

    def test_reclaim_removes_only_aged_other_receipts(self):
        self.assertTrue(orc.publish_attempt_cancel(
            self.rundir, "attempt-old", "old")["accepted"])
        old_path, _ = self._receipt("attempt-old")
        aged = time.time() - orc.ATTEMPT_STOP_RETENTION_SECONDS - 60
        os.utime(old_path, (aged, aged))
        self.assertTrue(orc.publish_attempt_cancel(
            self.rundir, "attempt-current", "current")["accepted"])

        orc._reclaim_attempt_stops(self.rundir, keep="attempt-current")

        self.assertFalse(old_path.exists())
        current_path, receipt = self._receipt("attempt-current")
        self.assertEqual(receipt["attempt"], "attempt-current")
        self.assertTrue(current_path.exists())

    def test_unsafe_attempt_id_is_refused_without_escaping_the_run(self):
        result = orc.publish_attempt_cancel(
            self.rundir, "../escape", "invalid")
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["ignored"], "invalid_attempt")
        self.assertFalse((self.rundir.parent / "escape.json").exists())
        self.assertEqual(orc._run_cancel_action(self.rundir, "../escape"),
                         "run")


if __name__ == "__main__":
    unittest.main()
