"""v1.4 B02: Windows watchdog task registration script contract.

No PowerShell or real Task Scheduler is required: the generated definition is
read from the checked-in script, which is what the Windows operator runs.
"""
from __future__ import annotations

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
WINDOWS = ROOT / "scripts" / "windows"


class WatchdogWindowsScriptTests(unittest.TestCase):
    def setUp(self):
        self.install = (WINDOWS / "install-watchdog.ps1").read_text(
            encoding="utf-8")
        self.uninstall = (WINDOWS / "uninstall-watchdog.ps1").read_text(
            encoding="utf-8")

    def test_install_registers_the_specified_task(self):
        text = self.install
        self.assertIn("AbdullahOrchestratorWatchdog", text)
        self.assertIn("New-ScheduledTaskAction -Execute \"wsl.exe\"", text)
        self.assertIn('watchdog --interval 600', text)
        self.assertIn("New-ScheduledTaskTrigger -AtLogOn", text)
        self.assertIn("RepetitionInterval (New-TimeSpan -Minutes 10)", text)
        self.assertIn("RepetitionDuration ([TimeSpan]::MaxValue)", text)
        self.assertIn("-MultipleInstances IgnoreNew", text)
        self.assertIn("-ExecutionTimeLimit ([TimeSpan]::Zero)", text)
        self.assertIn("-AllowStartIfOnBatteries", text)
        self.assertIn("$settings.Hidden = $true", text)
        # Defaults come from the default WSL distro and the installer's link.
        self.assertIn("wsl.exe -l -q", text)
        self.assertIn(".agents/skills/abdullah-orchestrator/scripts/"
                      "orchestrator.py", text)

    def test_uninstall_removes_only_that_task(self):
        self.assertIn("Get-ScheduledTask -TaskName $TaskName", self.uninstall)
        self.assertIn("Unregister-ScheduledTask -TaskName $TaskName "
                      "-Confirm:$false", self.uninstall)
        self.assertIn("SupportsShouldProcess", self.uninstall)


if __name__ == "__main__":
    unittest.main()
