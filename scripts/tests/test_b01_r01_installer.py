"""Batch-01 R01: installer registers and verifies the effective host record.

Every host path, CLI and candidate is test-owned.  The fake CLIs read the same
settings files the real hosts read, so a substring match or a preview can never
count as verified registration.  The public installer boundary is exercised in
a subprocess with a disposable HOME, CODEX_HOME, CLAUDE_CONFIG_DIR and
ABDULLAH_CONFIG; no real user file is read or written.
"""
from __future__ import annotations

import json
import io
import os
from contextlib import redirect_stdout
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import install_wsl  # noqa: E402


FAKE_CODEX = '''#!{python}
import os, re, sys
from pathlib import Path
config = Path(os.environ["FAKE_CODEX_CONFIG"])
log = Path(os.environ["FAKE_CODEX_LOG"])
mode = os.environ.get("FAKE_CODEX_MODE", "normal")
args = sys.argv[1:]
previous = log.read_text() if log.exists() else ""
log.write_text(previous + " ".join(args) + "\\n")
text = config.read_text() if config.exists() else ""

def record():
    header = re.search(r"^\\s*\\[mcp_servers\\.abdullah-orchestrator\\]\\s*$",
                       text, re.M)
    if not header:
        return None
    body = text[header.end():]
    following = re.search(r"^\\s*\\[", body, re.M)
    body = body[:following.start()] if following else body
    command = re.search(r'^\\s*command\\s*=\\s*"([^"]*)"', body, re.M)
    if not command:
        return None
    argv = re.search(r"^\\s*args\\s*=\\s*\\[(.*?)\\]", body, re.M | re.S)
    return [command.group(1)] + re.findall(r'"([^"]*)"', argv.group(1) if argv else "")

if args[:2] == ["mcp", "get"]:
    if mode == "get_error":
        print("permission denied while reading config", file=sys.stderr)
        raise SystemExit(2)
    items = record()
    if items:
        print("command: " + " ".join(items))
        raise SystemExit(0)
    print("No MCP server found with name: abdullah-orchestrator")
    raise SystemExit(1)
if args[:2] == ["mcp", "add"]:
    if mode == "add_fail":
        print("add failed", file=sys.stderr)
        raise SystemExit(1)
    separator = args.index("--")
    section = ("[mcp_servers.abdullah-orchestrator]\\n"
               'command = "' + args[separator + 1] + '"\\nargs = ['
               + ", ".join('"' + item + '"' for item in args[separator + 2:])
               + "]\\n")
    if not record():
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(text + ("\\n" if text else "") + section)
    raise SystemExit(0)
raise SystemExit(2)
'''


FAKE_CLAUDE = '''#!{python}
import json, os, sys
from pathlib import Path
store = Path(os.environ["FAKE_CLAUDE_STORE"])
log = Path(os.environ["FAKE_CLAUDE_LOG"])
mode = os.environ.get("FAKE_CLAUDE_MODE", "normal")
args = sys.argv[1:]
previous = log.read_text() if log.exists() else ""
log.write_text(previous + " ".join(args) + "\\n")
state = json.loads(store.read_text()) if store.exists() else {"mcpServers": {}}
state.setdefault("mcpServers", {})

def save():
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps(state, indent=2, sort_keys=True))

if args[:2] == ["mcp", "get"]:
    server = state["mcpServers"].get(args[2])
    if mode == "get_error":
        print("permission denied while reading config", file=sys.stderr)
        raise SystemExit(2)
    if mode == "add_unverified" and args[2] == "abdullah-orchestrator":
        server = None
    if not server:
        print("No MCP server found with name: " + args[2], file=sys.stderr)
        raise SystemExit(1)
    print(args[2] + ":")
    print("  Scope: " + server.get("scope", "user") + " config")
    print("  Type: " + server.get("type", "stdio"))
    print("  Command: " + server["command"])
    print("  Args: " + " ".join(server.get("args", [])))
    raise SystemExit(0)
if args[:2] == ["mcp", "add"]:
    if mode == "add_fail":
        print("add failed", file=sys.stderr)
        raise SystemExit(1)
    separator = args.index("--")
    name = [item for item in args[2:separator]
            if not item.startswith("-") and item not in {"user", "stdio"}][-1]
    state["mcpServers"][name] = {"scope": "user", "type": "stdio",
                                  "command": args[separator + 1],
                                  "args": args[separator + 2:]}
    if mode != "add_unverified":
        save()
    raise SystemExit(0)
if args[:2] == ["mcp", "remove"]:
    state["mcpServers"].pop(args[-1], None)
    save()
    raise SystemExit(0)
raise SystemExit(3)
'''


