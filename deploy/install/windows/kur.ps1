# Kelepir Radar installer for Windows (release 1.1, docs/release/CONTRACT-1.1.md section 5).
#
# Double-click kur.cmd next to this file, or run:
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\kur.ps1 [options]
#
# Steps (every step is idempotent; running it again = update):
#   1. find the app root (three folders above this script, or -AppDir);
#   2. find Python 3.12 (py -3.12, python, the usual install folder); if missing, install it with
#      winget after asking (or print the python.org link when winget is not there);
#   3. create .venv if missing, upgrade pip, install requirements.txt and the app itself (-e .);
#   4. create the data folder (KELEPIR_DATA_DIR, else "data_dir" of kelepir-launcher.json, else
#      <app>\data); kelepir-launcher.json in the app root is merged (existing keys kept) and gets
#      "autostart" true/false (and "port" when -Port is given);
#   5. copy the launchers baslat.ps1 / baslat.cmd into the app root;
#   6. desktop shortcut "Kelepir Radar" -> baslat.cmd;
#   7. optional autostart at logon (Task Scheduler task "KelepirRadar", minimized, --no-browser);
#   8. start the app: it opens http://127.0.0.1:<port>/kurulum (the first-run wizard) by itself
#      (port from kelepir-launcher.json, default 8765).
#
# Options:
#   -AppDir <path>   app root (default: three folders above this script)
#   -Yes             non-interactive: yes to installing Python, no autostart unless -Autostart
#   -Autostart       register the autostart task without asking
#   -NoAutostart     do not ask and do not touch the autostart task
#   -NoShortcut      do not create the desktop shortcut
#   -NoStart         do not start the app at the end
#   -Port <n>        panel port, saved to kelepir-launcher.json (default: the file's port, else 8765)
#
# No admin rights needed. Never contacts the listing sites; downloads only Python (winget) and
# the Python packages (pip). Messages are ASCII on purpose (PowerShell 5.1 reads BOM-less scripts
# with the ANSI code page).

param(
    [string]$AppDir = '',
    [switch]$Yes,
    [switch]$Autostart,
    [switch]$NoAutostart,
    [switch]$NoShortcut,
    [switch]$NoStart,
    [int]$Port = 0
)

$ErrorActionPreference = 'Stop'
$TaskName = 'KelepirRadar'
$OldTaskName = 'Kelepir Radar'   # deploy\windows\install-autostart.ps1 (owner's older setup)
$ShortcutName = 'Kelepir Radar.lnk'
$PythonOrgUrl = 'https://www.python.org/downloads/release/python-3120/'

function Write-Step([string]$Message) { Write-Host ''; Write-Host "==> $Message" -ForegroundColor Cyan }
function Write-Info([string]$Message) { Write-Host "    $Message" }
function Write-Warn([string]$Message) { Write-Host "    UYARI: $Message" -ForegroundColor Yellow }
function Stop-Install([string]$Message) {
    Write-Host ''
    Write-Host "HATA: $Message" -ForegroundColor Red
    exit 1
}

function Ask-YesNo([string]$Question, [bool]$Default) {
    # -Yes answers with the default; an unreadable console (no stdin) does too.
    if ($Yes) { return $Default }
    $hint = '(e/h)'
    if ($Default) { $hint = '(E/h)' } else { $hint = '(e/H)' }
    try {
        $answer = Read-Host "$Question $hint"
    } catch {
        return $Default
    }
    if ($null -eq $answer -or $answer.Trim() -eq '') { return $Default }
    $a = $answer.Trim().ToLowerInvariant()
    return ($a -eq 'e' -or $a -eq 'evet' -or $a -eq 'y' -or $a -eq 'yes')
}

