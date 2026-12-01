# Kelepir Radar - send Chrome-extension captures and dropped files from this PC to the server VM.
#
# The extension saves each capture into Downloads\Kelepir\gelen\<capture-id>\ (meta.json last).
# When the app runs on the VM, those folders must reach /opt/kelepir/dosyalar/gelen there.
# This script copies every finished item over SSH (scp), renames it into place atomically on
# the VM (the watcher never sees half a folder) and moves the local copy to ...\gonderildi\.
#
#   One pass:      powershell -ExecutionPolicy Bypass -File .\deploy\windows\sync-captures.ps1
#   Keep running:  powershell -ExecutionPolicy Bypass -File .\deploy\windows\sync-captures.ps1 -Loop
#
# A capture folder is "finished" when meta.json exists (extension 1.x) or, without meta.json,
# when nothing in it changed for 2 minutes and no *.crdownload is left. Loose files directly in
# gelen\ are sent when they are 2 minutes old. Messages are ASCII on purpose (PowerShell 5.1).
#
# Extension 1.4 (U29): every pass also pulls the Gozcu request file the app writes
# (-RequestRemote, default /opt/kelepir/dosyalar/gozcu/istekler.json) into
# <-ExtensionDir>\istek\istekler.json (download to .tmp, then Move-Item -Force), where the extension
# reads it. A missing remote file keeps the local one; a missing extension folder (a PC without the
# Gozcu) skips it. This never stops the sending of captures.
[CmdletBinding()]
param(
    [string]$VmHost = '192.168.1.50',
    [string]$User = 'kelepir',
    [string]$IdentityFile = (Join-Path $env:USERPROFILE '.ssh\kelepir_vm_ed25519'),
    [string]$Source = (Join-Path $env:USERPROFILE 'Downloads\Kelepir\gelen'),
    [string]$Sent = (Join-Path $env:USERPROFILE 'Downloads\Kelepir\gonderildi'),
    [string]$RemoteBase = '/opt/kelepir/dosyalar',
    [int]$QuietSeconds = 120,
    [int]$IntervalSeconds = 60,
    [string]$RequestRemote = '/opt/kelepir/dosyalar/gozcu/istekler.json',
    [string]$ExtensionDir = 'C:\Kelepir\extension',
    [switch]$Loop
)

$ErrorActionPreference = 'Stop'
$ssh = Join-Path $env:WINDIR 'System32\OpenSSH\ssh.exe'
$scp = Join-Path $env:WINDIR 'System32\OpenSSH\scp.exe'
# ServerAlive*: a transfer whose connection silently dies is aborted after ~60 s instead of hanging the
# loop forever (seen on 2026-11-30: the loop stalled at 17:53 and captures piled up in gelen).
$sshOpts = @('-i', $IdentityFile, '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=accept-new',
    '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=4')
$target = "$User@$VmHost"
$logFile = Join-Path (Split-Path $Source -Parent) 'senkron.log'

function Write-SyncLog([string]$Message) {
    $line = '{0:yyyy-MM-dd HH:mm:ss} {1}' -f (Get-Date), $Message
    Add-Content -Path $logFile -Value $line -Encoding UTF8
    Write-Host $line
}

# Every ssh/scp call runs with a hard time limit and a closed stdin (2026-12-01: an `ssh mkdir` hung
# for 50 minutes although ServerAlive was set, and nothing was sent meanwhile). On timeout the child
# is killed and the call fails like any other error; the loop goes on.
function ConvertTo-ArgString([string[]]$ArgList) {
    ($ArgList | ForEach-Object {
        if ($_ -match '[\s"]') { '"' + ($_ -replace '"', '\"') + '"' } else { $_ }
    }) -join ' '
}

