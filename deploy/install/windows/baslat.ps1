# Kelepir Radar launcher for Windows (release 1.1).
#
# kur.ps1 copies this file and baslat.cmd into the app root; the desktop shortcut and the autostart
# task start it from there. It:
#   1. reads the optional kelepir-launcher.json in the app root and exports KELEPIR_DATA_DIR from
#      its "data_dir" unless the variable is already set (the environment wins); "port" (default
#      8765) is used for the /saglik check and the browser URL; an older install's launcher.env
#      (KELEPIR_DATA_DIR / KELEPIR_PORT lines) is read only when that file is missing or unreadable;
#   2. when a panel already answers on http://127.0.0.1:<port>/saglik, only opens the browser;
#   3. otherwise runs ".venv\Scripts\python.exe -m kelepir panel" (the app opens the browser itself,
#      /kurulum on the first run) and restarts it after a crash, 30 s later, at most 5 times in 15 min.
# Exit code 0 (normal stop) or 130 (Ctrl+C) of the app ends the loop.
#
# Arguments: --no-browser (or -NoBrowser) never opens a browser (autostart task).
# Messages are ASCII on purpose: PowerShell 5.1 reads BOM-less scripts with the ANSI code page.

$ErrorActionPreference = 'Stop'

$NoBrowser = $false
foreach ($a in $args) {
    if ("$a" -eq '--no-browser' -or "$a" -eq '-NoBrowser') { $NoBrowser = $true }
}

$Port = 8765
$MaxRestarts = 5
$WindowMinutes = 15
$DelaySeconds = 30

# App root: the folder of this script; the template in deploy\install\windows falls back to the repo root.
$AppDir = $PSScriptRoot
if (-not (Test-Path (Join-Path $AppDir 'src\kelepir'))) {
    $candidate = Join-Path $PSScriptRoot '..\..\..'
    if (Test-Path (Join-Path $candidate 'src\kelepir')) { $AppDir = (Resolve-Path $candidate).Path }
}
Set-Location $AppDir

