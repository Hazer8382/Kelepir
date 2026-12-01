# Removes the Kelepir Radar autostart task (the app itself and its data are not touched).
param([string]$TaskName = 'Kelepir Radar')

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -eq $task) {
    Write-Host "No task named '$TaskName'."
} else {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed '$TaskName'. A running panel keeps running until you close it or log off."
}