function Invoke-Remote([string]$Exe, [string[]]$ArgList, [int]$TimeoutSeconds = 60) {
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $Exe
    $psi.Arguments = ConvertTo-ArgString $ArgList
    $psi.UseShellExecute = $false
    $psi.RedirectStandardInput = $true
    $psi.CreateNoWindow = $true
    $p = [System.Diagnostics.Process]::Start($psi)
    $p.StandardInput.Close()
    if (-not $p.WaitForExit($TimeoutSeconds * 1000)) {
        try { $p.Kill() } catch { }
        throw "$([System.IO.Path]::GetFileName($Exe)) timed out after $TimeoutSeconds s"
    }
    return $p.ExitCode
}

function Test-SafeName([string]$Name) {
    # Remote names go into a shell command: allow only plain capture-style names.
    return $Name -match '^[A-Za-z0-9][A-Za-z0-9._ -]{0,120}$' -and $Name -notmatch '\.\.'
}

function Test-ItemReady([System.IO.FileSystemInfo]$Item) {
    $cutoff = (Get-Date).AddSeconds(-$QuietSeconds)
    if ($Item -is [System.IO.DirectoryInfo]) {
        $files = @(Get-ChildItem -LiteralPath $Item.FullName -Recurse -File -Force -ErrorAction SilentlyContinue)
        if (@($files | Where-Object { $_.Name -like '*.crdownload' -or $_.Name -like '*.tmp' }).Count -gt 0) {
            # meta.json is written last by the extension; a leftover partial file after it is ignored.
            if (-not (Test-Path -LiteralPath (Join-Path $Item.FullName 'meta.json'))) { return $false }
        }
        if (Test-Path -LiteralPath (Join-Path $Item.FullName 'meta.json')) { return $true }
        if ($files.Count -eq 0) { return $false }
        $newest = ($files | Measure-Object -Property LastWriteTime -Maximum).Maximum
        return $newest -lt $cutoff
    }
    if ($Item.Name -like '*.crdownload' -or $Item.Name -like '*.tmp') { return $false }
    return $Item.LastWriteTime -lt $cutoff
}

function Send-Item([System.IO.FileSystemInfo]$Item) {
    $name = $Item.Name
    if (-not (Test-SafeName $name)) {
        Write-SyncLog "SKIP (unsafe name): $name"
        return
    }
    $stamp = Get-Date -Format 'yyyyMMddHHmmss'
    $staging = "$RemoteBase/.gelen-tmp/$stamp-$name"
    $final = "$RemoteBase/gelen/$name"
    $rc = Invoke-Remote $ssh ($sshOpts + @($target, "mkdir -p '$RemoteBase/.gelen-tmp' '$RemoteBase/gelen'")) 60
    if ($rc -ne 0) { throw "ssh mkdir failed ($rc)" }
    $scpArgs = @('-q') + $sshOpts
    if ($Item -is [System.IO.DirectoryInfo]) { $scpArgs += '-r' }
    $scpArgs += @($Item.FullName, "${target}:$staging")
    $rc = Invoke-Remote $scp $scpArgs 300
    if ($rc -ne 0) { throw "scp failed ($rc) for $name" }
    # Same filesystem on the VM -> mv is an atomic rename; never overwrite an existing item.
    $rc = Invoke-Remote $ssh ($sshOpts + @($target, "if [ -e '$final' ]; then mv '$staging' '$final-$stamp'; else mv '$staging' '$final'; fi")) 60
    if ($rc -ne 0) { throw "ssh mv failed ($rc) for $name" }
    New-Item -ItemType Directory -Force -Path $Sent | Out-Null
    $dest = Join-Path $Sent $name
    if (Test-Path -LiteralPath $dest) { $dest = Join-Path $Sent "$stamp-$name" }
    Move-Item -LiteralPath $Item.FullName -Destination $dest
    Write-SyncLog "SENT: $name"
}

# Last request-file state written to the log ('' = none yet): the log line comes only on a change.
$script:requestState = ''

function Write-RequestState([string]$State, [string]$Message) {
    if ($script:requestState -ne $State) {
        $script:requestState = $State
        Write-SyncLog $Message
    }
}