def _write_executable(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.replace("{python}", sys.executable))
    path.chmod(0o755)
    return path


def _mode(path):
    return stat.S_IMODE(Path(path).stat().st_mode)


class _InstallerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.skill = self.root / "skill"
        (self.skill / "scripts").mkdir(parents=True)
        (self.skill / "scripts/orchestrator.py").write_text("# supervisor\n")
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps(
            {"limits": {"max_stage_seconds": 17_000}}), encoding="utf-8")

    def config_with_stage(self, seconds):
        path = self.root / f"config-{seconds}.json"
        path.write_text(json.dumps(
            {"limits": {"max_stage_seconds": seconds}}), encoding="utf-8")
        return path


class CodexInstallerTests(_InstallerCase):
    def setUp(self):
        super().setUp()
        self.codex = _write_executable(self.bin / "codex", FAKE_CODEX)
        self.codex_config = self.root / "codex/config.toml"
        self.log = self.root / "codex.log"
        self.env = {**os.environ,
                    "FAKE_CODEX_CONFIG": str(self.codex_config),
                    "FAKE_CODEX_LOG": str(self.log),
                    "FAKE_CODEX_MODE": "normal"}

    def register(self, **kwargs):
        kwargs.setdefault("cli", str(self.codex))
        kwargs.setdefault("python", sys.executable)
        kwargs.setdefault("skill", self.skill)
        kwargs.setdefault("config_path", self.config)
        kwargs.setdefault("env", self.env)
        kwargs.setdefault("codex_config", self.codex_config)
        return install_wsl.register_codex(**kwargs)

    def calls(self, verb):
        if not self.log.exists():
            return 0
        return sum(1 for line in self.log.read_text().splitlines()
                   if line.startswith(verb))

    def test_fresh_registration_writes_and_verifies_timeout_and_environment(self):
        result = self.register()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["state"], "registered")
        self.assertTrue(result["changed"])
        self.assertEqual(result["config_path"], str(self.codex_config))
        text = self.codex_config.read_text()
        self.assertIn("tool_timeout_sec = 18000", text)
        self.assertIn("ABDULLAH_CONFIG", text)
        self.assertEqual(result["required_env"]["ABDULLAH_CONFIG"],
                         str(install_wsl.effective_config_path(self.config)))
        # One pre-check plus two effective verifications.
        self.assertGreaterEqual(self.calls("mcp get"), 3)
        before = self.codex_config.read_bytes()
        again = self.register()
        self.assertFalse(again["changed"])
        self.assertEqual(again["state"], "already_registered")
        self.assertEqual(self.codex_config.read_bytes(), before)
        self.assertIsNone(again["backup"])

    def test_already_correct_record_is_a_noop_verified_twice(self):
        entry = install_wsl.supervisor_mcp_entry(
            sys.executable, self.skill, None, self.config)
        required = {"ABDULLAH_CONFIG":
                    str(install_wsl.effective_config_path(self.config))}
        self.codex_config.parent.mkdir(parents=True)
        self.codex_config.write_text(
            install_wsl._codex_section_text(entry, required))
        before = self.codex_config.read_bytes()
        result = self.register()
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["changed"])
        self.assertEqual(result["state"], "already_registered")
        self.assertEqual(self.codex_config.read_bytes(), before)
        self.assertIsNone(result["backup"])
        self.assertEqual(self.calls("mcp add"), 0)
        # One initial inspection plus two effective verifications.
        self.assertEqual(self.calls("mcp get"), 3)

    def test_stale_entry_is_repaired_with_private_backup_preserving_unrelated(self):
        self.codex_config.parent.mkdir(parents=True)
        self.codex_config.write_text(
            'model = "keep-me"\n\n'
            '[mcp_servers.other]\ncommand = "/usr/bin/other"\n'
            'tool_timeout_sec = 12\n\n'
            '[mcp_servers.abdullah-orchestrator]\n'
            'command = "/usr/bin/old-python"\n'
            'args = ["/old/checkout/orchestrator.py", "mcp"]\n'
            'tool_timeout_sec = 300\n')
        result = self.register()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["state"], "repaired")
        self.assertTrue(result["changed"])
        backup = Path(result["backup"])
        self.assertTrue(backup.exists())
        self.assertEqual(_mode(backup), 0o600)
        text = self.codex_config.read_text()
        self.assertIn('model = "keep-me"', text)
        self.assertIn("[mcp_servers.other]", text)
        self.assertIn("tool_timeout_sec = 12", text.split(
            "[mcp_servers.abdullah-orchestrator]", 1)[0])
        self.assertNotIn("/old/checkout", text)
        self.assertIn("tool_timeout_sec = 18000", text)

    def test_missing_cli_and_failed_add_are_clear_non_successes(self):
        missing = self.register(cli=None, env={**self.env, "PATH": ""})
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["state"], "missing_cli")
        self.assertIn("tool_timeout_sec", missing["manual_setup"]["section"])
        self.assertIn("codex mcp add", missing["manual_command"])
        self.assertFalse(self.codex_config.exists())

        self.env["FAKE_CODEX_MODE"] = "add_fail"
        failed = self.register()
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["state"], "add_failed")
        self.assertFalse(self.codex_config.exists())

    def test_inspection_error_is_not_treated_as_missing(self):
        self.env["FAKE_CODEX_MODE"] = "get_error"
        result = self.register()
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "inspect_failed")
        self.assertIn("not proof", result["reason"])
        self.assertEqual(self.calls("mcp add"), 0)

    def test_timeout_is_finite_and_wired_to_the_seconds_setting(self):
        with self.assertRaisesRegex(ValueError, "insufficient"):
            self.register(timeout_ms=1_000)
        self.assertFalse(self.codex_config.exists())
        for value in (True, 0, -1, float("inf"), "18000000"):
            with self.assertRaises((ValueError, TypeError), msg=repr(value)):
                self.register(timeout_ms=value)

        larger = self.config_with_stage(20_000)
        with self.assertRaisesRegex(ValueError, "requires at least 20060000"):
            self.register(config_path=larger)
        result = self.register(timeout_ms=21_000_000, config_path=larger)
        self.assertTrue(result["ok"], result)
        self.assertIn("tool_timeout_sec = 21000",
                      self.codex_config.read_text())

    def test_custom_abdullah_config_is_recorded_as_required_environment(self):
        custom = self.root / "custom/config.json"
        result = self.register(config_path=custom)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["required_env"]["ABDULLAH_CONFIG"], str(custom))
        text = self.codex_config.read_text()
        self.assertIn(str(custom), text)


