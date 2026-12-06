#Requires -Version 5.1
<#
.SYNOPSIS
  Register the per-user Abdullah Orchestrator watchdog scheduled task.

.DESCRIPTION
  Creates (or replaces) the task "AbdullahOrchestratorWatchdog" for the current
  user. The task starts at logon and repeats every 10 minutes indefinitely. Its
  action keeps a long-running WSL watchdog alive, which in turn keeps the WSL VM
  up so detached per-run owners are not killed by WSL idle shutdown. The
  watchdog's state-directory lock makes duplicate starts harmless.

  This script does not modify the WSL installation, the orchestrator config or
  any saved run. It only registers a Windows Task Scheduler entry.

.PARAMETER Distro
  WSL distribution name. Defaults to the first registered WSL distribution.

.PARAMETER OrchestratorPath
  Absolute Linux path to the installed orchestrator.py inside WSL. Defaults to
  the installer's discovery link:
  $HOME/.agents/skills/abdullah-orchestrator/scripts/orchestrator.py

.PARAMETER TaskName
  Scheduled task name. Defaults to AbdullahOrchestratorWatchdog.

.PARAMETER WhatIf
  Print the exact action, triggers and settings without registering the task.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install-watchdog.ps1 -WhatIf

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install-watchdog.ps1
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Distro,
    [string]$OrchestratorPath,
    [string]$TaskName = "AbdullahOrchestratorWatchdog"
)

$ErrorActionPreference = "Stop"

if (-not $Distro) {
    $Distro = (& wsl.exe -l -q 2>$null |
        Where-Object { $_.Trim() } |
        Select-Object -First 1)
    if ($Distro) { $Distro = $Distro.Trim() }
}
if (-not $Distro) {
    throw "No WSL distribution was found. Pass -Distro explicitly."
}

if (-not $OrchestratorPath) {
    $OrchestratorPath = (& wsl.exe -d $Distro -- sh -lc `
        'printf %s "$HOME/.agents/skills/abdullah-orchestrator/scripts/orchestrator.py"' 2>$null)
    if ($OrchestratorPath) { $OrchestratorPath = $OrchestratorPath.Trim() }
    if (-not $OrchestratorPath) { $OrchestratorPath = "" }
}
if (-not $OrchestratorPath.StartsWith("/")) {
    throw ("OrchestratorPath must be an absolute Linux path. " +
           "Run scripts/install_wsl.py first or pass -OrchestratorPath " +
           "'/home/<user>/.agents/skills/abdullah-orchestrator/scripts/orchestrator.py'.")
}

$argument = "-d `"$Distro`" -- python3 `"$OrchestratorPath`" watchdog --interval 600"

$action = New-ScheduledTaskAction -Execute "wsl.exe" -Argument $argument
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$repeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes 10) `
    -RepetitionDuration ([TimeSpan]::MaxValue)
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew
$settings.Hidden = $true

$description = ("Abdullah Orchestrator watchdog: keeps a WSL supervisor alive " +
                "and restarts dead continuation owners for automatic runs. " +
                "Registered by scripts/windows/install-watchdog.ps1.")

Write-Output "Scheduled task definition:"
Write-Output ("  TaskName : " + $TaskName)
Write-Output ("  Action   : wsl.exe " + $argument)
Write-Output ("  Triggers : AtLogOn(" + $env:USERNAME + "); repeat every 10 minutes indefinitely")
Write-Output ("  Settings : IgnoreNew; no execution time limit; run on battery; hidden")
Write-Output ("  Distro   : " + $Distro)
Write-Output ("  Script   : " + $OrchestratorPath)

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
