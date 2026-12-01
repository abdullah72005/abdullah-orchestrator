"""v1.3 workstream 5: MCP framing, installer verification and release identity."""
from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc
SRC = baseline.SRC
sys.path.insert(0, str(SRC.parent))
import install_wsl as installer  # noqa: E402


def _serve(payload, timeout=3.0):
    instream = io.BytesIO(payload.encode("utf-8") if isinstance(payload, str) else payload)
    outstream = io.BytesIO()
    orc.mcp_serve(instream, outstream)
    end = time.monotonic() + timeout
    while time.monotonic() < end and not outstream.getvalue():
        time.sleep(0.01)
    time.sleep(0.05)
    lines = outstream.getvalue().decode("utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


class McpHandshakeTests(unittest.TestCase):
    def test_initialize_negotiates_only_supported_revisions(self):
        for requested in ("2025-06-18", "2025-03-26"):
            result = orc.mcp_handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                     "params": {"protocolVersion": requested}})
            self.assertEqual(result["result"]["protocolVersion"], requested)
        unknown = orc.mcp_handle({"jsonrpc": "2.0", "id": 2, "method": "initialize",
                                  "params": {"protocolVersion": "1999-01-01"}})
        self.assertEqual(unknown["result"]["protocolVersion"],
                         orc.MCP_SUPPORTED_PROTOCOLS[0])
        self.assertNotIn("elicitation", unknown["result"]["capabilities"])
        info = unknown["result"]["serverInfo"]
        self.assertEqual(info["version"], orc.SUPERVISOR_VERSION)
        self.assertEqual(info["productVersion"], orc.PRODUCT_VERSION)

    def test_notifications_never_receive_a_reply(self):
        self.assertIsNone(orc.mcp_handle(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertIsNone(orc.mcp_handle(
            {"jsonrpc": "2.0", "method": "notifications/cancelled",
             "params": {"requestId": 9}}))
        self.assertIsNone(orc.mcp_handle(
            {"jsonrpc": "2.0", "method": "unknown/notification"}))

    def test_invalid_envelopes_and_methods_have_jsonrpc_errors(self):
        self.assertEqual(orc.mcp_handle([])["error"]["code"], -32600)
        self.assertEqual(orc.mcp_handle({"jsonrpc": "1.0", "id": 1,
                                         "method": "ping"})["error"]["code"], -32600)
        self.assertEqual(orc.mcp_handle({"jsonrpc": "2.0", "id": True,
                                         "method": "ping"})["error"]["code"], -32600)
        self.assertEqual(orc.mcp_handle({"jsonrpc": "2.0", "id": 3,
                                         "method": "no/such"})["error"]["code"], -32601)
        self.assertEqual(orc.mcp_handle({"jsonrpc": "2.0", "id": 4,
                                         "method": "tools/call",
                                         "params": []})["error"]["code"], -32602)

    def test_parse_error_batch_and_utf8_are_framed_on_a_byte_stream(self):
        payload = (
            "not json\n"
            + json.dumps([]) + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "méthod"}) + "\n"
        )
        responses = _serve(payload)
        self.assertTrue(any(item.get("error", {}).get("code") == -32700
                            for item in responses))
        self.assertTrue(any(item.get("error", {}).get("code") == -32600
                            for item in responses))
        self.assertTrue(any("méthod" in item.get("error", {}).get("message", "")
                            for item in responses))

    def test_duplicate_request_id_does_not_overwrite_the_first_attempt(self):
        release = time.monotonic() + 0.4

        def slow_call(name, arguments, on_admit=None):
            while time.monotonic() < release:
                time.sleep(0.005)
            return {"ok": True}

        line = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                           "params": {"name": "orchestrator_runs",
                                      "arguments": {}}})
        outstream = io.BytesIO()
        with patch.object(orc, "_mcp_tool_call", side_effect=slow_call):
            orc.mcp_serve(io.BytesIO((line + "\n" + line + "\n").encode()),
                          outstream)
        end = time.monotonic() + 3.0
        while time.monotonic() < end:
            if len(outstream.getvalue().decode("utf-8").splitlines()) >= 2:
                break
            time.sleep(0.01)
        responses = [json.loads(row) for row in
                     outstream.getvalue().decode("utf-8").splitlines() if row.strip()]
        codes = [item.get("error", {}).get("code") for item in responses]
        self.assertIn(-32600, codes)
        self.assertTrue(any(item.get("result", {}).get("content")
                            for item in responses))