class ClaudeInstallerTests(_InstallerCase):
    def setUp(self):
        super().setUp()
        self.claude = _write_executable(self.bin / "claude", FAKE_CLAUDE)
        self.store = self.root / "claude/.claude.json"
        self.settings = self.root / "claude/settings.json"
        self.log = self.root / "claude.log"
        self.env = {**os.environ,
                    "FAKE_CLAUDE_STORE": str(self.store),
                    "FAKE_CLAUDE_LOG": str(self.log),
                    "FAKE_CLAUDE_MODE": "normal"}
        self.store.parent.mkdir(parents=True)

    def register(self, **kwargs):
        kwargs.setdefault("cli", str(self.claude))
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

    def seed(self, mcp_servers, settings=None):
        self.store.write_text(json.dumps({"mcpServers": mcp_servers}))
        if settings is not None:
            self.settings.write_text(json.dumps(settings))

    def test_fresh_registration_applies_timeout_foreground_and_environment(self):
        self.seed({"unrelated": {"type": "stdio", "command": "/usr/bin/other",
                                 "args": ["serve"]}},
                  {"theme": "dark", "env": {"KEEP": "1"}})
        result = self.register()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["state"], "registered")
        self.assertTrue(result["changed"])
        stored = json.loads(self.store.read_text())
        self.assertIn("unrelated", stored["mcpServers"])
        entry = stored["mcpServers"][install_wsl.MCP_SERVER_NAME]
        self.assertEqual(entry["command"], str(Path(sys.executable).resolve()))
        self.assertEqual(entry["args"],
                         [str((self.skill / "scripts/orchestrator.py").resolve()),
                          "mcp"])
        self.assertEqual(entry["timeout"],
                         install_wsl.RECOMMENDED_SERVER_TIMEOUT_MS)
        self.assertEqual(entry["env"]["ABDULLAH_CONFIG"],
                         str(install_wsl.effective_config_path(self.config)))
        host = json.loads(self.settings.read_text())
        self.assertEqual(host["theme"], "dark")
        self.assertEqual(host["env"]["KEEP"], "1")
        self.assertEqual(host["env"]["CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS"], "0")
        self.assertNotIn("mcpServers", host)
        self.assertTrue(Path(result["backup_store"]).exists())
        self.assertTrue(Path(result["backup_settings"]).exists())
        self.assertEqual(_mode(result["backup_store"]), 0o600)
        self.assertEqual(_mode(result["backup_settings"]), 0o600)

        before_store = self.store.read_bytes()
        before_settings = self.settings.read_bytes()
        again = self.register()
        self.assertFalse(again["changed"])
        self.assertEqual(again["state"], "already_registered")
        self.assertEqual(self.store.read_bytes(), before_store)
        self.assertEqual(self.settings.read_bytes(), before_settings)
        self.assertEqual(again["backup_store"], None)
        self.assertGreaterEqual(self.calls("mcp get"), 3)

    def test_already_correct_record_is_a_noop(self):
        entry = install_wsl.supervisor_mcp_entry(
            sys.executable, self.skill, None, self.config)
        required = {"ABDULLAH_CONFIG":
                    str(install_wsl.effective_config_path(self.config))}
        store = install_wsl._claude_store_with_entry({}, entry, required)
        self.store.write_text(json.dumps(store))
        self.settings.write_text(json.dumps(
            {"env": dict(install_wsl.FOREGROUND_ENV)}))
        before_store = self.store.read_bytes()
        result = self.register()
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["changed"])
        self.assertEqual(result["state"], "already_registered")
        self.assertEqual(self.store.read_bytes(), before_store)
        self.assertEqual(self.calls("mcp add"), 0)
        # One initial inspection plus two effective verifications.
        self.assertEqual(self.calls("mcp get"), 3)

    def test_stale_user_entry_is_repaired_with_backup_and_unrelated_preserved(self):
        self.seed({"unrelated": {"type": "stdio", "command": "/usr/bin/other",
                                 "args": ["serve"]},
                   install_wsl.MCP_SERVER_NAME: {
                       "scope": "user", "type": "stdio",
                       "command": "/usr/bin/old-python",
                       "args": ["/old/checkout/orchestrator.py", "mcp"]}},
                  {"theme": "dark"})
        result = self.register()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["state"], "repaired")
        self.assertTrue(result["changed"])
        store = json.loads(self.store.read_text())
        self.assertIn("unrelated", store["mcpServers"])
        entry = store["mcpServers"][install_wsl.MCP_SERVER_NAME]
        self.assertEqual(entry["timeout"],
                         install_wsl.RECOMMENDED_SERVER_TIMEOUT_MS)
        self.assertEqual(json.loads(self.settings.read_text())["theme"], "dark")
        for path in (result["backup_store"], result["backup_settings"]):
            self.assertTrue(path and Path(path).exists())
            self.assertEqual(_mode(path), 0o600)

    def test_other_scope_failed_add_and_unverified_rollback_are_non_successes(self):
        self.seed({
            "unrelated": {"type": "stdio", "command": "/usr/bin/other",
                          "args": ["serve"]},
            install_wsl.MCP_SERVER_NAME: {
                "scope": "project", "type": "stdio",
                "command": str(Path(sys.executable).resolve()),
                "args": [str((self.skill / "scripts/orchestrator.py").resolve()),
                         "mcp"]}})
        original = self.store.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "conflicting"):
            self.register()
        self.assertEqual(self.store.read_bytes(), original)

        self.seed({"unrelated": {"type": "stdio", "command": "/usr/bin/other",
                                 "args": ["serve"]}})
        original = self.store.read_bytes()
        self.env["FAKE_CLAUDE_MODE"] = "add_fail"
        with self.assertRaisesRegex(RuntimeError, "registration failed"):
            self.register()
        self.assertEqual(self.store.read_bytes(), original)

        self.env["FAKE_CLAUDE_MODE"] = "add_unverified"
        with self.assertRaisesRegex(RuntimeError, "rollback"):
            self.register()
        self.assertNotIn(install_wsl.MCP_SERVER_NAME,
                         json.loads(self.store.read_text())["mcpServers"])
        self.assertIn("unrelated",
                      json.loads(self.store.read_text())["mcpServers"])
        self.assertFalse(self.settings.exists())

    def test_missing_cli_and_short_timeout_are_clear_non_successes(self):
        with self.assertRaisesRegex(RuntimeError, "install it"):
            self.register(cli=None, env={**self.env, "PATH": ""})
        self.assertFalse(self.store.exists())
        with self.assertRaisesRegex(ValueError, "insufficient"):
            self.register(timeout_ms=1_000)
        self.assertEqual(self.calls("mcp add"), 0)

    def test_ambient_claude_config_dir_is_honoured(self):
        alt = self.root / "alt-claude"
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(alt)}):
            paths = install_wsl.claude_config_paths()
            result = install_wsl.register_claude(
                cli=str(self.claude), python=sys.executable, skill=self.skill,
                env=self.env, config_path=self.config, timeout_ms=None)
        self.assertEqual(paths["settings"], alt / "settings.json")
        self.assertEqual(paths["mcp_store"], alt / ".claude.json")
        self.assertEqual(result["store_path"], str(alt / ".claude.json"))
        self.assertEqual(result["settings_path"], str(alt / "settings.json"))
        self.assertTrue((alt / ".claude.json").exists())
        self.assertTrue((alt / "settings.json").exists())


