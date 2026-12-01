# Kelepir Radar uninstaller for Windows (release 1.1).
#
# Removes what kur.ps1 added outside the app folder: the autostart task "KelepirRadar" and the
# desktop shortcut "Kelepir Radar". It never deletes the data folder (database, profile.yaml,
# secrets.yaml) nor the app folder; the last message says how to do that by hand.
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\kaldir.ps1
# Messages are ASCII on purpose (PowerShell 5.1 reads BOM-less scripts with the ANSI code page).

param(
    [string]$AppDir = ''
)

$ErrorActionPreference = 'Continue'
$TaskName = 'KelepirRadar'
$ShortcutName = 'Kelepir Radar.lnk'

if ($AppDir -eq '') { $AppDir = Join-Path $PSScriptRoot '..\..\..' }
if (Test-Path $AppDir) { $AppDir = (Resolve-Path $AppDir).Path }

Write-Host 'Kelepir Radar kaldiriliyor (veriler silinmez)' -ForegroundColor Green

# Autostart task.
$removed = $false
try {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop
    if ($task) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop
        $removed = $true
    }
} catch {
    try {
        & schtasks.exe /Query /TN $TaskName 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) {
            & schtasks.exe /Delete /TN $TaskName /F | Out-Null
            $removed = ($LASTEXITCODE -eq 0)
        }
    } catch { }
}
if ($removed) { Write-Host "    '$TaskName' otomatik baslatma gorevi kaldirildi." } else { Write-Host "    '$TaskName' gorevi yok." }

# Desktop shortcut.
$lnk = Join-Path ([Environment]::GetFolderPath('Desktop')) $ShortcutName
if (Test-Path $lnk) {
    Remove-Item -Path $lnk -Force
    Write-Host "    Kisayol silindi: $lnk"
} else {
    Write-Host '    Masaustu kisayolu yok.'
}

Write-Host ''
Write-Host 'Calisan bir Kelepir Radar penceresi varsa kapatin.'
Write-Host 'Veriler yerinde duruyor. Tamamen silmek icin (geri alinamaz):'
Write-Host "    1. Veri klasoru: kelepir-launcher.json icindeki data_dir, yoksa $AppDir\data"
Write-Host "    2. Uygulama klasoru: $AppDir"
Write-Host 'Gozcu eklentisini Chrome''dan kaldirmak icin: chrome://extensions -> Kelepir -> Kaldir.'
exit 0
