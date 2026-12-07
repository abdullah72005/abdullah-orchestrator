"""v1.3.4: Claude setup health, repair, isolation and worker MCP boundary.

Every host file, CLI and working directory is disposable.  No real Claude
configuration, credential, app or model call is touched.
"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import contextlib

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import install_wsl  # noqa: E402
import test_orchestrator as baseline  # noqa: E402

orc = baseline.orc


FAKE_CLAUDE = r'''#!{python}
import json, os, pathlib, sys
store = pathlib.Path(os.environ['FAKE_CLAUDE_STORE'])
log = pathlib.Path(os.environ['FAKE_CLAUDE_LOG'])
mode = os.environ.get('FAKE_CLAUDE_MODE', 'normal')
args = sys.argv[1:]
previous = log.read_text() if log.exists() else ''
log.write_text(previous + ' '.join(args) + '\n')
state = json.loads(store.read_text()) if store.exists() else {'mcpServers': {}}
state.setdefault('mcpServers', {})
name = 'abdullah-orchestrator'

def save():
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps(state, indent=2, sort_keys=True))

if args[:2] == ['mcp', 'get']:
    if mode == 'json_null':
        print('{"mcpServers": null}')
        raise SystemExit(0)
    server = state['mcpServers'].get(args[2])
    if mode == 'hide_existing' and args[2] == name:
        server = None
    if (mode == 'hide_once_replace_entry' and args[2] == name
            and previous.count('mcp get') == 0):
        server = None
    if not server:
        print('No MCP server found with name: ' + args[2], file=sys.stderr)
        raise SystemExit(1)
    print(args[2] + ':')
    print('  Scope: ' + server.get('scope', 'user') + ' config')
    print('  Type: ' + server.get('type', 'stdio'))
    if mode != 'connect_unknown':
        if mode == 'connect_failed':
            print('  Status: Failed to connect')
            print('  Issue: authentication required for this host')
        elif mode == 'weird_diagnostics':
            print('  Status: Unknown (last known: connected)')
            print('  Issue: https://bad url Authorization: Bearer SYNTHETIC_BEARER_123')
        else:
            print('  Status: Connected')
    print('  Command: ' + server['command'])
    print('  Args: ' + ' '.join(server.get('args', [])))
    raise SystemExit(0)
if args[:2] == ['mcp', 'add']:
    separator = args.index('--')
    server = {'scope': 'user', 'type': 'stdio',
              'command': args[separator + 1], 'args': args[separator + 2:]}
    if mode not in {'replace_entry', 'hide_once_replace_entry'}:
        if isinstance(state['mcpServers'].get(name), dict):
            server = {**state['mcpServers'][name], **server,
                      'env': state['mcpServers'][name].get('env', {})}
    state['mcpServers'][name] = server
    save()
    raise SystemExit(0)
if args[:2] == ['mcp', 'remove']:
    state['mcpServers'].pop(args[-1], None)
    save()
    raise SystemExit(0)
raise SystemExit(3)
'''


def write_executable(path, text, python=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.replace("{python}", python or sys.executable))
    path.chmod(0o755)
    return path


class ClaudeInstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.skill = self.root / "skill"
        (self.skill / "scripts").mkdir(parents=True)
        (self.skill / "scripts/orchestrator.py").write_text("# supervisor\n")
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps(
            {"limits": {"max_stage_seconds": 17_000}}), encoding="utf-8")
        self.fake = write_executable(self.root / "bin/claude", FAKE_CLAUDE)
        self.log = self.root / "claude.log"
        self.store = self.root / "claude-home/.claude.json"
        self.settings = self.root / "claude-home/settings.json"
        self.env = {**os.environ, "FAKE_CLAUDE_STORE": str(self.store),
                    "FAKE_CLAUDE_LOG": str(self.log),
                    "FAKE_CLAUDE_MODE": "normal",
                    "CLAUDE_CONFIG_DIR": str(self.root / "claude-home")}
        self.env.pop(install_wsl.CLAUDE_BIN_ENV, None)

    def seed(self, servers, settings=None):
        self.store.parent.mkdir(parents=True, exist_ok=True)
        self.store.write_text(json.dumps({"mcpServers": servers}))
        if settings is not None:
            self.settings.write_text(json.dumps(settings))

    def register(self, **kwargs):
        kwargs.setdefault("cli", str(self.fake))
        kwargs.setdefault("python", sys.executable)
        kwargs.setdefault("skill", self.skill)
        kwargs.setdefault("config_path", self.config)
        kwargs.setdefault("env", self.env)
        kwargs.setdefault("store_path", self.store)
        kwargs.setdefault("settings_path", self.settings)
        return install_wsl.register_claude(**kwargs)

    def calls(self, verb):
        if not self.log.exists():
            return 0
        return sum(1 for line in self.log.read_text().splitlines()
                   if line.startswith(verb))

    def test_connection_health_is_separate_from_endpoint_identity(self):
        expected = {"normal": "connected", "connect_failed": "failed",
                    "connect_unknown": "unknown"}
        for mode, state in expected.items():
            with self.subTest(mode=mode):
                self.log.unlink(missing_ok=True)
                self.store.unlink(missing_ok=True)
                self.settings.unlink(missing_ok=True)
                self.env["FAKE_CLAUDE_MODE"] = mode
                result = self.register()
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["state"], "registered")
                self.assertEqual(result["health"]["state"], state)
                if mode == "connect_failed":
                    self.assertTrue(any("authentication" in issue
                                        for issue in result["health"]["issues"]))
                if mode == "connect_unknown":
                    self.assertFalse(result["health"]["reported"])

    def test_same_endpoint_failure_is_a_correct_configuration_not_connected(self):
        correct = install_wsl.supervisor_mcp_entry(
            sys.executable, self.skill, None, self.config)
        self.seed({install_wsl.MCP_SERVER_NAME: {
            "type": "stdio", "command": correct["command"],
            "args": correct["args"], "timeout": correct["timeout"],
            "env": {"ABDULLAH_CONFIG": str(self.config)}}},
            {"env": dict(install_wsl.FOREGROUND_ENV)})
        self.env["FAKE_CLAUDE_MODE"] = "connect_failed"
        result = self.register()
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["changed"])
        self.assertEqual(result["state"], "already_registered")
        self.assertEqual(result["health"]["state"], "failed")
        self.assertEqual(self.calls("mcp add"), 0)

    def test_parse_reports_connected_failed_disabled_and_unknown(self):
        connected = install_wsl.parse_claude_mcp_get(
            "server:\n  Scope: user\n  Status: Connected\n  Type: stdio\n"
            "  Command: /bin/claude\n  Args: mcp\n")
        failed = install_wsl.parse_claude_mcp_get(
            "server:\n  Scope: user\n  Status: Failed to connect\n"
            "  Issue: refused\n  Command: /bin/claude\n")
        unknown = install_wsl.parse_claude_mcp_get(
            "server:\n  Scope: user\n  Command: /bin/claude\n")
        disabled = install_wsl.parse_claude_mcp_get(json.dumps({
            "scope": "user", "command": "/bin/claude", "status": "disabled"}))
        boolean = install_wsl.parse_claude_mcp_get(json.dumps({
            "scope": "user", "command": "/bin/claude", "connected": True}))
        self.assertEqual(connected["health"]["state"], "connected")
        self.assertEqual(failed["health"]["state"], "failed")
        self.assertIn("refused", failed["health"]["issues"][0])
        self.assertEqual(unknown["health"]["state"], "unknown")
        self.assertFalse(unknown["health"]["reported"])
        self.assertEqual(disabled["health"]["state"], "disabled")
        self.assertIn(boolean["health"]["state"], {"connected", "failed"})
        for status, state in (("Pending", "pending"),
                              ("Needs authentication", "auth_required"),
                              ("Disabled", "disabled"),
                              ("Broken", "unknown")):
            with self.subTest(status=status):
                parsed = install_wsl.parse_claude_mcp_get(
                    "server:\n  Scope: user\n  Status: " + status
                    + "\n  Command: /bin/claude\n")
                self.assertEqual(parsed["health"]["state"], state)

    def test_health_never_infers_connection_from_negative_or_stale_text(self):
        cases = {
            "Not healthy": "failed",
            "Unknown (last known: connected)": "unknown",
            "No longer connected": "failed",
            "not connected": "failed",
            "Connected": "connected",
            "\u2713 Connected": "connected",
            "\u2714 Connected": "connected",
            "\u2718 Connected": "failed",
            "\u2717 Connected": "failed",
            "Token expired": "auth_required",
            "Healthy": "connected",
            "Ready": "connected",
        }
        for status, state in cases.items():
            with self.subTest(status=status):
                parsed = install_wsl.parse_claude_mcp_get(
                    "server:\n  Scope: user\n  Status: " + status
                    + "\n  Command: /bin/claude\n")
                self.assertEqual(parsed["health"]["state"], state)

    def test_conflicting_current_statuses_never_prove_a_connection(self):
        text = install_wsl.parse_claude_mcp_get(
            "server:\n  Scope: user\n  Status: Failed to connect\n"
            "  Health: Connected\n  Command: /bin/claude\n")
        self.assertEqual(text["health"]["state"], "failed")
        cases = (
            ({"status": "Connected", "health": "Failed to connect"}, "failed"),
            ({"status": "Connected", "health": "Unknown"}, "unknown"),
            ({"status": ["Connected", "Failed to connect"]}, "failed"),
            ({"connected": True, "status": "Pending"}, "unknown"),
            ({"connected": False, "status": "Connected"}, "failed"),
        )
        for statuses, state in cases:
            with self.subTest(statuses=statuses):
                raw = {"scope": "user", "command": "/bin/claude"}
                raw.update(statuses)
                parsed = install_wsl.parse_claude_mcp_get(json.dumps(raw))
                self.assertEqual(parsed["health"]["state"], state)

    def test_diagnostics_redact_formatted_authorization_and_malformed_urls(self):
        cases = (
            "Authorization: Bearer SYNTHETIC_BEARER_123",
            "authorization = \"Bearer SYNTHETIC_BEARER_123\"",
            "Proxy-Authorization: BASIC SYNTHETIC_BASIC_123",
            "https://bad url Authorization: Bearer SYNTHETIC_BEARER_123",
            "https://user:pass@example.com?token=SYNTHETIC_QUERY_123",
        )
        for text in cases:
            with self.subTest(text=text.split(":", 1)[0]):
                safe = install_wsl._safe_diagnostic(text)
                self.assertNotIn("SYNTHETIC_", safe)
                self.assertNotIn("user:pass", safe)
                self.assertLessEqual(len(safe), 300)
                self.assertNotIn("\x1b", safe)

    def test_malformed_json_identity_is_not_treated_as_missing(self):
        raws = (
            '{"mcpServers": null}',
            '{"mcpServers": []}',
            '{"mcpServers": "server"}',
            '{"mcpServers": {"abdullah-orchestrator": null}}',
            '{"mcpServers": {"abdullah-orchestrator": []}}',
        )
        for raw in raws:
            with self.subTest(raw=raw):
                self.assertIsNone(install_wsl.parse_claude_mcp_get(raw))
                completed = subprocess.CompletedProcess(
                    ["claude"], 0, stdout=raw, stderr="")
                with patch.object(install_wsl.subprocess, "run",
                                  return_value=completed):
                    inspected = install_wsl.inspect_claude_registration(
                        "/bin/claude", env={})
                self.assertEqual(inspected["state"], "error")
                self.assertNotIn("missing", inspected["state"])

    def test_malformed_identity_output_never_becomes_a_registration_attempt(self):
        self.store.parent.mkdir(parents=True, exist_ok=True)
        self.store.write_text(json.dumps({"mcpServers": {}, "keep": "yes"}))
        before = self.store.read_bytes()
        self.env["FAKE_CLAUDE_MODE"] = "json_null"
        with self.assertRaisesRegex(RuntimeError, "unparsable|without guessing"):
            self.register()
        self.assertEqual(self.store.read_bytes(), before)
        self.assertEqual(self.calls("mcp add"), 0)

    def test_weird_diagnostics_are_bounded_sanitized_and_do_not_fail(self):
        self.store.unlink(missing_ok=True)
        self.settings.unlink(missing_ok=True)
        self.env["FAKE_CLAUDE_MODE"] = "weird_diagnostics"
        result = self.register()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["health"]["state"], "unknown")
        rendered = json.dumps(result["health"])
        self.assertNotIn("\\u001b", rendered)
        self.assertNotIn("\\u0007", rendered)
        self.assertNotIn("SYNTHETIC_BEARER", rendered)
        self.assertNotIn("user:pass", rendered)
        self.assertLessEqual(len(result["health"]["issues"][0]), 300)

    def test_installer_output_uses_a_safe_health_summary(self):
        home = self.root / "installer-home"
        home.mkdir()
        abdullah = self.root / "installer-abdullah/config.json"
        self.store.unlink(missing_ok=True)
        self.settings.unlink(missing_ok=True)
        env = {**self.env, "HOME": str(home),
               "ABDULLAH_CONFIG": str(abdullah),
               "PATH": str(self.fake.parent),
               "FAKE_CLAUDE_MODE": "weird_diagnostics"}
        stream = io.StringIO()
        with patch.dict(os.environ, env), \
                contextlib.redirect_stdout(stream):
            install_wsl.install(["--register-claude", "--no-claude"])
        printed = stream.getvalue()
        self.assertIn("Claude connection health: unknown", printed)
        self.assertIn("omitted", printed)
        self.assertNotIn("SYNTHETIC_BEARER", printed)
        self.assertNotIn("user:pass", printed)
        self.assertNotIn("Authorization", printed)

    def test_repair_preserves_custom_environment_and_cli_replacement(self):
        self.seed({install_wsl.MCP_SERVER_NAME: {
            "scope": "user", "type": "stdio",
            "command": "/usr/bin/old-python",
            "args": ["/old/orchestrator.py", "mcp"],
            "env": {"ABDULLAH_STATE_DIR": "/custom/runs", "KEEP": "1"}}})
        result = self.register()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["state"], "repaired")
        entry = json.loads(self.store.read_text())["mcpServers"][
            install_wsl.MCP_SERVER_NAME]
        self.assertEqual(entry["env"]["ABDULLAH_STATE_DIR"], "/custom/runs")
        self.assertEqual(entry["env"]["KEEP"], "1")
        self.assertEqual(entry["env"]["ABDULLAH_CONFIG"], str(self.config))

        # A registration CLI that reports the stale entry missing and then
        # replaces the whole record must not erase the pre-repair environment.
        self.log.unlink(missing_ok=True)
        self.seed({install_wsl.MCP_SERVER_NAME: {
            "scope": "user", "type": "stdio",
            "command": "/usr/bin/old-python",
            "args": ["/old/orchestrator.py", "mcp"],
            "env": {"ABDULLAH_STATE_DIR": "/custom/runs"}}})
        self.env["FAKE_CLAUDE_MODE"] = "hide_once_replace_entry"
        result = self.register()
        self.assertTrue(result["ok"], result)
        entry = json.loads(self.store.read_text())["mcpServers"][
            install_wsl.MCP_SERVER_NAME]
        self.assertEqual(entry["env"]["ABDULLAH_STATE_DIR"], "/custom/runs")
        self.assertEqual(entry["env"]["ABDULLAH_CONFIG"], str(self.config))

    def test_malformed_existing_data_fails_before_write_or_backup(self):
        self.store.parent.mkdir(parents=True)
        self.store.write_text("{not json")
        before = self.store.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "Cannot read"):
            self.register()
        self.assertEqual(self.store.read_bytes(), before)
        self.assertFalse(self.settings.exists())
        self.assertEqual(
            [item.name for item in self.store.parent.glob("*.bak")], [])
        self.assertEqual(self.calls("mcp add"), 0)

    def test_native_windows_refusal_creates_no_links_or_config(self):
        home = self.root / "windows-home"
        home.mkdir()
        abdullah = self.root / "windows-abdullah/config.json"
        with patch.object(install_wsl.sys, "platform", "win32"), \
                patch.dict(os.environ, {
                    "HOME": str(home), "ABDULLAH_CONFIG": str(abdullah)}):
            with self.assertRaisesRegex(RuntimeError, "Native Windows"):
                install_wsl.install(["--register-claude", "--no-claude"])
            with self.assertRaisesRegex(RuntimeError, "Native Windows"):
                install_wsl.register_claude(
                    cli=str(self.fake), python=sys.executable,
                    skill=self.skill, env=self.env,
                    store_path=self.store, settings_path=self.settings)
        self.assertFalse((home / ".claude").exists())
        self.assertFalse((home / ".agents").exists())
        self.assertFalse(abdullah.exists())
        self.assertFalse(self.store.exists())
        self.assertFalse(self.settings.exists())

    def test_explicit_executable_override_survives_missing_path_and_spaces(self):
        spaced = write_executable(self.root / "bin dir/claude", FAKE_CLAUDE)
        self.env["PATH"] = ""
        self.env[install_wsl.CLAUDE_BIN_ENV] = str(spaced)
        result = self.register(cli=None)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["required_env"][install_wsl.CLAUDE_BIN_ENV],
                         str(spaced))
        snippets = install_wsl.manual_claude_snippets(
            sys.executable, self.skill, config_path=self.config, env=self.env)
        self.assertIn(shlex.quote(str(spaced)), snippets["manual_command"])
        self.assertIn(shlex.quote(str(spaced)), snippets["timeout_command"])
        self.assertEqual(
            snippets["mcp_server"]["content"][install_wsl.MCP_SERVER_NAME]
            ["env"][install_wsl.CLAUDE_BIN_ENV], str(spaced))
        for bad in ("relative/claude", str(self.root / "missing/claude")):
            with self.subTest(bad=bad):
                self.env[install_wsl.CLAUDE_BIN_ENV] = bad
                self.store.unlink(missing_ok=True)
                with self.assertRaisesRegex(RuntimeError, "absolute|executable"):
                    self.register(cli=None)
                self.assertFalse(self.store.exists())

    def test_switching_back_to_path_removes_stale_managed_override(self):
        explicit = write_executable(self.root / "explicit-bin/claude", FAKE_CLAUDE)
        on_path = write_executable(self.root / "path-bin/claude", FAKE_CLAUDE)
        self.env["PATH"] = str(on_path.parent)
        self.env[install_wsl.CLAUDE_BIN_ENV] = str(explicit)
        self.seed({"unrelated": {"type": "stdio", "command": "/usr/bin/other",
                                 "args": ["serve"]}})
        first = self.register(cli=None)
        self.assertTrue(first["ok"], first)
        stored = json.loads(self.store.read_text())
        managed = stored["mcpServers"][install_wsl.MCP_SERVER_NAME]
        self.assertEqual(managed["env"][install_wsl.CLAUDE_BIN_ENV],
                         str(explicit))
        # A user-owned key survives the later managed-key reset.
        managed["env"]["ABDULLAH_STATE_DIR"] = "/custom/runs"
        self.store.write_text(json.dumps(stored))

        explicit.unlink()
        self.env.pop(install_wsl.CLAUDE_BIN_ENV, None)
        second = self.register(cli=None)
        self.assertTrue(second["ok"], second)
        stored = json.loads(self.store.read_text())
        managed = stored["mcpServers"][install_wsl.MCP_SERVER_NAME]
        self.assertNotIn(install_wsl.CLAUDE_BIN_ENV, managed["env"])
        self.assertEqual(managed["env"]["ABDULLAH_STATE_DIR"], "/custom/runs")
        self.assertEqual(managed["env"]["ABDULLAH_CONFIG"], str(self.config))
        self.assertIn("unrelated", stored["mcpServers"])
        self.assertEqual(orc.claude_executable_path(self.env),
                         (str(on_path), None))

    def test_missing_cli_still_points_at_the_override_contract(self):
        with patch.object(install_wsl.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "ABDULLAH_CLAUDE_BIN|install it"):
                self.register(cli=None)


class ClaudeLaunchAndPreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.jpath = self.root / "job"
        self.jpath.mkdir()
        self.evidence = self.root / "run/evidence"
        self.evidence.mkdir(parents=True)
        self.claude_home = self.root / "claude-home"
        self.claude_home.mkdir()
        self.store = self.claude_home / ".claude.json"
        self.settings = self.claude_home / "settings.json"
        # Preflight must judge this fixture, not the operator's Claude session:
        # drop ambient ANTHROPIC_*/CLAUDE_* keys for the duration of the test.
        ambient = {key: os.environ.pop(key) for key in list(os.environ)
                   if key.startswith(("ANTHROPIC_", "CLAUDE_"))}
        self.addCleanup(os.environ.update, ambient)
        self.env = {**os.environ, "CLAUDE_CONFIG_DIR": str(self.claude_home)}
        self.env.pop(orc.CLAUDE_BIN_ENV, None)

    def route(self):
        return {"provider": "claude", "model": "opus-5.5", "effort": "high",
                "billing": "subscription"}

    def test_architect_command_is_strict_and_keeps_confined_evidence(self):
        self.store.write_text(json.dumps({"mcpServers": {
            "abdullah-orchestrator": {"command": "/usr/bin/python3",
                                      "args": ["orchestrator.py", "mcp"]},
            "unrelated": {"command": "/usr/bin/other"},
            "lean-ctx": {"command": "/home/me/.local/bin/lean-ctx"}}}))
        with patch.dict(os.environ, self.env):
            cmd, env, fmt = orc.cli_command(
                "claude", "architect", self.route(), "prompt", self.jpath,
                evidence_root=self.evidence)
        self.assertEqual(fmt, "claude")
        self.assertIn("--strict-mcp-config", cmd)
        self.assertEqual(cmd[0], "claude")
        self.assertIn("-p", cmd)
        self.assertIn("--json-schema", cmd)
        self.assertEqual(cmd[cmd.index("--effort") + 1], "high")
        self.assertEqual(cmd[cmd.index("--model") + 1], "opus-5.5")
        self.assertEqual(cmd[cmd.index("--permission-mode") + 1],
                         "bypassPermissions")
        config_path = Path(cmd[cmd.index("--mcp-config") + 1])
        self.assertTrue(config_path.is_file())
        config = json.loads(config_path.read_text())
        self.assertEqual(set(config["mcpServers"]), {"lean-ctx"})
        lean = config["mcpServers"]["lean-ctx"]
        self.assertEqual(lean["command"], "/home/me/.local/bin/lean-ctx")
        self.assertEqual(lean["env"]["LEAN_CTX_READ_ONLY_ROOTS"],
                         str(self.evidence.resolve()))
        self.assertEqual(lean["env"]["__LEAN_CTX_NO_DAEMON"], "1")
        self.assertEqual(env["LEAN_CTX_READ_ONLY_ROOTS"],
                         str(self.evidence.resolve()))

    def test_absent_evidence_server_still_excludes_inherited_orchestrator(self):
        self.store.write_text(json.dumps({"mcpServers": {
            "abdullah-orchestrator": {"command": "/usr/bin/python3"},
            "lean-ctx": {"command": "/home/me/.local/bin/lean-ctx"}}}))
        with patch.dict(os.environ, self.env):
            cmd, _env, _fmt = orc.cli_command(
                "claude", "implementer", self.route(), "prompt", self.jpath)
        config = json.loads(
            Path(cmd[cmd.index("--mcp-config") + 1]).read_text())
        self.assertEqual(config, {"mcpServers": {}})

    def test_no_evidence_root_skips_the_optional_store_lookup(self):
        with patch.dict(os.environ, self.env), \
                patch.object(orc, "read_json",
                             side_effect=AssertionError("optional store read")):
            cmd, _env, _fmt = orc.cli_command(
                "claude", "implementer", self.route(), "prompt", self.jpath)
        config = json.loads(
            Path(cmd[cmd.index("--mcp-config") + 1]).read_text())
        self.assertEqual(config, {"mcpServers": {}})

    def test_malformed_optional_evidence_store_cannot_abort_launch(self):
        cases = (
            {"mcpServers": None},
            {"mcpServers": []},
            {"mcpServers": {"lean-ctx": None}},
            {"mcpServers": {"lean-ctx": {"type": "http", "url": "https://x"}}},
            {"mcpServers": {"lean-ctx": {"command": ["/bin/lean-ctx"]}}},
            "{not json",
        )
        for value in cases:
            with self.subTest(store=value):
                if isinstance(value, str):
                    self.store.write_text(value)
                else:
                    self.store.write_text(json.dumps(value))
                with patch.dict(os.environ, self.env):
                    cmd, _env, _fmt = orc.cli_command(
                        "claude", "architect", self.route(), "prompt",
                        self.jpath, evidence_root=self.evidence)
                self.assertIn("--strict-mcp-config", cmd)
                config = json.loads(
                    Path(cmd[cmd.index("--mcp-config") + 1]).read_text())
                self.assertEqual(config, {"mcpServers": {}})
                self.assertNotIn("abdullah-orchestrator", config["mcpServers"])

    def test_ordinary_path_discovery_is_preserved_when_override_is_unset(self):
        fake = write_executable(self.root / "path-bin/claude", "#!/bin/sh\nexit 0\n")
        env = {**self.env, "PATH": str(fake.parent)}
        with patch.dict(os.environ, env):
            exact, problem = orc.exact_dispatch_executable(
                {"provider": "claude"}, {})
        self.assertIsNone(problem)
        self.assertEqual(exact, str(fake))

    def test_executable_override_controls_preflight_and_launch_argv(self):
        fake = write_executable(self.root / "bin dir/claude", "#!/bin/sh\nexit 0\n")
        env = {**self.env, orc.CLAUDE_BIN_ENV: str(fake), "PATH": ""}
        with patch.dict(os.environ, env):
            exact, problem = orc.exact_dispatch_executable(
                {"provider": "claude"}, {})
            self.assertIsNone(problem)
            self.assertEqual(exact, str(fake))
            cmd, problem = orc.bind_exact_executable(
                ["claude", "-p"], {"provider": "claude"}, {})
            self.assertIsNone(problem)
            self.assertEqual(cmd[0], str(fake))
        for bad in ("relative/claude", str(self.root / "missing/claude")):
            with self.subTest(bad=bad), patch.dict(
                    os.environ, {**env, orc.CLAUDE_BIN_ENV: bad}):
                exact, problem = orc.exact_dispatch_executable(
                    {"provider": "claude"}, {})
                self.assertIsNone(exact)
                self.assertIn("ABDULLAH_CLAUDE_BIN", problem)

    def test_local_bypass_denial_fails_preflight_before_any_stage(self):
        self.settings.write_text(json.dumps({
            "permissions": {"disableBypassPermissionsMode": "disable"}}))
        with patch.dict(os.environ, self.env):
            policy = orc.claude_permission_policy(self.root)
            self.assertEqual(policy["state"], "disabled")
            result = orc.route_preflight(
                "architect", self.route(), project=self.root)
        self.assertFalse(result["ok"])
        self.assertEqual(result["classification"], "permission_policy")
        self.assertIn("disableBypassPermissionsMode", result["reasons"][0])

    def test_no_proven_denial_preserves_current_permission_behavior(self):
        self.settings.write_text(json.dumps({"theme": "dark"}))
        with patch.dict(os.environ, self.env):
            result = orc.route_preflight(
                "architect", self.route(), project=self.root)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["permission_policy"]["state"], "enabled")

    def test_runtime_bypass_refusal_is_classified_permission_denied(self):
        raw = json.dumps({"error": {
            "message": "bypassPermissions mode is disabled by managed settings"}})
        self.assertEqual(orc.classify_provider_failure(raw), "permission_denied")


class McpWorkerBoundaryTests(unittest.TestCase):
    MUTATING = sorted(orc.WORKER_MUTATING_MCP_TOOLS)

    def call(self, name, arguments=None):
        return orc.mcp_handle({
            "jsonrpc": "2.0", "id": 7, "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {"run_id": "r"}}})

    def test_marked_worker_mutations_are_refused_before_the_call(self):
        for name in self.MUTATING:
            with self.subTest(tool=name), \
                    patch.dict(os.environ, {"ABDULLAH_AGENT_CONTEXT": "architect"}), \
                    patch.object(orc, "_mcp_tool_call",
                                 side_effect=AssertionError("mutated")):
                response = self.call(name)
                result = response["result"]
                self.assertTrue(result["isError"])
                payload = json.loads(result["content"][0]["text"])
                self.assertEqual(payload["code"],
                                 "dispatched_worker_mutation_refused")
                self.assertFalse(payload["run_mutated"])

    def test_read_only_worker_calls_and_controller_progression_still_work(self):
        with patch.dict(os.environ, {"ABDULLAH_AGENT_CONTEXT": "architect"}), \
                patch.object(orc, "_mcp_tool_call",
                             return_value={"ok": True}) as called:
            self.assertFalse(self.call("orchestrator_status")["result"]["isError"])
            self.assertEqual(called.call_count, 1)
        with patch.dict(os.environ, {
                "ABDULLAH_AGENT_CONTEXT": "", "ABDULLAH_PARENT_JOB": ""}), \
                patch.object(orc, "_mcp_tool_call",
                             return_value={"ok": True}) as called:
            self.assertFalse(self.call("orchestrator_stage")["result"]["isError"])
            self.assertEqual(called.call_count, 1)

    def test_async_and_batched_dispatch_refuse_before_launch(self):
        with patch.dict(os.environ, {"ABDULLAH_AGENT_CONTEXT": "implementer"}), \
                patch.object(orc, "_mcp_tool_call",
                             side_effect=AssertionError("mutated")):
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "orchestrator_stage",
                                  "arguments": {"run_id": "r"}}}
            out = io.BytesIO()
            orc.mcp_serve(io.StringIO(json.dumps(request) + "\n"), out)
            response = json.loads(out.getvalue().decode().splitlines()[0])
            payload = json.loads(response["result"]["content"][0]["text"])
            self.assertTrue(response["result"]["isError"])
            self.assertEqual(payload["code"],
                             "dispatched_worker_mutation_refused")

            batch = json.dumps([request])
            out = io.BytesIO()
            orc.mcp_serve(io.StringIO(batch + "\n"), out)
            replies = [json.loads(line) for line in
                       out.getvalue().decode().splitlines() if line.strip()]
            self.assertEqual(len(replies), 1)
            elements = replies[0] if isinstance(replies[0], list) else replies
            payload = json.loads(
                elements[0]["result"]["content"][0]["text"])
            self.assertEqual(payload["code"],
                             "dispatched_worker_mutation_refused")


if __name__ == "__main__":
    unittest.main()