class AntigravityInstallerTests(_InstallerCase):
    def setUp(self):
        super().setUp()
        self.settings = self.root / "antigravity/settings.json"

    def write_settings(self, value):
        self.settings.parent.mkdir(parents=True, exist_ok=True)
        self.settings.write_text(json.dumps(value, indent=2))

    def test_selection_requires_explicit_or_deterministic_single_target(self):
        first = self.root / "one/settings.json"
        second = self.root / "two/settings.json"
        first.parent.mkdir()
        second.parent.mkdir()
        first.write_text("{}")
        second.write_text("{}")
        with patch.object(install_wsl, "antigravity_settings_candidates",
                          return_value=[first]):
            self.assertEqual(install_wsl.antigravity_settings_selection()["state"],
                             "single")
        with patch.object(install_wsl, "antigravity_settings_candidates",
                          return_value=[first, second]):
            ambiguous = install_wsl.antigravity_settings_selection()
            self.assertFalse(ambiguous["ok"])
            self.assertEqual(ambiguous["state"], "ambiguous")
            self.assertIn("--antigravity-settings", ambiguous["guidance"])
            explicit = install_wsl.antigravity_settings_selection(str(second))
            self.assertTrue(explicit["ok"])
            self.assertEqual(explicit["path"], str(second))
        with patch.object(install_wsl, "antigravity_settings_candidates",
                          return_value=[self.root / "absent.json"]):
            missing = install_wsl.antigravity_settings_selection()
            self.assertFalse(missing["ok"])
            self.assertEqual(missing["state"], "missing")
            self.assertIn("not guessing", missing["reason"])

    def test_registration_records_environment_and_repairs_stale_entry(self):
        self.write_settings({
            "theme": "dark",
            "mcpServers": {
                "unrelated": {"command": "/usr/bin/other", "args": ["serve"]},
                install_wsl.MCP_SERVER_NAME: {"command": "/usr/bin/old",
                                              "args": ["mcp"]}}})
        result = install_wsl.register_antigravity(
            self.settings, python=sys.executable, skill=self.skill,
            config_path=self.config)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["state"], "repaired")
        backup = Path(result["backup"])
        self.assertEqual(_mode(backup), 0o600)
        stored = json.loads(self.settings.read_text())
        self.assertEqual(stored["theme"], "dark")
        entry = stored["mcpServers"][install_wsl.MCP_SERVER_NAME]
        self.assertEqual(entry["timeout"],
                         install_wsl.RECOMMENDED_SERVER_TIMEOUT_MS)
        self.assertEqual(entry["env"]["ABDULLAH_CONFIG"],
                         str(install_wsl.effective_config_path(self.config)))
        before = self.settings.read_bytes()
        again = install_wsl.register_antigravity(
            self.settings, python=sys.executable, skill=self.skill,
            config_path=self.config)
        self.assertFalse(again["changed"])
        self.assertEqual(again["state"], "already_registered")
        self.assertEqual(self.settings.read_bytes(), before)

    def test_unverifiable_reload_is_a_non_success(self):
        self.write_settings({"mcpServers": {}})
        with patch.object(install_wsl, "_antigravity_entry_problems",
                          return_value=["forced verification failure"]):
            with self.assertRaisesRegex(RuntimeError, "verified twice"):
                install_wsl.register_antigravity(
                    self.settings, python=sys.executable, skill=self.skill,
                    config_path=self.config)

    def test_effective_record_is_reloaded_twice(self):
        self.write_settings({"mcpServers": {}})
        original = install_wsl.inspect_antigravity_settings
        calls = []

        def counting(path):
            calls.append(str(path))
            return original(path)

        with patch.object(install_wsl, "inspect_antigravity_settings",
                          side_effect=counting):
            result = install_wsl.register_antigravity(
                self.settings, python=sys.executable, skill=self.skill,
                config_path=self.config)
        self.assertTrue(result["ok"], result)
        self.assertGreaterEqual(len(calls), 3)


