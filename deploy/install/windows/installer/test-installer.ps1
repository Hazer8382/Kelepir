# End-to-end test of the built Setup.exe (silent install -> start -> HTTP check -> stop -> upgrade ->
# uninstall -> cleanup checks). Uses a temporary install folder, a temporary data folder and a free
# non-default port, so a running Kelepir Radar (port 8765) or a real install is not touched.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install\windows\installer\test-installer.ps1 [-Setup <exe>] [-KeepTemp]
#
# Exit code 0 = all checks passed. Messages are ASCII (PowerShell 5.1, BOM-less file).

[CmdletBinding()]
param(
    [string]$Setup = '',
    [switch]$KeepTemp
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..\..')).Path
if (-not $Setup) {
    $Setup = (Get-ChildItem (Join-Path $Repo 'dist') -Filter 'KelepirRadar-Setup-*.exe' | Sort-Object LastWriteTime -Descending | Select-Object -First 1).FullName
}
if (-not $Setup -or -not (Test-Path $Setup)) { throw 'Setup.exe bulunamadi; once build-installer.ps1 calistirin.' }

$Tmp = Join-Path $env:TEMP ('kelepir-setup-test-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$AppDir = Join-Path $Tmp 'Kelepir Radar App'      # a space on purpose (quoting)
$DataDir = Join-Path $Tmp 'veri KelepirRadar'
New-Item -ItemType Directory -Force -Path $Tmp | Out-Null

$listener = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
$listener.Start(); $Port = $listener.LocalEndpoint.Port; $listener.Stop()
if ($Port -eq 8765) { $Port = 18765 }

$RunKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
$StartMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Kelepir Radar'
$failures = New-Object Collections.Generic.List[string]
$times = [ordered]@{}

function Write-Step([string]$Message) { Write-Host ('[{0:HH:mm:ss}] {1}' -f (Get-Date), $Message) }
function Test-Check([string]$Name, [bool]$Ok, [string]$Detail = '') {
    if ($Ok) { Write-Host "  OK   $Name" } else { Write-Host "  FAIL $Name $Detail"; $failures.Add($Name) }
}
function Get-AppPython {
    # Windows reports the long path; $Tmp may be an 8.3 short path, so match the unique folder name.
    $leaf = Split-Path $Tmp -Leaf
    @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.Contains("\$leaf\") -and $_.ExecutablePath.EndsWith('\python\python.exe') })
}
function Invoke-Setup([string[]]$Arguments) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    # WaitForExit, not -Wait: PowerShell 5.1 -Wait also waits for every descendant process.
    $p = Start-Process -FilePath $Setup -ArgumentList $Arguments -PassThru
    $p.WaitForExit()
    $sw.Stop()
    return @($p.ExitCode, $sw.Elapsed.TotalSeconds)
}
function Read-LauncherJson { Get-Content -Raw -Encoding UTF8 (Join-Path $AppDir 'kelepir-launcher.json') | ConvertFrom-Json }
function Wait-Http([int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try { return Invoke-WebRequest -Uri "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 5 } catch { Start-Sleep -Milliseconds 800 }
    }
    return $null
}

Write-Step "Setup: $Setup ($([math]::Round((Get-Item $Setup).Length / 1MB, 1)) MB)"
Write-Step "Gecici klasor: $Tmp, port $Port"

try {
    # ------------------------------------------------------------ 1. silent install
    Write-Step '1. Sessiz kurulum'
    $r = Invoke-Setup @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/DIR=`"$AppDir`"", "/DATADIR=`"$DataDir`"",
        "/PORT=$Port", '/TASKS="startmenu,autostart"', "/LOG=`"$Tmp\setup.log`"")
    $times['install_s'] = [math]::Round($r[1], 1)
    Test-Check 'setup exit code 0' ($r[0] -eq 0) "(kod $($r[0]))"
    Test-Check 'python.exe installed' (Test-Path (Join-Path $AppDir 'python\python.exe'))
    Test-Check 'src installed' (Test-Path (Join-Path $AppDir 'src\kelepir\__init__.py'))
    Test-Check 'extension installed without tests/tools' ((Test-Path (Join-Path $AppDir 'extension\manifest.json')) -and -not (Test-Path (Join-Path $AppDir 'extension\tests')) -and -not (Test-Path (Join-Path $AppDir 'extension\tools')))
    Test-Check 'data folder created' (Test-Path $DataDir)
    $cfg = Read-LauncherJson
    Test-Check 'kelepir-launcher.json data_dir' ($cfg.data_dir -eq $DataDir) "($($cfg.data_dir))"
    Test-Check 'kelepir-launcher.json port' ($cfg.port -eq $Port) "($($cfg.port))"
    Test-Check 'kelepir-launcher.json host' ($cfg.host -eq '127.0.0.1')
    Test-Check 'kelepir-launcher.json autostart' ($cfg.autostart -eq $true)
    $run = (Get-ItemProperty -Path $RunKey -Name KelepirRadar -ErrorAction SilentlyContinue).KelepirRadar
    Test-Check 'autostart Run value' ($run -and $run.Contains($AppDir)) "($run)"
    Test-Check 'Start-menu shortcuts' ((Test-Path (Join-Path $StartMenu 'Kelepir Radar.lnk')) -and @(Get-ChildItem $StartMenu -Filter '*.lnk').Count -ge 5)
    $secret = @(Get-ChildItem $AppDir -Recurse -Force -File | Where-Object { $_.Name -in @('secrets.yaml', 'profile.yaml', '.env') -or $_.Extension -eq '.db' })
    Test-Check 'no secrets/data in the install folder' ($secret.Count -eq 0) ($secret | ForEach-Object FullName)

    # ------------------------------------------------------------ 2. start via baslat.vbs
    Write-Step '2. Baslatici (baslat.vbs, gizli pencere)'
    $sw = [Diagnostics.Stopwatch]::StartNew()
    Start-Process -FilePath "$env:SystemRoot\System32\wscript.exe" -ArgumentList @("`"$AppDir\baslat.vbs`"", '--no-browser', '--no-popup')
    $resp = Wait-Http 150
    $sw.Stop(); $times['first_start_s'] = [math]::Round($sw.Elapsed.TotalSeconds, 1)
    Test-Check "http://127.0.0.1:$Port/ answers" ($null -ne $resp)
    if ($resp) {
        $final = $resp.BaseResponse.ResponseUri.AbsoluteUri
        Test-Check 'fresh install lands on /kurulum' ($final -like '*/kurulum*') "($final, HTTP $($resp.StatusCode))"
    }
    Test-Check 'app python runs from the install folder' (@(Get-AppPython).Count -ge 1)
    Test-Check 'launcher log in data folder' (Test-Path (Join-Path $DataDir 'logs\baslat.log'))
    # Second start = already running: must not start another instance.
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$AppDir\baslat.ps1" --no-browser --no-popup
    Start-Sleep -Seconds 2
    Test-Check 'second start reuses the running app' (@(Get-AppPython).Count -eq 1) "($(@(Get-AppPython).Count) python)"

    # ------------------------------------------------------------ 3. stop
    Write-Step '3. Durdurma (durdur.ps1)'
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$AppDir\durdur.ps1" | Out-Null
    Start-Sleep -Seconds 1
    Test-Check 'app stopped' (@(Get-AppPython).Count -eq 0)
    $still = $null; try { $still = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/saglik" -UseBasicParsing -TimeoutSec 3 } catch { }
    Test-Check 'port closed' ($null -eq $still)

    # ------------------------------------------------------------ 4. upgrade (same Setup over it)
    Write-Step '4. Yukseltme (ayni Setup, /DATADIR ve /PORT olmadan)'
    $marker = Join-Path $DataDir 'test-marker.txt'
    Set-Content -Path $marker -Value 'kalmali' -Encoding ASCII
    $r = Invoke-Setup @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/DIR=`"$AppDir`"", '/TASKS="startmenu"', "/LOG=`"$Tmp\upgrade.log`"")
    $times['upgrade_s'] = [math]::Round($r[1], 1)
    Test-Check 'upgrade exit code 0' ($r[0] -eq 0) "(kod $($r[0]))"
    $cfg = Read-LauncherJson
    Test-Check 'upgrade keeps data_dir' ($cfg.data_dir -eq $DataDir) "($($cfg.data_dir))"
    Test-Check 'upgrade keeps port' ($cfg.port -eq $Port) "($($cfg.port))"
    Test-Check 'upgrade updates autostart=false' ($cfg.autostart -eq $false)
    Test-Check 'upgrade removes Run value when task off' ($null -eq (Get-ItemProperty -Path $RunKey -Name KelepirRadar -ErrorAction SilentlyContinue))
    Test-Check 'upgrade keeps data' (Test-Path $marker)

    # ------------------------------------------------------------ 5. uninstall
    Write-Step '5. Sessiz kaldirma'
    # Start once more so the uninstaller has to stop a running app.
    Start-Process -FilePath "$env:SystemRoot\System32\wscript.exe" -ArgumentList @("`"$AppDir\baslat.vbs`"", '--no-browser', '--no-popup')
    $resp = Wait-Http 150
    Test-Check 'restart after upgrade answers' ($null -ne $resp)
    $uninst = Join-Path $AppDir 'unins000.exe'
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $p = Start-Process -FilePath $uninst -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/LOG=`"$Tmp\uninstall.log`"") -PassThru
    $p.WaitForExit()
    $deadline = (Get-Date).AddSeconds(90)
    while ((Get-Date) -lt $deadline) {
        # The uninstaller deletes itself last (access is denied while it is pending deletion).
        $exists = $true; try { $exists = Test-Path -LiteralPath $uninst -ErrorAction Stop } catch { }
        if (-not $exists) { break }
        Start-Sleep -Milliseconds 500
    }
    $sw.Stop(); $times['uninstall_s'] = [math]::Round($sw.Elapsed.TotalSeconds, 1)
    Test-Check 'uninstall exit code 0' ($p.ExitCode -eq 0) "(kod $($p.ExitCode))"
    Test-Check 'app process stopped by uninstaller' (@(Get-AppPython).Count -eq 0)
    $left = @(); if (Test-Path $AppDir) { $left = @(Get-ChildItem $AppDir -Recurse -Force) }
    Test-Check 'install folder removed' (-not (Test-Path $AppDir)) (($left | Select-Object -First 10 | ForEach-Object FullName) -join '; ')
    Test-Check 'Start-menu folder removed' (-not (Test-Path $StartMenu))
    Test-Check 'Run value removed' ($null -eq (Get-ItemProperty -Path $RunKey -Name KelepirRadar -ErrorAction SilentlyContinue))
    Test-Check 'HKCU\Software\KelepirRadar removed' (-not (Test-Path 'HKCU:\Software\KelepirRadar'))
    Test-Check 'uninstall registration removed' (-not (Test-Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{427B147E-8ABF-4FB8-9B24-5F18CFEA0A7C}_is1'))
    Test-Check 'data folder kept' ((Test-Path $DataDir) -and (Test-Path $marker))
    Write-Step ('Veri klasorunde kalanlar: ' + ((Get-ChildItem $DataDir | ForEach-Object Name) -join ', '))
} finally {
    # Never leave a Run entry or a process pointing into the temp folder.
    $run = (Get-ItemProperty -Path $RunKey -Name KelepirRadar -ErrorAction SilentlyContinue).KelepirRadar
    if ($run -and $run.Contains($Tmp)) { Remove-ItemProperty -Path $RunKey -Name KelepirRadar -ErrorAction SilentlyContinue }
    if (Test-Path (Join-Path $AppDir 'durdur.ps1')) { & powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$AppDir\durdur.ps1" | Out-Null }
    Write-Step ('Sureler: ' + (($times.GetEnumerator() | ForEach-Object { "$($_.Key)=$($_.Value)" }) -join ', '))
    if (-not $KeepTemp -and $failures.Count -eq 0) {
        # .NET delete: Remove-Item in PowerShell 5.1 rejects 8.3 short paths (C:\Users\ABCDEF~1).
        try { [IO.Directory]::Delete($Tmp, $true) } catch { Write-Step "Gecici klasor silinemedi: $Tmp" }
    } else {
        Write-Step "Gecici klasor birakildi: $Tmp"
    }
}

if ($failures.Count -gt 0) { Write-Step "BASARISIZ: $($failures.Count) kontrol: $($failures -join ', ')"; exit 1 }
Write-Step 'Tum kontroller gecti.'
exit 0
