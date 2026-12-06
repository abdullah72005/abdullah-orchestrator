"""v1.4 B02 fix R01: Windows watchdog task registration script contract.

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

    def test_install_uses_a_headless_launcher_action(self):
        text = self.install
        self.assertIn("AbdullahOrchestratorWatchdog", text)
        self.assertIn('$Execute = "$env:SystemRoot\\System32\\conhost.exe"', text)
        self.assertIn('--headless `"$Wsl`" $WslArgument', text)
        self.assertIn('$Wsl = "$env:SystemRoot\\System32\\wsl.exe"', text)
        self.assertIn('--exec /bin/sh `"$LauncherPath`"', text)
        self.assertIn("[switch]$NoHeadless", text)
        self.assertIn('$Execute = $Wsl', text)
        self.assertIn("headless conhost", text)
        # LauncherPath replaces OrchestratorPath everywhere.
        self.assertNotIn("OrchestratorPath", text)
        self.assertIn("[string]$LauncherPath", text)

    def test_install_repeats_indefinitely_without_a_max_duration(self):
        text = self.install
        self.assertIn("New-ScheduledTaskTrigger -AtLogOn", text)
        self.assertIn("RepetitionInterval (New-TimeSpan -Minutes 10)", text)
        self.assertNotIn("RepetitionDuration", text)
        self.assertNotIn("[TimeSpan]::MaxValue", text)
        self.assertIn("-MultipleInstances IgnoreNew", text)
        self.assertIn("-ExecutionTimeLimit ([TimeSpan]::Zero)", text)
        self.assertIn("-AllowStartIfOnBatteries", text)
        self.assertIn("$settings.Hidden = $true", text)
        self.assertIn("hidden from the task list", text)

    def test_install_auto_detects_without_embedded_double_quotes_or_nuls(self):
        text = self.install
        self.assertIn("wsl.exe --exec printenv WSL_DISTRO_NAME", text)
        self.assertIn("wsl.exe -d $Distro --exec printenv HOME", text)
        self.assertIn('-replace "`0", ""', text)
        self.assertIn("Pass -Distro", text)
        self.assertIn("Pass -LauncherPath", text)
        self.assertIn("the default WSL distribution", text)
        # Native auto-detection is not based on the unreliable -l -q list.
        self.assertNotIn("wsl.exe -l -q", text)

    def test_uninstall_removes_only_that_task(self):
        self.assertIn("Get-ScheduledTask -TaskName $TaskName", self.uninstall)
        self.assertIn("Unregister-ScheduledTask -TaskName $TaskName "
                      "-Confirm:$false", self.uninstall)
        self.assertIn("SupportsShouldProcess", self.uninstall)


if __name__ == "__main__":
    unittest.main()