class InstallerBoundaryTests(_InstallerCase):
    """Run the real installer entry point with disposable host paths."""

    def setUp(self):
        super().setUp()
        self.home = self.root / "home"
        self.home.mkdir()
        self.codex_home = self.root / "codex-home"
        self.claude_home = self.root / "claude-home"
        self.abdullah_config = self.root / "abdullah/config.json"
        self.codex = _write_executable(self.bin / "codex", FAKE_CODEX)
        self.claude = _write_executable(self.bin / "claude", FAKE_CLAUDE)
        self.codex_log = self.root / "codex.log"
        self.claude_log = self.root / "claude.log"
        self.env = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "ABDULLAH_CONFIG": str(self.abdullah_config),
            "CODEX_HOME": str(self.codex_home),
            "CLAUDE_CONFIG_DIR": str(self.claude_home),
            "PATH": str(self.bin),
            "PYTHONDONTWRITEBYTECODE": "1",
            "FAKE_CODEX_CONFIG": str(self.codex_home / "config.toml"),
            "FAKE_CODEX_LOG": str(self.codex_log),
            "FAKE_CODEX_MODE": "normal",
            "FAKE_CLAUDE_STORE": str(self.claude_home / ".claude.json"),
            "FAKE_CLAUDE_LOG": str(self.claude_log),
            "FAKE_CLAUDE_MODE": "normal",
        }

    def run_install(self, *args, env=None):
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "install_wsl.py"), *args],
            capture_output=True, text=True, timeout=120,
            env={**self.env, **(env or {})})

    def test_boundary_registers_codex_and_creates_config_at_abdullah_config(self):
        result = self.run_install("--register-codex", "--no-claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.abdullah_config.exists())
        self.assertEqual(_mode(self.abdullah_config), 0o600)
        host = (self.codex_home / "config.toml").read_text()
        self.assertIn("tool_timeout_sec = 18000", host)
        self.assertIn(str(self.abdullah_config), host)
        self.assertIn("Codex host settings:", result.stdout)
        self.assertIn("Watchdog install command", result.stdout)
        self.assertIn("install-watchdog.ps1", result.stdout)

    def test_boundary_writes_a_minimal_watchdog_launcher(self):
        for name in ("opencode", "agy", "docker", "git", "node"):
            _write_executable(self.bin / name,
                              "#!{python}\nraise SystemExit(0)\n")
        result = self.run_install(
            "--no-claude", env={"WSL_DISTRO_NAME": "Ubuntu-Test"})
        self.assertEqual(result.returncode, 0, result.stderr)
        launcher = self.abdullah_config.parent / "watchdog-launch.sh"
        self.assertTrue(launcher.is_file())
        self.assertEqual(_mode(launcher), 0o700)
        text = launcher.read_text()
        path_line = next(line for line in text.splitlines()
                         if line.startswith("export PATH="))
        self.assertIn(str(self.bin), path_line)
        self.assertNotIn("/mnt/c", path_line)
        self.assertIn("export ABDULLAH_CONFIG=", text)
        self.assertIn(str(self.abdullah_config), text)
        self.assertIn("export ABDULLAH_STATE_DIR=", text)
        self.assertIn("exec " + str(Path(sys.executable).resolve()), text)
        self.assertIn("watchdog --interval 600", text)
        self.assertIn("watchdog.log", text)
        self.assertIn('-Distro "Ubuntu-Test"', result.stdout)
        self.assertIn('-LauncherPath "' + str(launcher) + '"', result.stdout)

    def test_boundary_rejects_short_timeout_before_any_registration(self):
        result = self.run_install("--register-codex", "--no-claude",
                                  "--timeout-ms", "1000")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("insufficient", result.stderr + result.stdout)
        self.assertFalse((self.codex_home / "config.toml").exists())

    def test_boundary_missing_cli_exits_nonzero_with_manual_setup(self):
        result = self.run_install("--register-codex", "--no-claude",
                                  env={"PATH": str(self.bin / "empty")})
        self.assertNotEqual(result.returncode, 0)
        combined = result.stderr + result.stdout
        self.assertIn("not found", combined)
        self.assertIn("tool_timeout_sec", combined)
        self.assertFalse((self.codex_home / "config.toml").exists())

    def test_boundary_ambiguous_antigravity_target_is_not_auto_selected(self):
        gemini = self.home / ".gemini/settings.json"
        antigravity = self.home / ".antigravity/settings.json"
        for path in (gemini, antigravity):
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"mcpServers": {}}))
        before = {path: path.read_bytes() for path in (gemini, antigravity)}
        result = self.run_install("--register-antigravity", "--no-claude")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("More than one", result.stderr + result.stdout)
        self.assertIn("--antigravity-settings", result.stderr + result.stdout)
        for path, payload in before.items():
            self.assertEqual(path.read_bytes(), payload)

    def test_boundary_single_and_explicit_antigravity_targets_register(self):
        gemini = self.home / ".gemini/settings.json"
        antigravity = self.home / ".antigravity/settings.json"
        for path in (gemini, antigravity):
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps({"mcpServers": {}}))
        single = self.run_install("--register-antigravity", "--no-claude",
                                  "--antigravity-settings", str(gemini))
        self.assertEqual(single.returncode, 0, single.stderr)
        entry = json.loads(gemini.read_text())["mcpServers"][
            install_wsl.MCP_SERVER_NAME]
        self.assertEqual(entry["timeout"], install_wsl.RECOMMENDED_SERVER_TIMEOUT_MS)
        self.assertIn("ABDULLAH_CONFIG", entry["env"])
        self.assertEqual(json.loads(antigravity.read_text())["mcpServers"], {})

    def test_boundary_registers_claude_store_and_foreground_settings(self):
        result = self.run_install("--register-claude", "--no-claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        store = json.loads((self.claude_home / ".claude.json").read_text())
        entry = store["mcpServers"][install_wsl.MCP_SERVER_NAME]
        self.assertEqual(entry["timeout"],
                         install_wsl.RECOMMENDED_SERVER_TIMEOUT_MS)
        settings = json.loads(
            (self.claude_home / "settings.json").read_text())
        self.assertEqual(
            settings["env"]["CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS"], "0")
        self.assertIn("Claude user MCP store:", result.stdout)


class WatchdogLauncherPathTests(unittest.TestCase):
    """R01/R02: pin the PATH hit, not a symlink target or a base directory."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.nvm_bin = self.root / "nvm" / "bin"
        self.decoy = self.root / "decoy"
        self.bin.mkdir(parents=True)
        self.nvm_bin.mkdir(parents=True)
        self.decoy.mkdir()

        claude_target = self.root / "versions" / "2.1.337"
        claude_target.parent.mkdir(parents=True)
        self._exe(claude_target)
        (self.bin / "claude").symlink_to(claude_target)

        codex_target = (self.root / "nvm" / "lib" / "node_modules" / "@openai"
                        / "codex" / "bin" / "codex.js")
        codex_target.parent.mkdir(parents=True)
        self._exe(codex_target)
        (self.nvm_bin / "codex").symlink_to(
            Path("../lib/node_modules/@openai/codex/bin/codex.js"))

        self._exe(self.nvm_bin / "node")
        self._exe(self.decoy / "node")
        for name in ("opencode", "git"):
            self._exe(self.bin / name)

        self.env = {"PATH": os.pathsep.join([
            str(self.bin), str(self.nvm_bin), str(self.decoy),
            "/usr/bin", "/bin"])}
        self.config = self.root / "config" / "config.json"
        self.state = self.root / "state" / "runs"

    def _exe(self, path):
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)

    def _path_value(self, text):
        line = next(item for item in text.splitlines()
                    if item.startswith("export PATH="))
        return line.split("=", 1)[1].strip("'")

    def test_symlinks_and_user_node_resolve_through_the_generated_path(self):
        launcher = install_wsl.write_watchdog_launcher(
            config_path=self.config, state_dir=self.state, env=self.env)
        text = launcher.read_text()
        path_value = self._path_value(text)
        parts = path_value.split(":")
        self.assertEqual(parts[:2], [str(self.bin), str(self.nvm_bin)])
        self.assertEqual(parts[-3:], ["/usr/local/bin", "/usr/bin", "/bin"])
        self.assertNotIn(str(self.decoy), parts)
        self.assertIn("ABDULLAH_WATCHDOG_EXPECTED_CLIS='opencode claude codex'",
                      text)
        for name in ("opencode", "claude", "codex", "node", "git"):
            with self.subTest(name=name):
                found = install_wsl.shutil.which(name, path=self.env["PATH"])
                generated = install_wsl.shutil.which(name, path=path_value)
                self.assertIsNotNone(generated, name)
                self.assertEqual(os.path.realpath(generated),
                                 os.path.realpath(found), name)

    def test_self_check_warns_on_mismatch_and_still_writes(self):
        launcher = install_wsl.watchdog_launcher_path(self.config)
        real_which = install_wsl.shutil.which

        def mismatched(name, path=None):
            if path is not None and path != self.env["PATH"]:
                return str(self.decoy / name)
            return real_which(name, path=path)

        output = io.StringIO()
        with patch.object(install_wsl.shutil, "which",
                          side_effect=mismatched), redirect_stdout(output):
            written = install_wsl.write_watchdog_launcher(
                config_path=self.config, state_dir=self.state, env=self.env)
        self.assertEqual(written, launcher)
        self.assertTrue(launcher.is_file())
        self.assertIn("watchdog launcher warning:", output.getvalue())
        self.assertIn("claude", output.getvalue())


if __name__ == "__main__":
    unittest.main()
