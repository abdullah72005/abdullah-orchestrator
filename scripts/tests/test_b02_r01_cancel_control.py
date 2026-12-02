"""B02-R01: MCP cancellation is attempt-bound and batch framing is honest.

A control record written for one admitted attempt must never be consumed by a
replacement attempt.  An explicit operator interrupt (no expected attempt)
remains run-wide.  Both advertised MCP revisions accept nonempty JSON-RPC
batches element-by-element; 2025-06-18 hosts keep the individual-message path.
"""
from __future__ import annotations

import io
import json
import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


def _responses(stream):
    return [json.loads(line) for line in
            stream.getvalue().decode("utf-8").splitlines() if line.strip()]


def _serve(payload):
    instream = io.BytesIO(payload.encode("utf-8"))
    outstream = io.BytesIO()
    orc.mcp_serve(instream, outstream)
    return _responses(outstream)


class AttemptBoundCancelControlTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp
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
        path = self.rundir / "control.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_replacement_attempt_never_consumes_the_old_cancellation(self):
        # Attempt A is admitted and observed by the first ownership check.  It
        # then ends and B starts before the control write.
        self._start_attempt("attempt-a")
        real_snapshot = orc.stage_snapshot
        checks = []

        def racing_snapshot(folder, state):
            result = real_snapshot(folder, state)
            checks.append(result.get("attempt_id"))
            if len(checks) == 1:
                self._start_attempt("attempt-b")
            return result

        with patch.object(orc, "stage_snapshot", side_effect=racing_snapshot), \
                patch.object(orc, "_terminate_state_identities") as terminate:
            result = orc.interrupt_run(
                self.state["id"], "host cancelled the foreground call",
                expected_attempt="attempt-a")

        self.assertFalse(result.get("ok"), result)
        self.assertEqual(result.get("ignored"), "attempt_not_owned")
        self.assertEqual(checks, ["attempt-a", "attempt-b"])
        # Nothing was written for A, so B is still runnable.
        self.assertEqual(orc.control(self.rundir), "run")
        self.assertFalse(orc._run_cancel_requested(self.rundir, "attempt-b"))
        terminate.assert_not_called()
        _, state = orc.load(self.state["id"])
        self.assertEqual(state["status"], "running")
        self.assertFalse(state.get("interruptions"))

    def test_emergency_stop_rechecks_under_the_run_lock(self):
        self._start_attempt("attempt-a")
        real_snapshot = orc.stage_snapshot
        checks = []

        def racing_snapshot(folder, state):
            result = real_snapshot(folder, state)
            checks.append(result.get("attempt_id"))
            if len(checks) == 1:
                self._start_attempt("attempt-b")
            return result

        with patch.object(orc, "stage_snapshot", side_effect=racing_snapshot), \
                patch.object(orc, "_terminate_state_identities") as terminate:
            orc._emergency_stop(self.state["id"], expected_attempt="attempt-a")

        self.assertEqual(checks, ["attempt-a", "attempt-b"])
        self.assertEqual(orc.control(self.rundir), "run")
        self.assertFalse(orc._run_cancel_requested(self.rundir, "attempt-b"))
        terminate.assert_not_called()

    def test_explicit_run_wide_interrupt_still_pauses_every_attempt(self):
        with patch.object(orc, "_state_containment_survivors", return_value=[]), \
                patch.object(orc, "_terminate_state_identities", return_value=[]):
            result = orc.interrupt_run(self.state["id"], "user pressed interrupt")

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "paused")
        record = self._control()
        self.assertEqual(record["action"], "pause")
        # The user-issued path is deliberately not attempt-bound.
        self.assertNotIn("attempt", record)
        self.assertTrue(orc._run_cancel_requested(self.rundir, "attempt-b"))
        self.assertTrue(orc._run_cancel_requested(self.rundir))

    def test_attempt_bound_record_is_consumed_only_by_its_owner(self):
        orc.atomic_json(self.rundir / "control.json",
                        {"action": "pause", "attempt": "attempt-a",
                         "interrupt": {"reason": "host cancelled", "at": orc.now()}})

        self.assertTrue(orc._run_cancel_requested(self.rundir, "attempt-a"))
        self.assertFalse(orc._run_cancel_requested(self.rundir, "attempt-b"))
        # No ambient stage attempt: a bound record is not run-wide.
        self.assertFalse(orc._run_cancel_requested(self.rundir))
        self.assertEqual(orc._run_cancel_action(self.rundir, "attempt-b"), "run")
        # An unmatched control is left untouched for its owner.
        self.assertEqual(self._control()["attempt"], "attempt-a")


class McpBatchFramingTests(unittest.TestCase):
    def test_batch_framing_under_every_advertised_revision(self):
        for revision in orc.MCP_SUPPORTED_PROTOCOLS:
            with self.subTest(revision=revision):
                initialize = {
                    "jsonrpc": "2.0", "id": 0, "method": "initialize",
                    "params": {"protocolVersion": revision}}
                batch = [
                    {"jsonrpc": "2.0", "id": 1, "method": "ping"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                    {"jsonrpc": "2.0",
                     "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 3, "method": "no/such"},
                ]
                payload = "\n".join((
                    json.dumps(initialize),
                    json.dumps(batch),
                    json.dumps({"jsonrpc": "2.0", "id": 4,
                                "method": "ping"}),
                )) + "\n"
                replies = _serve(payload)

                self.assertEqual(replies[0]["result"]["protocolVersion"],
                                 revision)
                framed = replies[1]
                self.assertIsInstance(framed, list)
                self.assertEqual([item.get("id") for item in framed], [1, 2, 3])
                self.assertEqual(framed[0]["result"], {})
                self.assertTrue(framed[1]["result"]["tools"])
                self.assertEqual(framed[2]["error"]["code"], -32601)
                # Individual-message behavior is unchanged for this revision.
                self.assertEqual(replies[2], {"jsonrpc": "2.0", "id": 4,
                                              "result": {}})

    def test_malformed_batch_elements_do_not_contaminate_valid_siblings(self):
        batch = [
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            "not-an-object",
            {"jsonrpc": "1.0", "id": 2, "method": "ping"},
            [],
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": []},
            {"jsonrpc": "2.0", "id": 6, "method": "ping"},
        ]
        replies = _serve(json.dumps(batch) + "\n")

        self.assertEqual(len(replies), 1)
        framed = replies[0]
        self.assertIsInstance(framed, list)
        self.assertEqual([item.get("id") for item in framed],
                         [1, None, 2, None, 5, 6])
        self.assertEqual(framed[0]["result"], {})
        self.assertEqual(framed[1]["error"]["code"], -32600)
        self.assertEqual(framed[2]["error"]["code"], -32600)
        self.assertEqual(framed[3]["error"]["code"], -32600)
        self.assertEqual(framed[4]["error"]["code"], -32602)
        self.assertEqual(framed[5]["result"], {})

    def test_empty_batch_is_invalid_and_all_notification_batch_is_silent(self):
        replies = _serve(json.dumps([]) + "\n")
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]["error"]["code"], -32600)

        payload = "\n".join((
            json.dumps([{"jsonrpc": "2.0",
                         "method": "notifications/initialized"}]),
            json.dumps({"jsonrpc": "2.0", "id": 8, "method": "ping"}),
        )) + "\n"
        replies = _serve(payload)
        self.assertEqual(replies, [{"jsonrpc": "2.0", "id": 8, "result": {}}])


if __name__ == "__main__":
    unittest.main()
