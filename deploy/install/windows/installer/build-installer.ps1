# Builds the Windows Setup.exe of Kelepir Radar (release 1.1) with Inno Setup 6.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\installer\build-installer.ps1
#
# Steps:
#   1. downloads the official Python 3.12 embeddable zip (amd64) from python.org into the build cache
#      and verifies size + the MD5 published on the release page + a pinned SHA-256;
#   2. unpacks it to <stage>\app\python, enables site-packages in python312._pth (+ ..\src on sys.path),
#      bootstraps pip (get-pip.py) and installs requirements.txt (runtime part only, wheels only);
#   3. copies src\, config\ (defaults only), extension\ (without tests\ and tools\), docs\kurulum\,
#      README/LICENSE/DISCLAIMER when present and the launcher files of payload\;
#   4. refuses to continue when anything secret-looking ended up in the stage (secrets.yaml, *.db,
#      profile.yaml, .env, data\);
#   5. compiles .pyc (unchecked-hash: valid whatever the file times after installation);
#   6. compiles KelepirRadar.iss with ISCC into dist\KelepirRadar-Setup-<version>.exe
#      (version from src\kelepir\__init__.py).
#
# Parameters:
#   -Iscc <path>     ISCC.exe (default: PATH, then the per-user and per-machine Inno Setup 6 folders)
#   -KeepPip         keep pip in the bundled Python (default: removed, it is not needed at run time)
#   -SkipCompile     prepare the stage only (no Setup.exe)
#
# Work folders: build\windows-installer\{cache,stage} and dist\ in the repo root (both gitignored).
# Messages are ASCII on purpose: PowerShell 5.1 reads BOM-less scripts with the ANSI code page.

