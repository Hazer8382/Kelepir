# Kelepir Radar (Setup.exe install): stops the app of THIS install folder.
#
# Start-menu entry "Kelepir Radar'i durdur"; Setup.exe also runs it before an upgrade and the
# uninstaller before removing the files. It first ends the launchers (baslat.ps1 of this folder, so
# nothing restarts the app), then the bundled python.exe processes of this folder. Other Python
# processes (a development venv, another install) are never touched.
# Exit code 0 also when nothing was running. Messages are ASCII (PowerShell 5.1, BOM-less file).

$ErrorActionPreference = 'Continue'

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
$Python = Join-Path $AppDir 'python\python.exe'
$Launcher = Join-Path $AppDir 'baslat.ps1'
$LauncherShort = Join-Path $PSScriptRoot 'baslat.ps1'

$stopped = 0
function Test-OwnLauncher($Process) {
    # The launcher command line holds  -File "<path>\baslat.ps1"  (long or 8.3 short form).
    if ($Process.ProcessId -eq $PID -or -not $Process.CommandLine) { return $false }
    $m = [regex]::Match($Process.CommandLine, '(?i)-File\s+"?([^"]*?baslat\.ps1)')
    if (-not $m.Success) { return $false }
    $path = $m.Groups[1].Value
    return ($path -ieq $Launcher) -or ($path -ieq $LauncherShort) -or ((Get-LongPath $path) -ieq $Launcher)
}
$launchers = @(Get-CimInstance Win32_Process -Filter "Name='powershell.exe' OR Name='pwsh.exe'" -ErrorAction SilentlyContinue |
    Where-Object { Test-OwnLauncher $_ })
foreach ($p in $launchers) {
    try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; $stopped++ } catch { }
}

$apps = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -and ($_.ExecutablePath -ieq $Python) })
foreach ($p in $apps) {
    # taskkill /T also ends child processes (e.g. a running claude CLI analysis).
    & taskkill.exe /PID $p.ProcessId /T /F 2>$null | Out-Null
    $stopped++
}

# Wait until the files are free (an upgrade or the uninstaller replaces them next).
$deadline = (Get-Date).AddSeconds(15)
while ((Get-Date) -lt $deadline) {
    $left = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -and ($_.ExecutablePath -ieq $Python) })
    if ($left.Count -eq 0) { break }
    Start-Sleep -Milliseconds 300
}

if ($stopped -gt 0) { Write-Host "Kelepir Radar durduruldu ($stopped islem)." } else { Write-Host 'Kelepir Radar calismiyordu.' }
exit 0
