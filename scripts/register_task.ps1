<#
Agent'i her sabah calistiracak Windows gorevini kurar.

  .\scripts\register_task.ps1 -Time 08:30
  .\scripts\register_task.ps1 -Python C:\Users\ben\anaconda3\python.exe
  .\scripts\register_task.ps1 -Remove
  Denemek icin -WhatIf ekle: hicbir sey kurulmaz.
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$Time = "08:30",
    [string]$Python = "",
    [string]$TaskName = "ReportWatch",
    [switch]$WeekdaysOnly,
    [switch]$Remove
)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent

if ($Remove) {
    if ($PSCmdlet.ShouldProcess($TaskName, "Gorevi sil")) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    }
    return
}
if (-not $Python) { $Python = (Get-Command python -ErrorAction Stop).Source }
if (-not (Test-Path $Python)) { throw "Python bulunamadi: $Python" }
if (-not (Test-Path "$root\config.yaml")) { Write-Warning "config.yaml henuz yok. Gorev calismadan once olustur." }

$action = New-ScheduledTaskAction -Execute $Python -Argument "-m reportwatch run --open" -WorkingDirectory $root
if ($WeekdaysOnly) {
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $Time
} else {
    $trigger = New-ScheduledTaskTrigger -Daily -At $Time
}
# If the computer was off at that time, the task runs as soon as it is back.
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2)

if ($PSCmdlet.ShouldProcess("$TaskName, $Time, $Python", "Gorevi kur")) {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-Output "Kuruldu: '$TaskName' her gun $Time saatinde calisacak."
}