function Get-PythonVersion([string]$Exe, [string[]]$PrefixArgs) {
    # Returns "3.12" style text, or $null when the interpreter does not run.
    try {
        # No double quotes in the code: PowerShell 5.1 does not escape them for native programs.
        $out = & $Exe @PrefixArgs -c 'import sys;print(*sys.version_info[:2],sep=chr(46))' 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        return ("$out").Trim()
    } catch {
        return $null
    }
}

function Find-Python312 {
    # Returns @{Exe=...; Args=@(...)} for a Python 3.12 interpreter, or $null.
    $candidates = @()
    $pyLaunchers = @()
    $cmd = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($cmd) { $pyLaunchers += $cmd.Source }
    $pyLaunchers += (Join-Path $env:WINDIR 'py.exe')
    $pyLaunchers += (Join-Path $env:LOCALAPPDATA 'Programs\Python\Launcher\py.exe')
    foreach ($p in $pyLaunchers) {
        if ($p -and (Test-Path $p)) { $candidates += , @{ Exe = $p; Args = @('-3.12') } }
    }
    $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($cmd -and ($cmd.Source -notlike '*\WindowsApps\*')) { $candidates += , @{ Exe = $cmd.Source; Args = @() } }
    # Freshly installed by winget: PATH of this window is not refreshed yet.
    $candidates += , @{ Exe = (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'); Args = @() }
    $candidates += , @{ Exe = (Join-Path $env:ProgramFiles 'Python312\python.exe'); Args = @() }
    foreach ($c in $candidates) {
        if (-not (Test-Path $c.Exe)) { continue }
        if ((Get-PythonVersion $c.Exe $c.Args) -eq '3.12') { return $c }
    }
    return $null
}

function Install-Python312 {
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if (-not $winget) {
        Write-Host ''
        Write-Host 'Python 3.12 bulunamadi ve winget yok.' -ForegroundColor Yellow
        Write-Host "Python 3.12'yi buradan indirip kurun: $PythonOrgUrl"
        Write-Host '(Kurulumda "Add python.exe to PATH" kutusunu isaretleyin), sonra kur.cmd dosyasini tekrar calistirin.'
        exit 1
    }
    if (-not (Ask-YesNo 'Python 3.12 bulunamadi. winget ile simdi kurulsun mu?' $true)) {
        Stop-Install "Python 3.12 gerekli. Elle kurmak icin: $PythonOrgUrl"
    }
    Write-Info 'winget install -e --id Python.Python.3.12 (birkac dakika surebilir)...'
    & $winget.Source install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) {
        Write-Warn "winget kullanici kurulumu basarisiz (kod $LASTEXITCODE); genel kurulum deneniyor..."
        & $winget.Source install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
    }
}

function Read-LauncherConfig([string]$Path) {
    # kelepir-launcher.json: {"data_dir": "...", "port": 8765, "host": "...", "autostart": false};
    # every key optional, UTF-8 (a BOM is tolerated). Returns an ordered hashtable ($null = broken).
    $result = [ordered]@{}
    if (-not (Test-Path -LiteralPath $Path)) { return $result }
    try {
        $raw = [IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8).TrimStart([char]0xFEFF)
        if ($raw.Trim() -eq '') { return $result }
        $obj = $raw | ConvertFrom-Json
        foreach ($p in $obj.PSObject.Properties) { $result[$p.Name] = $p.Value }
        return $result
    } catch {
        Write-Warn "$Path okunamadi: $($_.Exception.Message)"
        return $null
    }
}

function Save-LauncherConfig([string]$Path, $Config) {
    # Atomic write (temp file + move), UTF-8 without BOM; the caller merged the existing keys.
    $json = New-Object PSObject -Property $Config | ConvertTo-Json -Depth 5
    $tmp = "$Path.tmp"
    [IO.File]::WriteAllText($tmp, $json, (New-Object Text.UTF8Encoding($false)))
    Move-Item -LiteralPath $tmp -Destination $Path -Force
}

function Read-LegacyLauncherEnv([string]$Path) {
    # launcher.env of an older script install: KEY=VALUE lines (KELEPIR_DATA_DIR, KELEPIR_PORT; '#'
    # comments). Migrated into kelepir-launcher.json when that file does not exist yet.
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
        Write-Warn "$Path okunamadi: $($_.Exception.Message)"
        return $null
    }
    return $result
}

