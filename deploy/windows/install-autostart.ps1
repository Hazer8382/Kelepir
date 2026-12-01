# Registers a per-user Scheduled Task that starts Kelepir Radar 1 minute after logon
# (minimized window, restarts after crashes via kelepir-run.ps1). No admin rights needed
# on a normal Windows setup. Remove with uninstall-autostart.ps1.
param(
    [string]$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path,
    [string]$TaskName = 'Kelepir Radar'
)

$ErrorActionPreference = 'Stop'
$powershell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
$script = Join-Path $Repo 'deploy\windows\kelepir-run.ps1'
$user = "$env:USERDOMAIN\$env:USERNAME"

$action = New-ScheduledTaskAction -Execute $powershell `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File `"$script`"" `
    -WorkingDirectory $Repo
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$trigger.Delay = 'PT1M'
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Force `
    -Description 'Kelepir Radar: local used-car deal monitor (panel http://127.0.0.1:8765)' | Out-Null

Write-Host "Installed '$TaskName': starts 1 minute after you log on."
Write-Host "Start now:  Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "Remove:     .\deploy\windows\uninstall-autostart.ps1"
