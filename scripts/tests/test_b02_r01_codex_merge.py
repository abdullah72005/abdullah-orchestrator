"""Batch-02 R01: Codex registration merges owned keys without data loss.

The installer must limit its edit to the keys it owns, preserve existing tool
policy, extra environment entries and every other server table, and restore the
previous active configuration when reload verification fails.  All host paths and
CLIs here are test-owned temporary values; no real user file is read or written.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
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
    items = record()
    if items:
        print("command: " + " ".join(items))
        raise SystemExit(0)
    print("No MCP server found with name: abdullah-orchestrator")
    raise SystemExit(1)
if args[:2] == ["mcp", "add"]:
    if os.environ.get("FAKE_CODEX_MODE") == "add_fail":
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


def _write_executable(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.replace("{python}", sys.executable))
    path.chmod(0o755)
    return path


def _mode(path):
    return stat.S_IMODE(Path(path).stat().st_mode)


class CodexMergeTests(unittest.TestCase):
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

    def seed(self, text):
        self.codex_config.parent.mkdir(parents=True, exist_ok=True)
        self.codex_config.write_text(text)

    def calls(self, verb):
        if not self.log.exists():
            return 0
        return sum(1 for line in self.log.read_text().splitlines()
                   if line.startswith(verb))

    def test_repair_preserves_tool_policy_extra_env_and_other_servers(self):
        self.seed(
            'model = "keep-me"\n'
            '\n'
            '[mcp_servers.other]\n'
            'command = "/usr/bin/other"\n'
            'tool_timeout_sec = 12\n'
            'env = { "OTHER_TOKEN" = "keep" }\n'
            '\n'
            '[mcp_servers.abdullah-orchestrator]\n'
            'command = "/usr/bin/old-python"\n'
            'args = ["/old/checkout/orchestrator.py", "mcp"]\n'
            'tool_timeout_sec = 300\n'
            'enabled = true\n'
            'startup_timeout_sec = 45\n'
            'enabled_tools = ["read", "write"]\n'
            'env = { "ABDULLAH_CONFIG" = "/old/config.json", "KEEP_ME" = "1" }\n')
        result = self.register()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["state"], "repaired")
        text = self.codex_config.read_text()
        self.assertIn('model = "keep-me"', text)
        self.assertIn("[mcp_servers.other]", text)
        self.assertIn('env = { "OTHER_TOKEN" = "keep" }', text)
        self.assertNotIn("/old/checkout", text)
        self.assertIn("enabled = true", text)
        self.assertIn("startup_timeout_sec = 45", text)
        self.assertIn('enabled_tools = ["read", "write"]', text)
        self.assertIn('"KEEP_ME" = "1"', text)
        self.assertNotIn('"/old/config.json"', text)
        self.assertIn("tool_timeout_sec = 18000", text)
        self.assertEqual(result["required_env"]["ABDULLAH_CONFIG"],
                         str(install_wsl.effective_config_path(self.config)))
        self.assertTrue(Path(result["backup"]).exists())
        self.assertEqual(_mode(result["backup"]), 0o600)
        # The other server's timeout is still its own value.
        other = text.split("[mcp_servers.other]", 1)[1].split(
            "[mcp_servers.abdullah-orchestrator]", 1)[0]
        self.assertIn("tool_timeout_sec = 12", other)

        before = self.codex_config.read_bytes()
        again = self.register()
        self.assertTrue(again["ok"], again)
        self.assertFalse(again["changed"])
        self.assertEqual(again["state"], "already_registered")
        self.assertEqual(self.codex_config.read_bytes(), before)

    def test_env_subtable_and_multiline_args_are_merged_not_replaced(self):
        self.seed(
            '[mcp_servers.abdullah-orchestrator]\n'
            'command = "/usr/bin/old-python"\n'
            'args = [\n'
            '  "/old/checkout/orchestrator.py",\n'
            '  "mcp",\n'
            ']\n'
            'tool_timeout_sec = 300\n'
            'enabled = true\n'
            '\n'
            '[mcp_servers.abdullah-orchestrator.env]\n'
            'ABDULLAH_CONFIG = "/old/config.json"\n'
            'KEEP_ME = "1"\n')
        result = self.register()
        self.assertTrue(result["ok"], result)
        text = self.codex_config.read_text()
        self.assertNotIn("/old/checkout", text)
        self.assertNotIn('"/old/config.json"', text)
        self.assertIn("enabled = true", text)
        self.assertIn("[mcp_servers.abdullah-orchestrator.env]", text)
        env_body = text.split(
            "[mcp_servers.abdullah-orchestrator.env]", 1)[1]
        self.assertIn('KEEP_ME = "1"', env_body)
        self.assertIn("ABDULLAH_CONFIG", env_body)

    def test_failed_reload_restores_prior_bytes_and_keeps_backup(self):
        self.seed(
            '[mcp_servers.abdullah-orchestrator]\n'
            'command = "/usr/bin/old-python"\n'
            'args = ["/old/checkout/orchestrator.py", "mcp"]\n'
            'tool_timeout_sec = 300\n'
            'enabled = true\n'
            'env = { "KEEP_ME" = "1" }\n')
        original = self.codex_config.read_bytes()
        real = install_wsl.codex_entry_problems
        calls = {"count": 0}

        def flaky(record, entry, required):
            calls["count"] += 1
            if calls["count"] <= 2:  # initial inspection + in-memory merge check
                return real(record, entry, required)
            return ["forced verification failure"]

        with patch.object(install_wsl, "codex_entry_problems",
                          side_effect=flaky):
            result = self.register()
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "unverified")
        self.assertTrue(result["rollback"]["restored"], result)
        self.assertIn("restored", result["reason"])
        self.assertEqual(self.codex_config.read_bytes(), original)
        self.assertIsNotNone(result["backup"])
        self.assertTrue(Path(result["backup"]).exists())
        self.assertIn('enabled = true', self.codex_config.read_text())
        self.assertIn('"KEEP_ME" = "1"', self.codex_config.read_text())

    def test_concurrent_edit_is_not_clobbered_by_rollback(self):
        self.seed(
            '[mcp_servers.abdullah-orchestrator]\n'
            'command = "/usr/bin/old-python"\n'
            'args = ["/old/checkout/orchestrator.py", "mcp"]\n'
            'tool_timeout_sec = 300\n')
        real = install_wsl.codex_entry_problems
        calls = {"count": 0}

        def flaky_and_edit(record, entry, required):
            calls["count"] += 1
            if calls["count"] <= 2:
                return real(record, entry, required)
            current = self.codex_config.read_text()
            if "user_added" not in current:
                self.codex_config.write_text(
                    current + '\n[mcp_servers.user_added]\n'
                    'command = "/usr/bin/user"\n')
            return ["forced verification failure"]

        with patch.object(install_wsl, "codex_entry_problems",
                          side_effect=flaky_and_edit):
            result = self.register()
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "unverified")
        self.assertTrue(result["rollback"]["concurrent"], result)
        self.assertFalse(result["rollback"]["restored"])
        text = self.codex_config.read_text()
        self.assertIn("[mcp_servers.user_added]", text)
        self.assertIn('command = "/usr/bin/user"', text)
        self.assertIn("NOT restored", result["reason"])

    def test_failed_write_after_add_removes_the_added_table(self):
        self.assertFalse(self.codex_config.exists())
        with patch.object(install_wsl, "write_codex_server",
                          side_effect=install_wsl.CodexConfigError("forced")):
            result = self.register()
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "unsupported_representation")
        self.assertTrue(result["rollback"]["restored"], result)
        self.assertFalse(self.codex_config.exists())
        self.assertFalse(result["changed"])

    def test_unverifiable_representation_returns_manual_without_claiming_success(self):
        self.seed(
            'mcp_servers.abdullah-orchestrator.command = "/usr/bin/old"\n'
            'mcp_servers.abdullah-orchestrator.args = ["mcp"]\n')
        original = self.codex_config.read_bytes()
        result = self.register()
        self.assertFalse(result["ok"])
        self.assertEqual(result["state"], "unsupported_representation")
        self.assertEqual(self.calls("mcp add"), 0)
        self.assertEqual(self.codex_config.read_bytes(), original)
        self.assertIn("tool_timeout_sec", result["manual_setup"]["section"])
        self.assertIn("manual host table", result["reason"])
        self.assertIn("Keep every other key", " ".join(
            result["manual_setup"]["steps"]))

        self.seed(
            '[mcp_servers.abdullah-orchestrator]\n'
            'command = "/one"\n'
            '[mcp_servers.abdullah-orchestrator]\n'
            'command = "/two"\n')
        duplicate = self.register()
        self.assertFalse(duplicate["ok"])
        self.assertEqual(duplicate["state"], "unsupported_representation")
        self.assertEqual(self.calls("mcp add"), 0)


if __name__ == "__main__":
    unittest.main()
