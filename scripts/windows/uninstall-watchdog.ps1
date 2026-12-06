#Requires -Version 5.1
<#
.SYNOPSIS
  Remove the per-user Abdullah Orchestrator watchdog scheduled task.

.PARAMETER TaskName
  Scheduled task name. Defaults to AbdullahOrchestratorWatchdog.

.PARAMETER WhatIf
  Show whether the task exists without removing it.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\uninstall-watchdog.ps1 -WhatIf

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\uninstall-watchdog.ps1
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$TaskName = "AbdullahOrchestratorWatchdog"
)

$ErrorActionPreference = "Stop"

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if (-not $task) {
    Write-Output ("Scheduled task not present: " + $TaskName)
    return
}

Write-Output ("Found scheduled task: " + $TaskName)
if ($PSCmdlet.ShouldProcess($TaskName, "Unregister scheduled task")) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output ("Removed scheduled task: " + $TaskName)
}
