"""v1.4 B03: Claude model-preference settings warn instead of block."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc

OPERATOR_SETTINGS = {
    "model": "opus",
    "advisorModel": "opus",
    "modelSettings": {"claude-opus-5-5": {"effortLevel": "high"}},
}
PREFERENCE_WARNING = (
    "user Claude settings set model preferences (advisorModel, model, "
    "modelSettings); the dispatched command passes explicit --model/--effort, "
    "so they do not change the route")


class ClaudePreferenceSettingsTests(unittest.TestCase):
    setUp = baseline.ControlTests.setUp

    def setUp(self):  # noqa: F811 - run baseline setup, then fake host CLIs.
        baseline.ControlTests.setUp(self)
        bin_dir = self.root / "preference-bin"
        bin_dir.mkdir()
        fake = bin_dir / "fake-cli.py"
        fake.write_text("#!/usr/bin/env python3\n"
                        "import sys\n"
                        "print('1.18.35' if '--version' in sys.argv else "
                        "'--agent --model --format --auto --session --variant "
                        "--output-schema --output-last-message --json-schema')\n")
        fake.chmod(0o755)
        for name in ("opencode", "codex", "claude"):
            (bin_dir / name).symlink_to(fake)
        env_patch = patch.dict(os.environ, {
            "PATH": str(bin_dir) + ":" + os.environ["PATH"]})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def clean_home(self, name="clean-home"):
        home = self.root / name
        home.mkdir(exist_ok=True)
        return home

    def env_for(self, home, extra=None):
        env = {name: "" for name in orc.CLAUDE_BILLING_ENV}
        env.update({name: "" for name in orc.INERT_CLOUD_ENV})
        env["HOME"] = str(home)
        env.update(extra or {})
        return env

    def preflight(self, project=None, home=None, extra=None):
        home = home or self.clean_home()
        with patch.dict(os.environ, self.env_for(home, extra)):
            return orc.route_preflight(
                "architect", {"provider": "claude", "model": "claude-opus-5-5",
                              "effort": "high", "billing": "subscription"},
                self.cfg, project or self.project, self.state)

    def write_settings(self, path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload))
        return path

    def preference_warnings(self, result):
        return [warning for warning in result["warnings"]
                if "model preferences" in warning]

    def test_user_project_and_local_preferences_warn_without_refusing(self):
        for scope in ("user", "project", "local"):
            with self.subTest(scope=scope):
                home = self.clean_home(f"home-{scope}")
                project = self.root / f"scope-project-{scope}"
                project.mkdir(exist_ok=True)
                if scope == "user":
                    settings_path = home / ".claude" / "settings.json"
                elif scope == "project":
                    settings_path = project / ".claude" / "settings.json"
                else:
                    settings_path = project / ".claude" / "settings.local.json"
                self.write_settings(settings_path, OPERATOR_SETTINGS)
                result = self.preflight(project=project, home=home)
                self.assertTrue(result["ok"], result["reasons"])
                self.assertEqual(result["classification"], "subscription")
                warnings = self.preference_warnings(result)
                self.assertEqual(len(warnings), 1, result["warnings"])
                expected = PREFERENCE_WARNING.replace("user ", f"{scope} ", 1)
                self.assertEqual(warnings[0], expected)
                entries = [entry for entry in result["observed"]["settings"]
                           if entry["scope"] == scope]
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["preference_keys"],
                                 ["advisorModel", "model", "modelSettings"])
                # Values never travel with the warning.
                self.assertNotIn("effortLevel", warnings[0])

    def test_managed_file_and_dropin_model_still_refuse(self):
        home = self.clean_home("managed-home")
        managed = self.root / "managed-policy" / "managed-settings.json"
        self.write_settings(managed, {"model": "claude-haiku"})
        with patch.object(orc, "CLAUDE_MANAGED_SETTINGS_FILES", (managed,)):
            result = self.preflight(home=home)
        self.assertFalse(result["ok"])
        self.assertTrue(any("model" in reason
                            for reason in result["reasons"]), result["reasons"])
        self.assertEqual(self.preference_warnings(result), [])

        dropins = managed.parent / "managed-settings.d"
        dropins.mkdir()
        managed.unlink()
        self.write_settings(dropins / "10-model.json", {"model": "claude-haiku"})
        with patch.object(orc, "CLAUDE_MANAGED_SETTINGS_FILES", (managed,)):
            result = self.preflight(home=home)
        self.assertFalse(result["ok"])
        self.assertTrue(any("model" in reason
                            for reason in result["reasons"]), result["reasons"])
        self.assertIn("10-model.json", " ".join(result["reasons"]))

    def test_other_hazard_keys_still_refuse_in_user_settings(self):
        cases = {
            "fallbackModel": ["claude-haiku-4-5"],
            "apiKeyHelper": "/bin/print-secret",
            "forceLoginMethod": "claudeai",
            "modelOverrides": {"claude-opus-5-5": {"enabled": False}},
            "availableModels": ["claude-haiku-4-5"],
        }
        for key, value in cases.items():
            with self.subTest(key=key):
                home = self.clean_home(f"hazard-{key}")
                self.write_settings(home / ".claude" / "settings.json",
                                    {key: value})
                result = self.preflight(home=home)
                self.assertFalse(result["ok"])
                self.assertTrue(any(key in reason for reason in result["reasons"]),
                                result["reasons"])
                self.assertEqual(self.preference_warnings(result), [])

    def test_mixed_preference_and_hazard_names_only_the_hazard(self):
        home = self.clean_home("mixed-home")
        self.write_settings(home / ".claude" / "settings.json", {
            "model": "opus", "apiKeyHelper": "/bin/print-secret"})
        result = self.preflight(home=home)
        self.assertFalse(result["ok"])
        reasons = " ".join(result["reasons"])
        self.assertIn("apiKeyHelper", reasons)
        self.assertNotIn("model", reasons)
        warnings = self.preference_warnings(result)
        self.assertEqual(len(warnings), 1, result["warnings"])
        self.assertIn("model", warnings[0])
        self.assertNotIn("/bin/print-secret", json.dumps(result))

    def test_call_model_admits_architect_dispatch_with_operator_settings(self):
        home = self.clean_home("dispatch-home")
        self.write_settings(home / ".claude" / "settings.json", OPERATOR_SETTINGS)
        with patch.dict(os.environ, self.env_for(home)), \
                patch.object(orc, "_spawn_guarded", side_effect=OSError("no exec")):
            with self.assertRaises(OSError):
                orc.call_model(self.rundir, self.state, self.cfg, "architect",
                               "plan", "prompt", self.project, host="claude")
        self.assertNotIn("preflight_rejection", self.state)
        self.assertEqual(self.state["failed_jobs"][-1]["status"], "failed")
        self.assertIsNone(self.state["active_job"])

    def test_doctor_reports_warning_and_no_billing_risk(self):
        home = self.clean_home("doctor-home")
        self.write_settings(home / ".claude" / "settings.json", OPERATOR_SETTINGS)

        def probe(argv, **_kwargs):
            if argv[-1] == "--version":
                return subprocess.CompletedProcess(argv, 0, stdout="1.18.35")
            if argv[:3] == ["opencode", "debug", "agent"]:
                role = argv[3].replace("abdullah-", "")
                profile = orc.opencode_profile(role, "v1")
                rules = []
                for permission, setting in profile["permission"].items():
                    for pattern, action in (setting.items() if isinstance(setting, dict)
                                            else [("*", setting)]):
                        rules.append({"permission": permission, "pattern": pattern,
                                      "action": action})
                return subprocess.CompletedProcess(
                    argv, 0, stdout=json.dumps({**profile, "permission": rules}))
            if argv[:3] == ["opencode", "run", "--help"]:
                return subprocess.CompletedProcess(
                    argv, 0, stdout="--agent --model --format --auto --session --variant")
            if argv[:3] == ["codex", "exec", "--help"]:
                return subprocess.CompletedProcess(
                    argv, 0, stdout="--output-schema --output-last-message --model "
                                    "--sandbox --config")
            if argv[-1] == "--help":
                return subprocess.CompletedProcess(
                    argv, 0, stdout="--model --effort (low, medium, high)")
            if argv[:2] == ["opencode", "models"]:
                return subprocess.CompletedProcess(
                    argv, 0, stdout="opencode-go/deepseek-v4.1-flash\n"
                                    + json.dumps({"variants": {"low": {}, "high": {}}}))
            raise AssertionError(f"Unexpected probe {argv}")

        with patch.dict(os.environ, self.env_for(home)), \
                patch.object(orc, "source_snapshot",
                             return_value={"git_head": "a", "changed": {}}), \
                patch.object(orc.shutil, "which", return_value="/usr/bin/tool"), \
                patch.object(orc.subprocess, "run", side_effect=probe):
            checks = orc.doctor(self.project, "claude")
        self.assertEqual(checks["api_billing_risk"], [])
        warnings = checks["billing_preflight"]["architect"]["warnings"]
        self.assertTrue(any("model preferences" in warning for warning in warnings),
                        warnings)
        self.assertIn("model preferences", json.dumps(checks))


if __name__ == "__main__":
    unittest.main()