function Read-LauncherConfig([string]$Path) {
    # kelepir-launcher.json: {"data_dir": "...", "port": 8765, "host": "...", "autostart": false};
    # every key optional, UTF-8 (a BOM is tolerated). A broken file is ignored with a warning.
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    try {
        $raw = [IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
        if ($raw.Trim() -eq '') { return $null }
        return ($raw | ConvertFrom-Json)
    } catch {
        Write-Host "UYARI: $Path okunamadi ($($_.Exception.Message)); varsayilanlar kullaniliyor."
        return $null
    }
}

function Read-LegacyLauncherEnv([string]$Path) {
    # launcher.env of an older script install: KEY=VALUE lines (KELEPIR_DATA_DIR, KELEPIR_PORT; '#'
    # comments). Only a fallback while kelepir-launcher.json is missing or unreadable.
    # Returns an ordered hashtable with data_dir / port, or $null.
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    $result = [ordered]@{}
    try {
        foreach ($line in [IO.File]::ReadAllLines($Path, [Text.Encoding]::UTF8)) {
            $text = $line.TrimStart([char]0xFEFF).Trim()
            if ($text -eq '' -or $text.StartsWith('#') -or -not $text.Contains('=')) { continue }
            $pair = $text.Split([char[]]@('='), 2)
            $key = $pair[0].Trim() -replace '^(set|export)\s+', '' -replace '^\$env:', ''
            $value = $pair[1].Trim().Trim('"').Trim("'")
            if ($value -eq '') { continue }
            switch ($key.ToUpperInvariant()) {
                'KELEPIR_DATA_DIR' { $result['data_dir'] = $value }
                'DATA_DIR' { $result['data_dir'] = $value }
                'KELEPIR_PORT' { $result['port'] = $value }
                'PORT' { $result['port'] = $value }
            }
        }
        if ($result.Contains('port')) {
            $parsed = 0
            if ([int]::TryParse([string]$result['port'], [ref]$parsed) -and $parsed -gt 0 -and $parsed -lt 65536) { $result['port'] = $parsed } else { $result.Remove('port') }
        }
    } catch {
        Write-Host "UYARI: $Path okunamadi ($($_.Exception.Message))."
        return $null
    }
    return $result
}

$launcherCfg = Read-LauncherConfig (Join-Path $AppDir 'kelepir-launcher.json')
if ($null -eq $launcherCfg) {
    # Older install: launcher.env (kur.ps1 migrates it into kelepir-launcher.json on its next run).
    $launcherCfg = Read-LegacyLauncherEnv (Join-Path $AppDir 'launcher.env')
}
if ($null -ne $launcherCfg) {
    if ($launcherCfg.data_dir -and -not $env:KELEPIR_DATA_DIR) { $env:KELEPIR_DATA_DIR = [string]$launcherCfg.data_dir }
    if ($launcherCfg.port) {
        $parsedPort = 0
        if ([int]::TryParse([string]$launcherCfg.port, [ref]$parsedPort) -and $parsedPort -gt 0 -and $parsedPort -lt 65536) { $Port = $parsedPort }
    }
}

$env:PYTHONPATH = Join-Path $AppDir 'src'
$env:PYTHONUTF8 = '1'

$DataDir = $env:KELEPIR_DATA_DIR
if (-not $DataDir) { $DataDir = Join-Path $AppDir 'data' }
$logDir = Join-Path $DataDir 'logs'
$logFile = Join-Path $logDir 'baslat.log'

function Write-LauncherLog([string]$Message) {
    $line = '{0:yyyy-MM-dd HH:mm:ss} {1}' -f (Get-Date), $Message
    Write-Host $line
    try {
        New-Item -ItemType Directory -Force -Path $logDir | Out-Null
        Add-Content -Path $logFile -Value $line -Encoding UTF8
    } catch {
        # Logging must never stop the launcher.
    }
}

function Test-PanelUp {
    try {
        Invoke-WebRequest -Uri "http://127.0.0.1:$Port/saglik" -UseBasicParsing -TimeoutSec 3 | Out-Null
        return $true
    } catch {
        # Any HTTP answer (503 = running but degraded, 401/403) means a panel is already there.
        return ($null -ne $_.Exception.Response)
    }
}

$python = Join-Path $AppDir '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    Write-LauncherLog "Python ortami bulunamadi: $python"
    Write-LauncherLog 'Once kurulumu calistirin: deploy\install\windows\kur.cmd'
    exit 1
}

try { $host.UI.RawUI.WindowTitle = 'Kelepir Radar' } catch { }
$browserArg = @()
if ($NoBrowser) { $browserArg = @('--no-browser') }
$crashes = @()

while ($true) {
    if (Test-PanelUp) {
        Write-LauncherLog "Kelepir Radar zaten calisiyor: http://127.0.0.1:$Port"
        if (-not $NoBrowser) { Start-Process "http://127.0.0.1:$Port/" }
        exit 0
    }
    Write-LauncherLog 'Kelepir Radar baslatiliyor... (durdurmak icin Ctrl+C ya da pencereyi kapatin)'
    & $python -m kelepir panel @browserArg
    $code = $LASTEXITCODE
    if ($code -eq 0 -or $code -eq 130) {
        Write-LauncherLog "Kelepir Radar durdu (kod $code)."
        exit 0
    }
    $now = Get-Date
    $crashes = @($crashes | Where-Object { $_ -gt $now.AddMinutes(-$WindowMinutes) }) + @($now)
    if ($crashes.Count -gt $MaxRestarts) {
        Write-LauncherLog "$WindowMinutes dakikada $($crashes.Count) kez durdu; vazgeciliyor. Kayitlar: $logDir"
        exit 1
    }
    Write-LauncherLog "Kelepir Radar beklenmedik sekilde durdu (kod $code). $DelaySeconds sn sonra yeniden baslatiliyor ($($crashes.Count)/$MaxRestarts)..."
    # Restarts never open another browser tab.
    $browserArg = @('--no-browser')
    Start-Sleep -Seconds $DelaySeconds
}
