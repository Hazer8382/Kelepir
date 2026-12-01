# Kelepir Radar launcher of the Windows Setup.exe install (release 1.1).
#
# Lives in the install folder next to python\ (bundled Python 3.12) and src\. Started hidden by
# baslat.vbs (shortcuts, autostart) or with a console by baslat.cmd. It:
#   1. reads kelepir-launcher.json in the install folder: {"data_dir", "port", "host", "autostart"}
#      (shared with kelepir.ops.launcher); KELEPIR_DATA_DIR from the environment wins over data_dir;
#   2. when the app already answers on http://127.0.0.1:<port>/saglik, only opens the browser;
#   3. otherwise runs "python\python.exe -m kelepir panel --host <host> --port <port> --no-browser",
#      waits until it answers and opens http://127.0.0.1:<port>/ (the app sends a fresh install to
#      the first-run wizard /kurulum); restarts it after a crash, 30 s later, at most 5 times in 15 min.
#
# Arguments: --no-browser (autostart), --console (output in this window instead of the log files),
#            --no-popup (no message box on failure; tests).
# Logs: <data_dir>\logs\baslat.log, uygulama.log (stdout), uygulama-hata.log (stderr).
# Messages are ASCII on purpose: PowerShell 5.1 reads BOM-less scripts with the ANSI code page.

$ErrorActionPreference = 'Stop'

$NoBrowser = $false; $Console = $false; $NoPopup = $false
foreach ($a in $args) {
    switch ("$a") {
        '--no-browser' { $NoBrowser = $true }
        '--console' { $Console = $true }
        '--no-popup' { $NoPopup = $true }
    }
}

function Get-LongPath([string]$Path) {
    # Expands 8.3 short components (C:\Users\ABCDEF~1\...) so paths compare with what Windows reports
    # for running processes (always the long form).
    try {
        $full = [IO.Path]::GetFullPath($Path)
        $root = [IO.Path]::GetPathRoot($full)
        $current = $root
        foreach ($part in $full.Substring($root.Length).Split([char]'\')) {
            if (-not $part) { continue }
            $hit = Get-ChildItem -LiteralPath $current -Filter $part -Force -ErrorAction Stop | Select-Object -First 1
            if ($hit) { $current = Join-Path $current $hit.Name } else { $current = Join-Path $current $part }
        }
        return $current
    } catch { return $Path }
}

$AppDir = Get-LongPath $PSScriptRoot
Set-Location $AppDir
$Python = Join-Path $AppDir 'python\python.exe'
$ConfigFile = Join-Path $AppDir 'kelepir-launcher.json'

# ---------------------------------------------------------------- configuration
$Port = 8765
$BindHost = '127.0.0.1'
$CfgDataDir = $null
if (Test-Path $ConfigFile) {
    try {
        $cfg = Get-Content -Raw -Encoding UTF8 $ConfigFile | ConvertFrom-Json
        if ($cfg.port -is [int] -or $cfg.port -is [long]) {
            if ($cfg.port -ge 1 -and $cfg.port -le 65535) { $Port = [int]$cfg.port }
        }
        if ($cfg.host -is [string] -and $cfg.host.Trim()) { $BindHost = $cfg.host.Trim() }
        if ($cfg.data_dir -is [string] -and $cfg.data_dir.Trim()) { $CfgDataDir = $cfg.data_dir.Trim() }
    } catch {
        # A broken file falls back to the defaults (logged below).
        $cfgError = $_.Exception.Message
    }
}
if (-not $env:KELEPIR_DATA_DIR -and $CfgDataDir) { $env:KELEPIR_DATA_DIR = $CfgDataDir }
$env:PYTHONUTF8 = '1'
$env:PYTHONNOUSERSITE = '1'
Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue

$DataDir = $env:KELEPIR_DATA_DIR
if (-not $DataDir) { $DataDir = Join-Path $AppDir 'data' }
if (Test-Path -LiteralPath $DataDir) { $DataDir = Get-LongPath $DataDir }
$LogDir = Join-Path $DataDir 'logs'
$LogFile = Join-Path $LogDir 'baslat.log'
$Url = "http://127.0.0.1:$Port/"

function Write-LauncherLog([string]$Message) {
    $line = '{0:yyyy-MM-dd HH:mm:ss} {1}' -f (Get-Date), $Message
    if ($Console) { Write-Host $line }
    try {
        New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
        Add-Content -Path $LogFile -Value $line -Encoding UTF8
    } catch {
        # Logging must never stop the launcher.
    }
}

function Show-Failure([string]$Message) {
    Write-LauncherLog $Message
    if ($Console -or $NoPopup) { return }
    try {
        (New-Object -ComObject WScript.Shell).Popup("$Message`r`n`r`nKayitlar: $LogDir", 0, 'Kelepir Radar', 16) | Out-Null
    } catch { }
}

function Test-AppUp {
    try {
        Invoke-WebRequest -Uri "http://127.0.0.1:$Port/saglik" -UseBasicParsing -TimeoutSec 3 -MaximumRedirection 0 | Out-Null
        return $true
    } catch {
        # Any HTTP answer (503 degraded, 401/403, a redirect) means the app is there.
        return ($null -ne $_.Exception.Response)
    }
}

function Get-OwnPython {
    # Only the bundled interpreter of THIS install (a development venv or another install is ignored).
    @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -and ($_.ExecutablePath -ieq $Python) })
}

