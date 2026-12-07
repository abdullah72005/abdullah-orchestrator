"""v1.4 B02: dead configuration option and the doctor autoupdate advisory."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import test_orchestrator as baseline

orc = baseline.orc


class CommandPolicyConfigTests(unittest.TestCase):
    def test_legacy_reject_shell_wrappers_still_loads_and_is_ignored(self):
        self.assertNotIn("reject_shell_wrappers", orc.COMMAND_POLICY_DEFAULTS)
        cfg = json.loads((baseline.SRC.parent / "config.example.json").read_text())
        cfg["verification"]["command_policy"]["reject_shell_wrappers"] = False
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            path.write_text(json.dumps(cfg))
            with patch.object(orc, "CONFIG_PATH", path):
                loaded = orc.config()
                settings, _exceptions = orc._command_policy_settings(loaded)
        self.assertNotIn("reject_shell_wrappers", settings)
        # A shell wrapper is still admitted by ordinary policy.
        decision = orc.verification_command_policy(
            ["bash", "-lc", "pytest"], loaded, project=None)
        self.assertTrue(decision["allowed"], decision)


class DoctorAutoupdateAdvisoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.config_home = self.root / "xdg"

    def _doctor(self):
        def run(argv, **_kwargs):
            out = ""
            if "--version" in argv:
                out = "2.4.5" if argv[0] == "opencode" else "0.169.1"
            return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")
        with patch.object(orc, "source_snapshot",
                          return_value={"git_head": "a", "changed": {}}), \
                patch.object(orc.shutil, "which", return_value="/usr/bin/tool"), \
                patch.object(orc.subprocess, "run", side_effect=run), \
                patch.dict(os.environ,
                           {"XDG_CONFIG_HOME": str(self.config_home)}):
            return orc.doctor(self.project)

    def test_advisory_present_when_autoupdate_is_not_disabled(self):
        checks = self._doctor()
        self.assertEqual(checks["autoupdate"]["state"], "not_disabled")
        self.assertIn('"autoupdate": false',
                      checks["autoupdate"]["advisory"])
        # Advisory only: it cannot make doctor refuse.
        self.assertNotIn("autoupdate", json.dumps(
            [reason for reason in checks["api_billing_risk"]]))

    def test_advisory_absent_when_user_config_disables_autoupdate(self):
        config = self.config_home / "opencode" / "opencode.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"autoupdate": False}))
        checks = self._doctor()
        self.assertEqual(checks["autoupdate"]["state"], "disabled")
        self.assertIsNone(checks["autoupdate"]["advisory"])


if __name__ == "__main__":
    unittest.main()