class ReleaseIdentityTests(unittest.TestCase):
    def test_product_version_and_provenance_are_versioned(self):
        self.assertEqual(orc.PRODUCT_VERSION, "1.3.0")
        self.assertEqual(orc.SUPERVISOR_VERSION, "3.1.0")
        self.assertEqual(orc.SOURCE_PROVENANCE_VERSION, 4)
        self.assertEqual(orc.VERIFICATION_EVIDENCE_VERSION, 2)
        changelog = (SRC.parent.parent / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## [1.3.0]", changelog)
        self.assertIn("Public product version **1.3.0**",
                      (SRC.parent.parent / "SKILL.md").read_text(encoding="utf-8"))
        self.assertTrue((SRC.parent.parent / "docs/controlling-chat.md").is_file())


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def _fake_codex(self, existing=None):
        script = self.root / "codex"
        state = self.root / "codex-state.txt"
        log = self.root / "codex-log.txt"
        if existing is not None:
            state.write_text(existing)
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            "from pathlib import Path\n"
            "state = Path(os.environ['FAKE_CODEX_STATE'])\n"
            "log = Path(os.environ['FAKE_CODEX_LOG'])\n"
            "previous = log.read_text() if log.exists() else ''\n"
            "log.write_text(previous + ' '.join(sys.argv[1:]) + '\\n')\n"
            "args = sys.argv[1:]\n"
            "if args[:2] == ['mcp', 'get']:\n"
            "    if state.exists():\n"
            "        print(state.read_text()); raise SystemExit(0)\n"
            "    raise SystemExit(1)\n"
            "if args[:2] == ['mcp', 'add']:\n"
            "    state.write_text('command: ' + ' '.join(args[3:]))\n"
            "    raise SystemExit(0)\n"
            "raise SystemExit(2)\n")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        return script, state, log

    def test_register_verifies_the_final_record_twice(self):
        script, state, log = self._fake_codex()
        env = {**os.environ, "FAKE_CODEX_STATE": str(state),
               "FAKE_CODEX_LOG": str(log)}
        result = installer.register_codex(cli=str(script), python=sys.executable,
                                          skill=SRC.parent.parent, env=env)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])
        self.assertEqual(result["state"], "registered")
        self.assertIn("ABDULLAH_CONFIG", result["required_env"])
        calls = log.read_text().splitlines()
        self.assertGreaterEqual(sum(1 for item in calls if item.startswith("mcp get")), 3)

    def test_conflicting_codex_entry_is_not_overwritten(self):
        script, state, log = self._fake_codex(existing="command: other-py other.py mcp")
        env = {**os.environ, "FAKE_CODEX_STATE": str(state),
               "FAKE_CODEX_LOG": str(log)}
        result = installer.register_codex(cli=str(script), python=sys.executable,
                                          skill=SRC.parent.parent, env=env)
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "conflict")
        self.assertNotIn("mcp add", log.read_text())

    def test_missing_cli_reports_the_manual_fallback(self):
        result = installer.register_codex(cli=None, python=sys.executable,
                                          skill=SRC.parent.parent,
                                          env={**os.environ, "PATH": ""})
        self.assertFalse(result["ok"])
        self.assertIn("codex mcp add", result["manual_command"])

    def test_config_path_honors_abdullah_config(self):
        target = self.root / "custom" / "config.json"
        with patch.dict(os.environ, {"ABDULLAH_CONFIG": str(target)}):
            self.assertEqual(installer.effective_config_path(), target)
            self.assertEqual(installer.register_codex(
                cli=None, python=sys.executable, skill=SRC.parent.parent)["required_env"]
                ["ABDULLAH_CONFIG"], str(target))


if __name__ == "__main__":
    unittest.main()