[CmdletBinding()]
param(
    [string]$Iscc = '',
    [switch]$KeepPip,
    [switch]$SkipCompile
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$started = Get-Date

# Official embeddable package. 3.12.10 is the last 3.12 release with Windows binaries (later 3.12.x
# are source-only security releases). MD5 as published on
# https://www.python.org/downloads/release/python-31210/ ; SHA-256 as published in the release's
# python-3.12.10-embed-amd64.zip.spdx.json (python.org/ftp).
$PyVersion = '3.12.10'
$PyUrl = "https://www.python.org/ftp/python/$PyVersion/python-$PyVersion-embed-amd64.zip"
$PySize = 11133606
$PyMd5 = 'fe8ef205f2e9c3ba44d0cf9954e1abd3'
$PySha256Pinned = '4ACBED6DD1C744B0376E3B1CF57CE906F9DC9E95E68824584C8099A63025A3C3'
$GetPipUrl = 'https://bootstrap.pypa.io/get-pip.py'

$InstallerDir = $PSScriptRoot
$Repo = (Resolve-Path (Join-Path $InstallerDir '..\..\..\..')).Path
$Work = Join-Path $Repo 'build\windows-installer'
$Cache = Join-Path $Work 'cache'
$Stage = Join-Path $Work 'stage'
$App = Join-Path $Stage 'app'
$PyDir = Join-Path $App 'python'
$Dist = Join-Path $Repo 'dist'

function Write-Step([string]$Message) { Write-Host ('[{0:HH:mm:ss}] {1}' -f (Get-Date), $Message) }

function Invoke-Native([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Komut basarisiz (kod $LASTEXITCODE): $Exe $($Arguments -join ' ')" }
}

function Get-FileHashHex([string]$Path, [string]$Algorithm) {
    return (Get-FileHash -Path $Path -Algorithm $Algorithm).Hash.ToUpperInvariant()
}

# ---------------------------------------------------------------- version + tools
$initText = Get-Content -Raw -Encoding UTF8 (Join-Path $Repo 'src\kelepir\__init__.py')
if ($initText -notmatch '__version__\s*=\s*"([0-9][0-9A-Za-z\.\-\+]*)"') { throw 'src\kelepir\__init__.py: __version__ bulunamadi' }
$Version = $Matches[1]
Write-Step "Kelepir Radar $Version - Windows kurulum dosyasi hazirlaniyor"

if (-not $SkipCompile) {
    if (-not $Iscc) {
        $cmd = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($cmd) { $Iscc = $cmd.Source }
    }
    if (-not $Iscc) {
        foreach ($candidate in @(
                (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
                (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
                (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'))) {
            if ($candidate -and (Test-Path $candidate)) { $Iscc = $candidate; break }
        }
    }
    if (-not $Iscc -or -not (Test-Path $Iscc)) {
        throw 'ISCC.exe bulunamadi. Kurun: winget install --id JRSoftware.InnoSetup -e'
    }
}

New-Item -ItemType Directory -Force -Path $Cache, $Dist | Out-Null

# ---------------------------------------------------------------- 1. Python embeddable
$pyZip = Join-Path $Cache "python-$PyVersion-embed-amd64.zip"
function Test-PythonZip([string]$Path) {
    if (-not (Test-Path $Path)) { return $false }
    if ((Get-Item $Path).Length -ne $PySize) { Write-Step "Boyut uyusmuyor: $Path"; return $false }
    if ((Get-FileHashHex $Path 'MD5') -ne $PyMd5.ToUpperInvariant()) { Write-Step "MD5 uyusmuyor: $Path"; return $false }
    if ($PySha256Pinned -and (Get-FileHashHex $Path 'SHA256') -ne $PySha256Pinned) { Write-Step "SHA-256 uyusmuyor: $Path"; return $false }
    return $true
}
if (-not (Test-PythonZip $pyZip)) {
    Write-Step "Indiriliyor: $PyUrl"
    Remove-Item -Force -ErrorAction SilentlyContinue $pyZip
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -UseBasicParsing -Uri $PyUrl -OutFile $pyZip
    if (-not (Test-PythonZip $pyZip)) {
        Remove-Item -Force -ErrorAction SilentlyContinue $pyZip
        throw 'Python paketi dogrulanamadi (boyut/MD5/SHA-256); indirilen dosya silindi.'
    }
}
Write-Step "Python $PyVersion paketi dogrulandi (boyut, MD5, SHA-256)."

$getPip = Join-Path $Cache 'get-pip.py'
if (-not (Test-Path $getPip) -or (Get-Item $getPip).Length -lt 100000) {
    Write-Step "Indiriliyor: $GetPipUrl"
    Invoke-WebRequest -UseBasicParsing -Uri $GetPipUrl -OutFile $getPip
}

# ---------------------------------------------------------------- 2. stage + python
if (Test-Path $Stage) { Remove-Item -Recurse -Force $Stage }
New-Item -ItemType Directory -Force -Path $PyDir | Out-Null
Expand-Archive -Path $pyZip -DestinationPath $PyDir
$python = Join-Path $PyDir 'python.exe'

# python312._pth: stdlib zip, the python folder, the app sources, and "import site" (site-packages).
$pth = Get-ChildItem -Path $PyDir -Filter 'python3*._pth' | Select-Object -First 1
if (-not $pth) { throw '._pth dosyasi bulunamadi' }
$pthLines = @(
    ($pth.BaseName + '.zip'),
    '.',
    '..\src',
    '',
    '# site-packages (Lib\site-packages) is enabled for the bundled dependencies',
    'import site'
)
[IO.File]::WriteAllLines($pth.FullName, $pthLines, (New-Object Text.UTF8Encoding($false)))

# Isolated from any Python of the build machine.
$env:PYTHONNOUSERSITE = '1'
Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue
$env:PIP_DISABLE_PIP_VERSION_CHECK = '1'

Write-Step 'pip kuruluyor (get-pip.py)...'
Invoke-Native $python @($getPip, '--no-warn-script-location', '--no-setuptools', '--no-wheel')

# Runtime requirements only: everything up to the "# tests" section, without pytest*.
$reqOut = New-Object Collections.Generic.List[string]
foreach ($line in (Get-Content -Encoding UTF8 (Join-Path $Repo 'requirements.txt'))) {
    if ($line -match '^\s*#\s*tests\b') { break }
    if ($line -match '^\s*pytest') { continue }
    $reqOut.Add($line)
}
$reqFile = Join-Path $Work 'requirements-runtime.txt'
[IO.File]::WriteAllLines($reqFile, $reqOut, (New-Object Text.UTF8Encoding($false)))

Write-Step 'Bagimliliklar kuruluyor (yalniz hazir paketler / wheel)...'
Invoke-Native $python @('-m', 'pip', 'install', '--only-binary=:all:', '--no-warn-script-location', '--prefer-binary', '-r', $reqFile)
Invoke-Native $python @('-m', 'pip', 'check')

if (-not $KeepPip) {
    Write-Step 'pip paketten cikariliyor (calisma icin gerekmez)...'
    Invoke-Native $python @('-m', 'pip', 'uninstall', '-y', '-q', 'pip')
    $scripts = Join-Path $PyDir 'Scripts'
    if (Test-Path $scripts) { Remove-Item -Recurse -Force $scripts }
}

# ---------------------------------------------------------------- 3. app files
function Copy-Tree([string]$From, [string]$To, [string[]]$ExcludeDirs = @(), [string[]]$ExcludeFiles = @()) {
    $xd = @('__pycache__', '.pytest_cache', '.ruff_cache', '.mypy_cache') + $ExcludeDirs
    $xf = @('*.pyc', '*.pyo') + $ExcludeFiles
    $arguments = @($From, $To, '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NP', '/XD') + $xd + @('/XF') + $xf
    & robocopy.exe @arguments | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy basarisiz ($LASTEXITCODE): $From" }
    $global:LASTEXITCODE = 0
}

Write-Step 'Uygulama dosyalari kopyalaniyor...'
Copy-Tree (Join-Path $Repo 'src') (Join-Path $App 'src') -ExcludeDirs @('*.egg-info')
# config: shipped defaults only; a real secrets.yaml or local overrides never go into the installer.
Copy-Tree (Join-Path $Repo 'config') (Join-Path $App 'config') -ExcludeFiles @('secrets.yaml', '*.local.yaml', '*.db', '*.bak', 'profile.yaml')
Copy-Tree (Join-Path $Repo 'extension') (Join-Path $App 'extension') -ExcludeDirs @('tests', 'tools', 'node_modules')
Copy-Tree (Join-Path $Repo 'docs\kurulum') (Join-Path $App 'docs\kurulum')
foreach ($name in @('README.md', 'LICENSE', 'LICENSE.md', 'LICENSE.txt', 'DISCLAIMER.md', 'DISCLAIMER.txt')) {
    $src = Join-Path $Repo $name
    if (Test-Path $src) { Copy-Item $src (Join-Path $App $name) }
}
Copy-Tree (Join-Path $InstallerDir 'payload') $App
# How-to note next to the extension files (the Start-menu link opens this folder).
Move-Item -Force (Join-Path $App 'EKLENTIYI-YUKLE.txt') (Join-Path $App 'extension\EKLENTIYI-YUKLE.txt')

# Program icon from the extension icons (Pillow is now in the bundled Python).
$ico = Join-Path $App 'kelepir.ico'
$png = Join-Path $Repo 'extension\icons\icon128.png'
Invoke-Native $python @('-I', '-c', "import sys; from PIL import Image; Image.open(sys.argv[1]).convert('RGBA').save(sys.argv[2], sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128)])", $png, $ico)

# ---------------------------------------------------------------- 4. never bundle secrets or data
$forbidden = Get-ChildItem -Path $App -Recurse -Force | Where-Object {
    ($_.Name -in @('secrets.yaml', 'profile.yaml', '.env', 'launcher.env', 'kelepir-launcher.json', 'settings_override.yaml')) -or
    ($_.Extension -in @('.db', '.sqlite', '.db-wal', '.db-shm')) -or
    ($_.PSIsContainer -and $_.Name -eq 'data' -and $_.Parent.FullName -eq $App)
}
if ($forbidden) {
    $forbidden | ForEach-Object { Write-Host "  YASAK: $($_.FullName)" }
    throw 'Pakette gizli bilgi / veri olabilecek dosyalar var; derleme durduruldu.'
}

# ---------------------------------------------------------------- 5. MSVC runtime check
# The embeddable package ships vcruntime140.dll and vcruntime140_1.dll. C++ extensions may also need
# msvcp140*.dll / concrt140.dll: copy them app-locally from System32 (VC++ redistributable DLLs)
# when a module references one that is neither in the python folder nor next to the module.
$crtPattern = '(?i)\b(msvcp140(_1|_2|_atomic_wait|_codecvt_ids)?|vcruntime140(_1)?|concrt140|vcomp140)\.dll'
$needed = @{}
foreach ($bin in Get-ChildItem -Path $PyDir -Recurse -Include '*.pyd', '*.dll' -File) {
    $text = [Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes($bin.FullName))
    foreach ($m in [regex]::Matches($text, $crtPattern)) {
        $dll = $m.Value.ToLowerInvariant()
        if ($dll -eq $bin.Name.ToLowerInvariant()) { continue }
        if (Test-Path (Join-Path $bin.DirectoryName $dll)) { continue }
        if (Test-Path (Join-Path $PyDir $dll)) { continue }
        $needed[$dll] = $bin.FullName.Substring($PyDir.Length + 1)
    }
}
foreach ($dll in $needed.Keys) {
    $sys = Join-Path $env:SystemRoot "System32\$dll"
    if (Test-Path $sys) {
        Copy-Item $sys (Join-Path $PyDir $dll)
        Write-Step "MSVC calisma zamani eklendi: $dll (gereken: $($needed[$dll]))"
    } else {
        Write-Warning "$dll gerekli ($($needed[$dll])) ama System32'de yok: Visual C++ Redistributable kurulu olmali."
    }
}

# ---------------------------------------------------------------- 6. bytecode
Write-Step '.pyc derleniyor...'
Invoke-Native $python @('-m', 'compileall', '-q', '-j', '0', '--invalidation-mode', 'unchecked-hash',
    (Join-Path $App 'src'), (Join-Path $PyDir 'Lib\site-packages'))

# Smoke test of the stage: the app package and its heavy dependencies import with the bundled Python.
Write-Step 'Paket ici ice aktarma denemesi...'
# (No double quotes inside -c: PowerShell 5.1 drops them when passing arguments to native programs.)
Invoke-Native $python @('-I', '-W', 'ignore', '-c', "import kelepir, kelepir.cli, kelepir.ui.app, fastapi, uvicorn, pydantic, pymupdf, PIL, rapidfuzz, openpyxl, aiosqlite, sqlite3, ssl, anthropic, openai, google.genai; print('ok', kelepir.__version__)")

$stageSize = (Get-ChildItem -Path $App -Recurse -File | Measure-Object -Property Length -Sum).Sum
Write-Step ('Hazirlik tamam: {0:N0} MB, {1} dosya' -f ($stageSize / 1MB), (Get-ChildItem -Path $App -Recurse -File).Count)

if ($SkipCompile) { Write-Step "Derleme atlandi (-SkipCompile). Klasor: $App"; return }

# ---------------------------------------------------------------- 7. ISCC
# The .iss holds Turkish text: Inno Setup reads it as UTF-8 only with a BOM, so a BOM copy is compiled.
$issSource = Join-Path $InstallerDir 'KelepirRadar.iss'
$iss = Join-Path $Stage 'KelepirRadar.iss'
$issText = [IO.File]::ReadAllText($issSource, [Text.Encoding]::UTF8)
[IO.File]::WriteAllText($iss, $issText, (New-Object Text.UTF8Encoding($true)))

Write-Step "ISCC: $Iscc"
Invoke-Native $Iscc @('/Q', "/DAppVersion=$Version", "/DStageDir=$Stage", "/DOutputDir=$Dist", $iss)

$setup = Join-Path $Dist "KelepirRadar-Setup-$Version.exe"
if (-not (Test-Path $setup)) { throw "Cikti bulunamadi: $setup" }
$elapsed = (Get-Date) - $started
Write-Step ('Hazir: {0} ({1:N1} MB), sure {2:mm\:ss}' -f $setup, ((Get-Item $setup).Length / 1MB), $elapsed)
Write-Step ('SHA-256: {0}' -f (Get-FileHashHex $setup 'SHA256'))
