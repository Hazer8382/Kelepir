# Kelepir Radar supervisor for Windows (used by the autostart task).
# Starts the panel without opening a browser and restarts it after a crash.
# Stops for good on a clean exit (code 0 / 130), when another copy already answers on the port,
# or after too many crashes in a short window. Messages are ASCII on purpose (PowerShell 5.1
# reads BOM-less scripts with the ANSI code page).
param(
    [string]$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path,
    [int]$Port = 8765,
    [int]$MaxRestarts = 5,
    [int]$WindowMinutes = 15,
    [int]$DelaySeconds = 30
)

$ErrorActionPreference = 'Stop'
$python = Join-Path $Repo '.venv\Scripts\python.exe'
$logDir = Join-Path $Repo 'data\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir 'supervisor.log'

function Write-SupervisorLog([string]$Message) {
    $line = '{0:yyyy-MM-dd HH:mm:ss} {1}' -f (Get-Date), $Message
    Add-Content -Path $logFile -Value $line -Encoding UTF8
    Write-Host $line
}

function Test-PanelUp {
    try {
        Invoke-WebRequest -Uri "http://127.0.0.1:$Port/saglik" -UseBasicParsing -TimeoutSec 3 | Out-Null
        return $true
    } catch {
        # Any HTTP answer (e.g. 503 = running but degraded) means a panel is already there.
        return ($null -ne $_.Exception.Response)
    }
}

if (-not (Test-Path $python)) {
    Write-SupervisorLog "Python not found: $python (create the venv first)."
    exit 1
}

$crashes = @()
while ($true) {
    if (Test-PanelUp) {
        Write-SupervisorLog "Panel already running on port $Port; not starting a second copy."
        break
    }
    Write-SupervisorLog 'Starting Kelepir Radar panel...'
    $proc = Start-Process -FilePath $python -ArgumentList @('-m', 'kelepir', 'panel', '--no-browser') `
        -WorkingDirectory $Repo -NoNewWindow -PassThru -Wait
    $code = $proc.ExitCode
    if ($code -eq 0 -or $code -eq 130) {
        Write-SupervisorLog "Kelepir Radar stopped cleanly (exit code $code)."
        break
    }
    $now = Get-Date
    $crashes = @($crashes | Where-Object { $_ -gt $now.AddMinutes(-$WindowMinutes) }) + @($now)
    if ($crashes.Count -gt $MaxRestarts) {
        Write-SupervisorLog "$($crashes.Count) crashes in $WindowMinutes minutes; giving up. See data\logs."
        exit 1
    }
    Write-SupervisorLog "Unexpected exit (code $code). Restarting in $DelaySeconds s ($($crashes.Count)/$MaxRestarts)."
    Start-Sleep -Seconds $DelaySeconds
}
