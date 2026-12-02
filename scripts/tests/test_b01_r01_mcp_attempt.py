"""B01-R01: MCP cancellation binds to the admitted attempt, not a caller id.

The stdio loop validates the JSON-RPC envelope before any dispatch and tracks a
server-assigned attempt that is registered only by stage admission. A cancelled
read-only/contending request must never interrupt another foreground run, and
EOF/cancellation during admission must clean up exactly the owned attempt.
"""
from __future__ import annotations

import io
import json
import queue
import threading
import time
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


class FeedStream:
    """Blocking line stream the test can feed while mcp_serve is running."""

    def __init__(self):
        self.queue = queue.Queue()
        self.reconfigured = []

    def send(self, message):
        self.queue.put(json.dumps(message, ensure_ascii=False) + "\n")

    def close(self):
        self.queue.put(None)

    def __iter__(self):
        return self

    def __next__(self):
        item = self.queue.get(timeout=5)
        if item is None:
            raise StopIteration
        return item

    def reconfigure(self, **kwargs):
        self.reconfigured.append(kwargs)


def responses(outstream):
    return [json.loads(line) for line in
            outstream.getvalue().decode("utf-8").splitlines() if line.strip()]


def wait_for(predicate, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class McpAttemptBindingTests(unittest.TestCase):
    def setUp(self):
        self.out = io.BytesIO()
        self.instream = FeedStream()

    def run_server(self):
        thread = threading.Thread(
            target=orc.mcp_serve, args=(self.instream, self.out), daemon=True)
        thread.start()
        return thread

    def test_cancelling_a_contender_never_interrupts_a_caller_run_id(self):
        started = threading.Event()
        release = threading.Event()
        interrupted = []

        def fake_call(name, arguments, on_admit=None):
            started.set()
            release.wait(3)
            return {"ok": True, "tool": name}

        def fake_interrupt(run_id, reason="", *, expected_attempt=None):
            interrupted.append((run_id, expected_attempt))
            return {"ok": True}

        server = self.run_server()
        with patch.object(orc, "_mcp_tool_call", side_effect=fake_call), \
                patch.object(orc, "interrupt_run", side_effect=fake_interrupt), \
                patch.object(orc, "status_run", return_value={"ok": True}), \
                patch.object(orc, "_emergency_stop"):
            self.instream.send({
                "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "orchestrator_status",
                           "arguments": {"run_id": "victim-run"}}})
            self.assertTrue(started.wait(3))
            self.instream.send({
                "jsonrpc": "2.0", "method": "notifications/cancelled",
                "params": {"requestId": 2}})
            time.sleep(0.15)
            # A read-only/contending request has no admitted attempt; a cancel
            # must not turn its caller-supplied run id into a target.
            self.assertEqual(interrupted, [])
            release.set()
            self.assertTrue(wait_for(
                lambda: any(item.get("id") == 2 for item in responses(self.out))))
            self.instream.close()
            server.join(timeout=3)
        self.assertEqual(interrupted, [])

    def test_cancel_and_eof_bind_only_to_the_admitted_attempt(self):
        stage_started = threading.Event()
        admit_gate = threading.Event()
        release = threading.Event()
        interrupted = []
        stopped = []

        def fake_call(name, arguments, on_admit=None):
            stage_started.set()
            release.wait(4)
            return {"ok": True, "tool": name}

        def fake_call_stage(name, arguments, on_admit=None):
            stage_started.set()
            admit_gate.wait(4)
            if on_admit is not None:
                on_admit({"attempt": "attempt-owned", "stage": "plan",
                          "role": "architect", "run_id": "owned-run"})
            release.wait(4)
            return {"ok": True, "tool": name}

        def fake_interrupt(run_id, reason="", *, expected_attempt=None):
            interrupted.append((run_id, expected_attempt))
            return {"ok": True}

        def fake_stop(run_id, expected_attempt=None):
            stopped.append((run_id, expected_attempt))

        server = self.run_server()
        with patch.object(orc, "_mcp_tool_call", side_effect=fake_call_stage), \
                patch.object(orc, "interrupt_run", side_effect=fake_interrupt), \
                patch.object(orc, "status_run", return_value={"ok": True}), \
                patch.object(orc, "_emergency_stop", side_effect=fake_stop):
            self.instream.send({
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": "orchestrator_stage",
                           "arguments": {"run_id": "owned-run"}}})
            self.assertTrue(stage_started.wait(3))
            # Cancel arrives before admission: it is remembered, never aimed at
            # the caller-supplied run id on its own.
            self.instream.send({
                "jsonrpc": "2.0", "method": "notifications/cancelled",
                "params": {"requestId": 1}})
            time.sleep(0.1)
            self.assertEqual(interrupted, [])
            admit_gate.set()
            self.assertTrue(wait_for(lambda: bool(interrupted)))
            self.assertEqual(interrupted, [("owned-run", "attempt-owned")])
            # EOF while the owned attempt is still live stops only that exact
            # admitted attempt.
            self.instream.close()
            server.join(timeout=4)
        self.assertEqual(stopped, [("owned-run", "attempt-owned")])

    def test_malformed_envelopes_never_reach_a_mutating_call(self):
        def forbidden(*_args, **_kwargs):
            raise AssertionError("malformed input reached _mcp_tool_call")

        server = self.run_server()
        with patch.object(orc, "_mcp_tool_call", side_effect=forbidden), \
                patch.object(orc, "interrupt_run") as interrupt:
            for message in (
                    {"jsonrpc": "1.0", "id": 1, "method": "tools/call",
                     "params": {"name": "orchestrator_stage",
                                "arguments": {"run_id": "owned-run"}}},
                    {"jsonrpc": "2.0", "id": True, "method": "tools/call",
                     "params": {"name": "orchestrator_stage",
                                "arguments": {"run_id": "owned-run"}}},
                    {"jsonrpc": "2.0", "method": "tools/call", "params": []},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                     "params": []},
                    {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                     "params": {"name": "orchestrator_stage",
                                "arguments": []}},
                    {"jsonrpc": "2.0", "method": "notifications/cancelled",
                     "params": {"requestId": True}},
                    {"jsonrpc": "2.0", "method": "notifications/cancelled",
                     "params": {"requestId": 99}}):
                self.instream.send(message)
            self.instream.close()
            server.join(timeout=3)
        interrupt.assert_not_called()
        codes = [item.get("error", {}).get("code") for item in responses(self.out)]
        self.assertGreaterEqual(codes.count(-32600), 2)
        self.assertGreaterEqual(codes.count(-32602), 2)
        # The notification-shaped malformed tools/call never received a reply.
        ids = [item.get("id") for item in responses(self.out)]
        self.assertEqual(len(ids), 4)
        self.assertEqual(sorted(value for value in ids if value is not None),
                         [1, 3, 4])

    def test_utf8_stdio_and_supported_revisions_are_explicit(self):
        self.assertEqual(orc.MCP_SUPPORTED_PROTOCOLS,
                         ("2025-06-18", "2025-03-26"))
        init = orc.mcp_handle({"jsonrpc": "2.0", "id": 1,
                               "method": "initialize",
                               "params": {"protocolVersion": "1999-01-01"}})
        self.assertEqual(init["result"]["protocolVersion"],
                         "2025-06-18")
        self.assertEqual(init["result"]["serverInfo"]["version"],
                         orc.SUPERVISOR_VERSION)
        self.assertIsNone(orc.mcp_handle(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}))

        class ByteHost:
            def __init__(self):
                self.buffer = io.BytesIO()

            def write(self, value):
                raise AssertionError("locale text layer must not be used")

        host = ByteHost()
        orc._mcp_send(host, {"jsonrpc": "2.0", "id": 1, "method": "méthod"},
                      threading.Lock())
        self.assertIn("méthod",
                      host.buffer.getvalue().decode("utf-8"))

        # Locale-independent input: raw UTF-8 bytes decode the same.
        instream = io.BytesIO(json.dumps({
            "jsonrpc": "2.0", "id": 7, "method": "méthod"},
            ensure_ascii=False).encode("utf-8") + b"\n")
        outstream = io.BytesIO()
        orc.mcp_serve(instream, outstream)
        parsed = responses(outstream)
        self.assertEqual(parsed[0]["error"]["code"], -32601)
        self.assertIn("méthod", parsed[0]["error"]["message"])


if __name__ == "__main__":
    unittest.main()