function Open-Browser {
    if ($NoBrowser) { return }
    try { Start-Process $Url } catch { Write-LauncherLog "Tarayici acilamadi: $($_.Exception.Message)" }
}

function Wait-AppUp([int]$Seconds, $Process) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-AppUp) { return $true }
        if ($Process -and $Process.HasExited) { return $false }
        Start-Sleep -Milliseconds 700
    }
    return $false
}

# ---------------------------------------------------------------- start
if ($cfgError) { Write-LauncherLog "kelepir-launcher.json okunamadi, varsayilanlar kullaniliyor: $cfgError" }
if (-not (Test-Path $Python)) {
    Show-Failure "Kelepir Radar'in Python'u bulunamadi: $Python. Kurulumu yeniden calistirin."
    exit 1
}

if (Test-AppUp) {
    Write-LauncherLog "Kelepir Radar zaten calisiyor: $Url"
    Open-Browser
    exit 0
}
if (@(Get-OwnPython).Count -gt 0) {
    Write-LauncherLog 'Kelepir Radar aciliyor (baska bir baslatici calistirdi); bekleniyor...'
    if (Wait-AppUp 90 $null) { Open-Browser; exit 0 }
    Show-Failure "Kelepir Radar calisiyor gorunuyor ama $Url yanit vermiyor."
    exit 1
}

try { $host.UI.RawUI.WindowTitle = 'Kelepir Radar' } catch { }
$pyArgs = @('-m', 'kelepir', 'panel', '--host', $BindHost, '--port', "$Port", '--no-browser')
$MaxRestarts = 5; $WindowMinutes = 15; $DelaySeconds = 30
$crashes = @()
$first = $true

while ($true) {
    Write-LauncherLog "Kelepir Radar baslatiliyor: $Url (veri: $DataDir)"
    if ($Console) {
        $job = Start-Process -FilePath $Python -ArgumentList $pyArgs -WorkingDirectory $AppDir -NoNewWindow -PassThru
    } else {
        New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
        $out = Join-Path $LogDir 'uygulama.log'
        $err = Join-Path $LogDir 'uygulama-hata.log'
        foreach ($f in @($out, $err)) {
            # Keep the previous run's output as *.1 (a failure here must not stop the start).
            try {
                if (Test-Path -LiteralPath $f) { Move-Item -LiteralPath $f -Destination "$f.1" -Force -ErrorAction Stop }
            } catch { }
        }
        $job = Start-Process -FilePath $Python -ArgumentList $pyArgs -WorkingDirectory $AppDir -NoNewWindow -PassThru `
            -RedirectStandardOutput $out -RedirectStandardError $err
    }
    $null = $job.Handle   # keeps the handle so ExitCode is available after the exit

    if ($first) {
        $first = $false
        if (Wait-AppUp 120 $job) {
            Write-LauncherLog "Kelepir Radar hazir: $Url"
            Open-Browser
        } elseif ($job.HasExited) {
            # Exits right away: usually the port is taken or the configuration is broken.
            Show-Failure "Kelepir Radar baslar baslamaz durdu (kod $($job.ExitCode)). Port $Port baska bir program tarafindan kullaniliyor olabilir; ayrintilar uygulama-hata.log dosyasinda."
            exit 1
        }
    }

    $job.WaitForExit()
    $code = $job.ExitCode
    if ($code -eq 0 -or $code -eq 130) {
        Write-LauncherLog "Kelepir Radar durdu (kod $code)."
        exit 0
    }
    $now = Get-Date
    $crashes = @($crashes | Where-Object { $_ -gt $now.AddMinutes(-$WindowMinutes) }) + @($now)
    if ($crashes.Count -gt $MaxRestarts) {
        Show-Failure "Kelepir Radar $WindowMinutes dakikada $($crashes.Count) kez durdu; yeniden baslatma birakildi."
        exit 1
    }
    Write-LauncherLog "Kelepir Radar beklenmedik sekilde durdu (kod $code). $DelaySeconds sn sonra yeniden baslatiliyor ($($crashes.Count)/$MaxRestarts)..."
    Start-Sleep -Seconds $DelaySeconds
    # Uninstalled or being upgraded meanwhile: do not start from a half-replaced folder.
    if (-not (Test-Path -LiteralPath $Python) -or -not (Test-Path -LiteralPath (Join-Path $AppDir 'src\kelepir'))) {
        Write-LauncherLog 'Program dosyalari bulunamadi (kaldirildi ya da guncelleniyor); yeniden baslatilmadi.'
        exit 1
    }
}