function Test-PanelUp {
    try {
        Invoke-WebRequest -Uri "http://127.0.0.1:$Port/saglik" -UseBasicParsing -TimeoutSec 3 | Out-Null
        return $true
    } catch {
        return ($null -ne $_.Exception.Response)
    }
}

function Invoke-Checked([string]$Exe, [string[]]$Arguments, [string]$What) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { Stop-Install "$What basarisiz (kod $LASTEXITCODE)." }
}

function Register-Autostart([string]$Launcher, [string]$WorkDir) {
    $powershell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $argLine = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File `"$Launcher`" --no-browser"
    $user = "$env:USERDOMAIN\$env:USERNAME"
    try {
        $action = New-ScheduledTaskAction -Execute $powershell -Argument $argLine -WorkingDirectory $WorkDir
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
        $trigger.Delay = 'PT1M'
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
        $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
        # -Force replaces an existing task of the same name (re-run = update).
        Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
            -Principal $principal -Force `
            -Description "Kelepir Radar: oturum acilinca baslar (http://127.0.0.1:$Port)" | Out-Null
        return $true
    } catch {
        Write-Warn "Register-ScheduledTask calismadi: $($_.Exception.Message). schtasks deneniyor..."
    }
    # PowerShell 5.1 passes inner quotes unescaped, so they are escaped by hand for schtasks /TR.
    $tr = "$powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File \`"$Launcher\`" --no-browser"
    & schtasks.exe /Create /TN $TaskName /SC ONLOGON /DELAY 0001:00 /RL LIMITED /F /TR $tr | Out-Null
    return ($LASTEXITCODE -eq 0)
}

function Test-TaskExists([string]$Name) {
    # schtasks writes "ERROR: ..." to stderr for a missing task; that must not stop the script.
    $ErrorActionPreference = 'Continue'
    try {
        & schtasks.exe /Query /TN $Name 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

# ------------------------------------------------------------------------------------------------
Write-Host 'Kelepir Radar kurulum basliyor' -ForegroundColor Green

# 1. App root ------------------------------------------------------------------------------------
Write-Step 'Uygulama klasoru'
if ($AppDir -eq '') { $AppDir = Join-Path $PSScriptRoot '..\..\..' }
if (-not (Test-Path $AppDir)) { Stop-Install "Klasor yok: $AppDir" }
$AppDir = (Resolve-Path $AppDir).Path
if (-not (Test-Path (Join-Path $AppDir 'requirements.txt')) -or -not (Test-Path (Join-Path $AppDir 'src\kelepir'))) {
    Stop-Install "$AppDir bir Kelepir Radar klasoru degil (requirements.txt ve src\kelepir bulunamadi)."
}
Write-Info $AppDir
Set-Location $AppDir
$venvPython = Join-Path $AppDir '.venv\Scripts\python.exe'

# Launcher config shared with the app, the wizard and Setup.exe (keys are merged, never dropped).
$LauncherJson = Join-Path $AppDir 'kelepir-launcher.json'
$launcherCfg = Read-LauncherConfig $LauncherJson
if ($null -eq $launcherCfg) {
    $backup = "$LauncherJson.bak"
    Copy-Item -LiteralPath $LauncherJson -Destination $backup -Force
    Write-Warn "Bozuk dosya $backup olarak saklandi; yenisi yazilacak."
    $launcherCfg = [ordered]@{}
}
if (-not (Test-Path -LiteralPath $LauncherJson)) {
    # Older install: take data_dir / port from launcher.env (the JSON file is written below).
    $legacy = Read-LegacyLauncherEnv (Join-Path $AppDir 'launcher.env')
    if ($null -ne $legacy -and $legacy.Count -gt 0) {
        foreach ($k in @($legacy.Keys)) { if (-not $launcherCfg.Contains($k)) { $launcherCfg[$k] = $legacy[$k] } }
        Write-Info 'Eski launcher.env bulundu; ayarlari kelepir-launcher.json dosyasina tasiniyor.'
    }
}
if ($Port -gt 0) {
    $launcherCfg['port'] = $Port
} else {
    $Port = 8765
    if ($launcherCfg.Contains('port') -and $launcherCfg['port']) {
        $parsedPort = 0
        if ([int]::TryParse([string]$launcherCfg['port'], [ref]$parsedPort) -and $parsedPort -gt 0 -and $parsedPort -lt 65536) { $Port = $parsedPort }
    }
}

# 2. Python 3.12 ---------------------------------------------------------------------------------
Write-Step 'Python 3.12'
$venvOk = $false
if (Test-Path $venvPython) {
    $v = Get-PythonVersion $venvPython @()
    if ($v -eq '3.12') {
        $venvOk = $true
        Write-Info 'Mevcut .venv Python 3.12 ile calisiyor.'
    } else {
        Stop-Install ".venv var ama Python 3.12 degil (bulunan: '$v'). .venv klasorunu silip kurulumu tekrar calistirin."
    }
}
if (-not $venvOk) {
    $py = Find-Python312
    if (-not $py) {
        Install-Python312
        $py = Find-Python312
        if (-not $py) {
            Stop-Install "Python 3.12 kuruldu ama bulunamadi. Bu pencereyi kapatip kur.cmd'yi tekrar calistirin. Gerekirse: $PythonOrgUrl"
        }
    }
    Write-Info "Bulundu: $($py.Exe) $($py.Args -join ' ')"

    # 3a. venv -----------------------------------------------------------------------------------
    Write-Step 'Sanal ortam (.venv) olusturuluyor'
    Invoke-Checked $py.Exe ($py.Args + @('-m', 'venv', (Join-Path $AppDir '.venv'))) 'venv olusturma'
}

# 3b. Packages -----------------------------------------------------------------------------------
Write-Step 'Paketler kuruluyor / guncelleniyor (ilk seferde birkac dakika surer)'
Invoke-Checked $venvPython @('-m', 'pip', 'install', '--upgrade', 'pip', '--disable-pip-version-check') 'pip guncelleme'
Invoke-Checked $venvPython @('-m', 'pip', 'install', '--disable-pip-version-check', '-r', (Join-Path $AppDir 'requirements.txt')) 'requirements.txt kurulumu'
Invoke-Checked $venvPython @('-m', 'pip', 'install', '--disable-pip-version-check', '--no-deps', '-e', $AppDir) 'uygulama kurulumu (-e .)'

# 4. Data folder ---------------------------------------------------------------------------------
Write-Step 'Veri klasoru'
$DataDir = $env:KELEPIR_DATA_DIR
if (-not $DataDir -and $launcherCfg.Contains('data_dir') -and $launcherCfg['data_dir']) { $DataDir = [string]$launcherCfg['data_dir'] }
if (-not $DataDir) { $DataDir = Join-Path $AppDir 'data' }
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
Write-Info "$DataDir (sihirbazdaki 'Depolama' adiminda degistirebilirsiniz)"

# 5. Launchers -----------------------------------------------------------------------------------
Write-Step 'Baslaticilar (baslat.cmd, baslat.ps1)'
foreach ($name in @('baslat.ps1', 'baslat.cmd')) {
    $src = Join-Path $PSScriptRoot $name
    if (-not (Test-Path $src)) { Stop-Install "Sablon eksik: $src" }
    Copy-Item -Path $src -Destination (Join-Path $AppDir $name) -Force
}
$launcherCmd = Join-Path $AppDir 'baslat.cmd'
$launcherPs1 = Join-Path $AppDir 'baslat.ps1'
Write-Info $launcherCmd

# 6. Desktop shortcut ----------------------------------------------------------------------------
if (-not $NoShortcut) {
    Write-Step 'Masaustu kisayolu'
    try {
        $desktop = [Environment]::GetFolderPath('Desktop')
        $lnkPath = Join-Path $desktop $ShortcutName
        $shell = New-Object -ComObject WScript.Shell
        $lnk = $shell.CreateShortcut($lnkPath)   # opens the existing one when present (idempotent)
        $lnk.TargetPath = $launcherCmd
        $lnk.WorkingDirectory = $AppDir
        $lnk.Description = 'Kelepir Radar panelini baslatir'
        $lnk.Save()
        Write-Info $lnkPath
    } catch {
        Write-Warn "Kisayol olusturulamadi: $($_.Exception.Message)"
    }
}

# 7. Autostart -----------------------------------------------------------------------------------
if (-not $NoAutostart) {
    Write-Step 'Otomatik baslatma'
    $exists = Test-TaskExists $TaskName
    $want = $false
    if ($Autostart) {
        $want = $true
    } elseif ($exists) {
        $want = $true
        Write-Info "'$TaskName' gorevi zaten var; yeni yollarla guncelleniyor (kaldirmak icin kaldir.ps1)."
    } else {
        $want = Ask-YesNo 'Kelepir Radar Windows oturumu acilinca kendiliginden baslasin mi?' $false
    }
    if ($want) {
        if (Register-Autostart $launcherPs1 $AppDir) {
            Write-Info "'$TaskName' gorevi kuruldu: oturum acildiktan 1 dk sonra simge durumunda baslar."
        } else {
            Write-Warn 'Otomatik baslatma kurulamadi; uygulamayi masaustu kisayoluyla baslatabilirsiniz.'
        }
        if (Test-TaskExists $OldTaskName) {
            Write-Warn "Eski '$OldTaskName' gorevi de var. Ikisi birden gerekmez: deploy\windows\uninstall-autostart.ps1 ile kaldirin."
        }
    } else {
        Write-Info 'Atlandi. Sonra acmak icin: kur.cmd -Autostart'
    }
    $launcherCfg['autostart'] = (Test-TaskExists $TaskName)
} elseif (-not $launcherCfg.Contains('autostart')) {
    $launcherCfg['autostart'] = (Test-TaskExists $TaskName)
}
try {
    Save-LauncherConfig $LauncherJson $launcherCfg
    Write-Info "Ayarlar: $LauncherJson"
} catch {
    Write-Warn "$LauncherJson yazilamadi: $($_.Exception.Message)"
}

# 8. Start ---------------------------------------------------------------------------------------
Write-Step 'Bitti'
$hasProfile = Test-Path (Join-Path $DataDir 'profile.yaml')
$url = "http://127.0.0.1:$Port/kurulum"
if ($hasProfile) { $url = "http://127.0.0.1:$Port/" }
if ($NoStart) {
    Write-Info "Baslatmak icin: $launcherCmd (ya da masaustundeki 'Kelepir Radar')"
    Write-Info "Ilk calistirmada kurulum sihirbazi acilir: http://127.0.0.1:$Port/kurulum"
    exit 0
}
if (Test-PanelUp) {
    Write-Info "Kelepir Radar zaten calisiyor; tarayici aciliyor: $url"
    Start-Process $url
} else {
    Write-Info 'Kelepir Radar baslatiliyor; tarayici kendiliginden acilacak.'
    Write-Info "Acilmazsa adres: $url"
    Start-Process -FilePath $launcherCmd -WorkingDirectory $AppDir
}
Write-Host ''
Write-Host 'Kurulum tamamlandi. Sihirbazdaki adimlari izleyin.' -ForegroundColor Green
exit 0
