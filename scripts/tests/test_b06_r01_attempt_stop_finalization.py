"""B06-R01: matching-owner finalization and safe receipt retention.

The matching-owner path must pass the exact attempt to the receipt reader and
leave durable custody, including when a background finalizer runs. Receipt
reclamation must never infer obsolescence from age: a late publisher cannot
delete another live attempt's accepted stop.
"""
from __future__ import annotations

import json
import os
import time
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


class MatchingOwnerFinalizationTests(unittest.TestCase):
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

    def _receipt(self, attempt):
        path = orc._attempt_stop_path(self.rundir, attempt)
        return path, (json.loads(path.read_text(encoding="utf-8"))
                      if path.exists() else None)

    def test_matching_owner_interrupt_run_finalizes_after_the_run_lock(self):
        self._start_attempt("attempt-b")
        with patch.object(orc, "_state_containment_survivors",
                          return_value=[]), \
                patch.object(orc, "_terminate_state_identities",
                             return_value=[]):
            result = orc.interrupt_run(
                self.state["id"], "host cancelled the foreground call",
                expected_attempt="attempt-b")

        self.assertTrue(result["ok"], result)
        self.assertTrue(result["accepted"], result)
        self.assertIsNone(result.get("ignored"))
        self.assertTrue(result["termination"]["stopped"], result)
        self.assertEqual(result["status"], "paused")
        folder, state = orc.load(self.state["id"])
        self.assertEqual(state["status"], "paused")
        self.assertEqual(state["interruptions"][-1]["stopped"], True)
        self.assertEqual(
            state["interruptions"][-1]["reason"],
            "host cancelled the foreground call")
        path, receipt = self._receipt("attempt-b")
        self.assertFalse(path.exists())
        self.assertIsNone(receipt)
        self.assertEqual(orc.control(folder), "run")

    def test_background_finalizer_leaves_the_same_durable_outcome(self):
        self._start_attempt("attempt-b")
        with patch.object(orc, "_state_containment_survivors",
                          return_value=[]), \
                patch.object(orc, "_terminate_state_identities",
                             return_value=[]):
            orc._start_attempt_finalizer(
                self.state["id"], "attempt-b", "host connection closed")
            # Thread exit alone can hide a swallowed exception; observe the
            # durable interruption/custody outcome the finalizer produced.
            self.assertTrue(orc._join_attempt_finalizers(10))

        folder, state = orc.load(self.state["id"])
        self.assertEqual(state["status"], "paused")
        self.assertEqual(state["interruptions"][-1]["stopped"], True)
        self.assertEqual(
            state["interruptions"][-1]["reason"], "host connection closed")
        path, receipt = self._receipt("attempt-b")
        self.assertFalse(path.exists())
        self.assertIsNone(receipt)

    def test_late_publication_never_reclaims_a_live_attempts_aged_receipt(self):
        self._start_attempt("attempt-b")
        self.assertTrue(orc.publish_attempt_cancel(
            self.rundir, "attempt-b", "stop B")["accepted"])
        path_b, _ = self._receipt("attempt-b")
        # Even an ancient receipt is still B's accepted stop while B is live.
        aged = time.time() - (365 * 24 * 60 * 60)
        os.utime(path_b, (aged, aged))

        self.assertTrue(orc.publish_attempt_cancel(
            self.rundir, "attempt-a", "late A")["accepted"])

        self.assertTrue(path_b.exists())
        self.assertEqual(
            orc._run_cancel_action(self.rundir, "attempt-b"), "pause")
        path_a, _ = self._receipt("attempt-a")
        self.assertTrue(path_a.exists())
        # Only B's own cleanup clears B's receipt.
        self.assertTrue(orc.consume_attempt_control(self.rundir, "attempt-b"))
        self.assertFalse(path_b.exists())
        self.assertEqual(
            orc._run_cancel_action(self.rundir, "attempt-b"), "run")
        self.assertTrue(path_a.exists())

    def test_stale_owner_branch_is_unchanged(self):
        self._start_attempt("attempt-b")
        with patch.object(orc, "_terminate_state_identities") as terminate:
            result = orc.interrupt_run(
                self.state["id"], "late stop", expected_attempt="attempt-a")
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["ignored"], "attempt_not_owned")
        terminate.assert_not_called()
        self.assertFalse(
            orc._attempt_stop_path(self.rundir, "attempt-b").exists())

    def test_pending_custody_still_reports_stopped_false(self):
        self._start_attempt("attempt-b")
        with orc.exclusive(self.rundir):
            result = orc.interrupt_run(
                self.state["id"], "held lock stop",
                expected_attempt="attempt-b")
        self.assertTrue(result["accepted"], result)
        self.assertTrue(result["pending_finalize"], result)
        self.assertFalse(result["termination"]["stopped"])
        self.assertEqual(result["termination"]["method"],
                         "request_published")


if __name__ == "__main__":
    unittest.main()
