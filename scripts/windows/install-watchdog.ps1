#Requires -Version 5.1
<#
.SYNOPSIS
  Register the per-user Abdullah Orchestrator watchdog scheduled task.

.DESCRIPTION
  Creates (or replaces) the task "AbdullahOrchestratorWatchdog" for the current
  user. The task starts at logon and repeats every 10 minutes indefinitely. Its
  action runs the installer-generated launcher through a headless console, which
  keeps a long-running WSL watchdog alive without a visible window. The watchdog
  keeps the WSL VM up so detached per-run owners are not killed by WSL idle
  shutdown, and its state-directory lock makes duplicate starts harmless.

  This script does not modify the WSL installation, the orchestrator config or
  any saved run. It only registers a Windows Task Scheduler entry.

.PARAMETER Distro
  WSL distribution name. Defaults to the default WSL distribution reported by
  `wsl.exe --exec printenv WSL_DISTRO_NAME`.

.PARAMETER LauncherPath
  Absolute Linux path to the installer-generated watchdog-launch.sh. Defaults to
  $HOME/.config/abdullah-orchestrator/watchdog-launch.sh in the default distro.
  Re-run scripts/install_wsl.py after a CLI moves or the checkout changes.

.PARAMETER TaskName
  Scheduled task name. Defaults to AbdullahOrchestratorWatchdog.

.PARAMETER NoHeadless
  Fallback: run wsl.exe directly and accept a visible console window. The
  default uses conhost.exe --headless so no window stays open.

.PARAMETER WhatIf
  Print the exact action, triggers and settings without registering the task.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install-watchdog.ps1 -WhatIf

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install-watchdog.ps1 `
    -Distro Ubuntu -LauncherPath /home/you/.config/abdullah-orchestrator/watchdog-launch.sh
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Distro,
    [string]$LauncherPath,
    [string]$TaskName = "AbdullahOrchestratorWatchdog",
    [switch]$NoHeadless
)

$ErrorActionPreference = "Stop"

function Clear-Nul([string]$Value) {
    if ($null -eq $Value) { return "" }
    return ($Value -replace "`0", "").Trim()
}

if (-not $Distro) {
    $Distro = Clear-Nul (& wsl.exe --exec printenv WSL_DISTRO_NAME 2>$null)
    if (-not $Distro) {
        throw ("Could not determine the default WSL distribution. " +
               "Pass -Distro with the exact distribution name.")
    }
}

if (-not $LauncherPath) {
    $LinuxHome = Clear-Nul (& wsl.exe -d $Distro --exec printenv HOME 2>$null)
    if (-not $LinuxHome) {
        throw ("Could not determine the WSL home directory for distro '$Distro'. " +
               "Pass -LauncherPath with the absolute path to watchdog-launch.sh.")
    }
    $LauncherPath = ($LinuxHome.TrimEnd("/") +
        "/.config/abdullah-orchestrator/watchdog-launch.sh")
}
if (-not $LauncherPath.StartsWith("/")) {
    throw ("LauncherPath must be an absolute Linux path. Run " +
           "scripts/install_wsl.py first or pass -LauncherPath explicitly.")
}

$Wsl = "$env:SystemRoot\System32\wsl.exe"
$WslArgument = "-d `"$Distro`" --exec /bin/sh `"$LauncherPath`""
if ($NoHeadless) {
    $Execute = $Wsl
    $Argument = $WslArgument
    $WindowMode = "visible console (fallback)"
} else {
    $Execute = "$env:SystemRoot\System32\conhost.exe"
    $Argument = "--headless `"$Wsl`" $WslArgument"
    $WindowMode = "headless conhost"
}

$action = New-ScheduledTaskAction -Execute $Execute -Argument $Argument
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 10)
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew
# Hides the task from the Task Scheduler list only; the headless action above is
# what prevents a visible console window.
$settings.Hidden = $true

$description = ("Abdullah Orchestrator watchdog: keeps a WSL supervisor alive " +
                "and restarts dead continuation owners for automatic runs. " +
                "Registered by scripts/windows/install-watchdog.ps1.")

Write-Output "Scheduled task definition:"
Write-Output ("  TaskName : " + $TaskName)
Write-Output ("  Action   : " + $Execute + " " + $Argument)
Write-Output ("  Window   : " + $WindowMode)
Write-Output ("  Triggers : AtLogOn(" + $env:USERNAME + "); repeat every 10 minutes indefinitely")
Write-Output ("  Settings : IgnoreNew; no execution time limit; run on battery; hidden from the task list")
Write-Output ("  Distro   : " + $Distro)
Write-Output ("  Launcher : " + $LauncherPath)

if ($PSCmdlet.ShouldProcess($TaskName, "Register scheduled task")) {
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $action `
        -Trigger @($atLogon, $repeat) `
        -Settings $settings `
        -Description $description `
        -Force | Out-Null
    Write-Output ("Registered scheduled task: " + $TaskName)
}
