"""v1.3 workstream 5: MCP framing, installer verification and release identity."""
from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
import threading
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

    def test_notifications_are_silent_and_malformed_envelopes_are_typed(self):
        self.assertIsNone(orc.mcp_handle(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertIsNone(orc.mcp_handle(
            {"jsonrpc": "2.0", "method": "notifications/cancelled",
             "params": {"requestId": 9}}))
        self.assertIsNone(orc.mcp_handle(
            {"jsonrpc": "2.0", "method": "unknown/notification"}))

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

        # Parse errors, batch rejection and UTF-8 survive byte framing.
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

    def test_malformed_tools_call_envelope_never_reaches_a_mutating_call(self):
        line = json.dumps({"jsonrpc": "1.0", "id": 6, "method": "tools/call",
                           "params": {"name": "orchestrator_stage",
                                      "arguments": {"run_id": "run-1234"}}})
        with patch.object(orc, "_mcp_tool_call") as tool:
            responses = _serve(line + "\n")
        tool.assert_not_called()
        self.assertEqual(responses[0]["error"]["code"], -32600)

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


class ProgressOrderingTests(unittest.TestCase):
    @staticmethod
    def _snapshot(**overrides):
        snapshot = {
            "attempt_id": "attempt-1",
            "active": True,
            "ownership": "owned",
            "stage": "implement",
            "role": "implementer",
            "elapsed_seconds": 1.0,
        }
        snapshot.update(overrides)
        return snapshot

    def test_final_progress_is_last_and_elapsed_ticks_are_coalesced(self):
        snapshots = iter([
            self._snapshot(),
            self._snapshot(elapsed_seconds=2.0),
            self._snapshot(active=False, ownership="complete",
                           elapsed_seconds=3.0, outcome="complete"),
        ])
        sent = []

        def reader(_run_id):
            return next(snapshots, None)

        def send(_token, sequence, message):
            sent.append((sequence, message))
            return True

        orc._emit_stage_progress(
            send, "token", "run-1", {"attempt": "attempt-1"},
            threading.Event(), snapshot_reader=reader, interval=0.0)

        self.assertEqual([sequence for sequence, _ in sent], [1, 2])
        self.assertIn("complete", sent[-1][1])
        self.assertNotIn("2s", sent[0][1])


class ReleaseIdentityTests(unittest.TestCase):
    def test_product_version_and_provenance_are_versioned(self):
        self.assertEqual(orc.PRODUCT_VERSION, "1.4.0")
        self.assertEqual(orc.SUPERVISOR_VERSION, "3.1.0")
        self.assertEqual(orc.SOURCE_PROVENANCE_VERSION, 4)
        self.assertEqual(orc.VERIFICATION_EVIDENCE_VERSION, 2)
        changelog = (SRC.parent.parent / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn("## [1.3.2]", changelog)
        # Historical release notes stay present and are never rewritten.
        self.assertIn("## [1.3.0]", changelog)
        self.assertIn("Public product version **1.4.0**",
                      (SRC.parent.parent / "SKILL.md").read_text(encoding="utf-8"))
        self.assertTrue((SRC.parent.parent / "docs/controlling-chat.md").is_file())


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def _fake_codex(self, existing=None):
        script = self.root / "codex"
        config = self.root / "codex-config.toml"
        log = self.root / "codex-log.txt"
        if existing is not None:
            config.write_text(
                "[mcp_servers.other]\ncommand = \"/usr/bin/other\"\n\n"
                "[mcp_servers.abdullah-orchestrator]\n"
                "command = \"/usr/bin/other-py\"\n"
                "args = [\"/tmp/other.py\", \"mcp\"]\n")
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import os, re, sys\n"
            "from pathlib import Path\n"
            "config = Path(os.environ['FAKE_CODEX_CONFIG'])\n"
            "log = Path(os.environ['FAKE_CODEX_LOG'])\n"
            "previous = log.read_text() if log.exists() else ''\n"
            "log.write_text(previous + ' '.join(sys.argv[1:]) + '\\n')\n"
            "args = sys.argv[1:]\n"
            "text = config.read_text() if config.exists() else ''\n"
            "def record():\n"
            "    m = re.search(r'^\\s*\\[mcp_servers\\.abdullah-orchestrator\\]\\s*$', text, re.M)\n"
            "    if not m: return None\n"
            "    body = text[m.end():]\n"
            "    nxt = re.search(r'^\\s*\\[', body, re.M)\n"
            "    body = body[:nxt.start()] if nxt else body\n"
            "    c = re.search(r'^\\s*command\\s*=\\s*\"([^\"]*)\"', body, re.M)\n"
            "    a = re.search(r'^\\s*args\\s*=\\s*\\[(.*?)\\]', body, re.M | re.S)\n"
            "    if not c: return None\n"
            "    return [c.group(1)] + re.findall(r'\"([^\"]*)\"', a.group(1) if a else '')\n"
            "if args[:2] == ['mcp', 'get']:\n"
            "    items = record()\n"
            "    if items:\n"
            "        print('command: ' + ' '.join(items)); raise SystemExit(0)\n"
            "    print('No MCP server found with name: abdullah-orchestrator')\n"
            "    raise SystemExit(1)\n"
            "if args[:2] == ['mcp', 'add']:\n"
            "    sep = args.index('--')\n"
            "    section = ('[mcp_servers.abdullah-orchestrator]\\ncommand = \"'\n"
            "               + args[sep + 1] + '\"\\nargs = ['\n"
            "               + ', '.join('\"' + item + '\"' for item in args[sep + 2:])\n"
            "               + ']\\n')\n"
            "    if not record():\n"
            "        config.write_text(text + ('\\n' if text else '') + section)\n"
            "    raise SystemExit(0)\n"
            "raise SystemExit(2)\n")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        return script, config, log

    def test_register_verifies_final_record_and_repairs_stale_entry(self):
        script, config, log = self._fake_codex()
        env = {**os.environ, "FAKE_CODEX_CONFIG": str(config),
               "FAKE_CODEX_LOG": str(log)}
        result = installer.register_codex(
            cli=str(script), python=sys.executable,
            skill=SRC.parent.parent, env=env, codex_config=config)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["changed"])
        self.assertEqual(result["state"], "registered")
        self.assertIn("ABDULLAH_CONFIG", result["required_env"])
        self.assertIn("tool_timeout_sec = 18000", config.read_text())
        calls = log.read_text().splitlines()
        self.assertGreaterEqual(sum(1 for item in calls if item.startswith("mcp get")), 3)

        # A stale orchestrator entry is repaired with a backup; unrelated
        # tables and their settings survive.
        script, config, log = self._fake_codex(
            existing="command: other-py other.py mcp")
        env = {**os.environ, "FAKE_CODEX_CONFIG": str(config),
               "FAKE_CODEX_LOG": str(log)}
        stale = installer.register_codex(
            cli=str(script), python=sys.executable, skill=SRC.parent.parent,
            env=env, codex_config=config)
        self.assertTrue(stale["ok"], stale)
        self.assertEqual(stale["state"], "repaired")
        self.assertTrue(stale["backup"] and Path(stale["backup"]).exists())
        repaired = config.read_text()
        self.assertIn("[mcp_servers.other]", repaired)
        self.assertIn("tool_timeout_sec = 18000", repaired)
        self.assertNotIn("other.py", repaired.split(
            "[mcp_servers.abdullah-orchestrator]", 1)[1])

    def test_missing_cli_and_config_path_fallback(self):
        result = installer.register_codex(cli=None, python=sys.executable,
                                          skill=SRC.parent.parent,
                                          env={**os.environ, "PATH": ""})
        self.assertFalse(result["ok"])
        self.assertIn("codex mcp add", result["manual_command"])

        target = self.root / "custom" / "config.json"
        with patch.dict(os.environ, {"ABDULLAH_CONFIG": str(target),
                                     "PATH": ""}):
            self.assertEqual(installer.effective_config_path(), target)
            fallback = installer.register_codex(
                cli=None, python=sys.executable, skill=SRC.parent.parent)
            self.assertEqual(fallback["required_env"]["ABDULLAH_CONFIG"],
                             str(target))


if __name__ == "__main__":
    unittest.main()