function Get-RequestFile {
    # Pull the app's Gozcu request file into the extension folder. Never throws.
    $ErrorActionPreference = 'Continue'
    try {
        if (-not (Test-Path -LiteralPath $ExtensionDir -PathType Container)) {
            Write-RequestState 'no-extension' "REQUESTS: extension folder not found ($ExtensionDir), not pulled"
            return
        }
        if ($RequestRemote -notmatch '^/[A-Za-z0-9._/-]+$' -or $RequestRemote -match '\.\.') {
            Write-RequestState 'bad-remote' "REQUESTS: unsafe remote path: $RequestRemote"
            return
        }
        $dir = Join-Path $ExtensionDir 'istek'
        New-Item -ItemType Directory -Force -Path $dir | Out-Null
        $final = Join-Path $dir 'istekler.json'
        $tmp = "$final.tmp"
        if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force }
        $rc = Invoke-Remote $scp (@('-q') + $sshOpts + @("${target}:$RequestRemote", $tmp)) 60
        if ($rc -ne 0 -or -not (Test-Path -LiteralPath $tmp)) {
            # Missing on the server (no request yet) or not reachable: the local copy stays.
            if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force }
            Write-RequestState 'missing' "REQUESTS: $RequestRemote not available (scp $rc); local copy kept"
            return
        }
        $text = [System.IO.File]::ReadAllText($tmp, [System.Text.Encoding]::UTF8)
        $parsed = $null
        try { $parsed = $text | ConvertFrom-Json } catch { $parsed = $null }
        if ($null -eq $parsed -or $parsed.format -ne 'kelepir-istek/1') {
            Remove-Item -LiteralPath $tmp -Force
            Write-RequestState 'invalid' "REQUESTS: $RequestRemote is not a kelepir-istek/1 file; local copy kept"
            return
        }
        # Only the request list counts: the app rewrites generated_at on every pass.
        $newReq = ConvertTo-Json -InputObject @($parsed.requests) -Compress -Depth 5
        $oldReq = $null
        if (Test-Path -LiteralPath $final) {
            try {
                $oldParsed = [System.IO.File]::ReadAllText($final, [System.Text.Encoding]::UTF8) | ConvertFrom-Json
                $oldReq = ConvertTo-Json -InputObject @($oldParsed.requests) -Compress -Depth 5
            } catch { $oldReq = $null }
        }
        if ($oldReq -eq $newReq) {
            Remove-Item -LiteralPath $tmp -Force
            Write-RequestState 'ok' "REQUESTS: up to date"
            return
        }
        Move-Item -LiteralPath $tmp -Destination $final -Force
        $count = 0
        if ($null -ne $parsed.requests) { $count = @($parsed.requests).Count }
        $script:requestState = 'ok'
        Write-SyncLog "REQUESTS: istekler.json updated ($count request(s))"
    } catch {
        Write-RequestState ('error:' + $_.Exception.Message) ("REQUESTS ERROR: " + $_.Exception.Message)
    }
}

function Invoke-SyncPass {
    try { Get-RequestFile } catch { Write-SyncLog ("REQUESTS ERROR: " + $_.Exception.Message) }
    if (-not (Test-Path -LiteralPath $Source)) { return }
    foreach ($item in @(Get-ChildItem -LiteralPath $Source -Force)) {
        if ($item.Name.StartsWith('.')) { continue }
        if (-not (Test-ItemReady $item)) { continue }
        try { Send-Item $item } catch { Write-SyncLog ("ERROR: " + $_.Exception.Message) }
    }
}

if (-not (Test-Path -LiteralPath $IdentityFile)) { throw "SSH key not found: $IdentityFile" }
New-Item -ItemType Directory -Force -Path $Source | Out-Null
if ($Loop) {
    Write-SyncLog "Sync running: $Source -> ${target}:$RemoteBase/gelen (every $IntervalSeconds s)"
    while ($true) {
        Invoke-SyncPass
        Start-Sleep -Seconds $IntervalSeconds
    }
} else {
    Invoke-SyncPass
}
