# CS2Radar stop helper. ASCII-only for Windows PowerShell 5.1.
param(
    [int]$Port = 0
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$DataDir = Join-Path $ProjectRoot 'data'
$RunDir = Join-Path $DataDir 'run'
$ServerJson = Join-Path $RunDir 'server.json'
$LockPath = Join-Path $RunDir 'start.lock'

if ($Port -le 0) {
    if ($env:CS2RADAR_PORT) { $Port = [int]$env:CS2RADAR_PORT } else { $Port = 8765 }
}

function Write-Info([string]$Message) { Write-Host "[CS2Radar] $Message" }
function Write-Err([string]$Message) { Write-Host "[CS2Radar] ERROR: $Message" }

function Test-PortListen([int]$ListenPort) {
    $cmd = Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue
    if ($cmd) {
        try {
            $conns = @(Get-NetTCPConnection -State Listen -LocalPort $ListenPort -ErrorAction SilentlyContinue)
            if ($conns.Count -gt 0) { return $true }
        } catch {}
    }
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect('127.0.0.1', $ListenPort, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne(250, $false)
        if (-not $ok) { return $false }
        $client.EndConnect($iar)
        return $true
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

function Get-ListenPids([int]$ListenPort) {
    $ids = @()
    try {
        $conns = Get-NetTCPConnection -State Listen -LocalPort $ListenPort -ErrorAction SilentlyContinue
        foreach ($c in @($conns)) {
            if ($c -and $c.OwningProcess) { $ids += [int]$c.OwningProcess }
        }
    } catch {}
    return @($ids | Select-Object -Unique)
}

function Get-ProcInfo([int]$ProcId) {
    if ($ProcId -le 0) { return $null }
    try {
        return Get-CimInstance Win32_Process -Filter "ProcessId=$ProcId" -ErrorAction SilentlyContinue
    } catch {
        return $null
    }
}

function Test-OurServerProcess([int]$ProcId) {
    $p = Get-ProcInfo $ProcId
    if (-not $p) { return $false }
    $cmd = [string]$p.CommandLine
    $exe = [string]$p.ExecutablePath
    if ([string]::IsNullOrWhiteSpace($cmd)) { return $false }
    if ($cmd -notmatch 'cs2radar\.app') { return $false }
    $rootNorm = $ProjectRoot.TrimEnd('\').ToLowerInvariant()
    $venvNorm = (Join-Path $ProjectRoot '.venv').TrimEnd('\').ToLowerInvariant()
    $cwdNorm = ''
    try { $cwdNorm = ([string]$p.ExecutablePath) } catch {}
    $exeOk = $false
    if ($exe) {
        $exeLower = $exe.ToLowerInvariant()
        $exeOk = $exeLower.StartsWith($venvNorm) -or $exeLower.StartsWith($rootNorm)
    }
    $cmdOk = $cmd.ToLowerInvariant().IndexOf($rootNorm) -ge 0
    if ($exeOk -or $cmdOk) { return $true }
    # Windows venv python.exe is a launcher that re-execs the base interpreter (e.g. Python312\python.exe)
    # with the same command line. Only accept a foreign-path python if it is the PID recorded in server.json
    # (written by scripts\start.ps1 / app.main) and it is actually listening on our loopback port.
    $name = [string]$p.Name
    if ($name -notmatch '^(?i)python(w)?\.exe$') { return $false }
    $cmdMatch = [regex]::Match($cmd, '(?i)-m\s+cs2radar\.app')
    if (-not $cmdMatch.Success) { return $false }
    $infoNow = Read-ServerJson
    if (-not ($infoNow -and $infoNow.pid -and [int]$infoNow.pid -eq $ProcId)) { return $false }
    if ($infoNow.project_dir -and ([string]$infoNow.project_dir).TrimEnd('\').ToLowerInvariant() -ne $rootNorm) { return $false }
    $listen = Get-ListenPids $Port
    if ($listen -contains $ProcId) { return $true }
    return $false
}

function Read-ServerJson {
    if (-not (Test-Path $ServerJson)) { return $null }
    try {
        return (Get-Content -Path $ServerJson -Raw -ErrorAction Stop | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Clear-RunFiles {
    if (Test-Path $ServerJson) { Remove-Item $ServerJson -Force -ErrorAction SilentlyContinue }
    if (Test-Path $LockPath) { Remove-Item $LockPath -Force -ErrorAction SilentlyContinue }
}

function Stop-OurPid([int]$ProcId, [int]$UsePort) {
    if (-not (Test-OurServerProcess $ProcId)) {
        Write-Err "Refusing to stop pid=$ProcId because it is not a verified CS2Radar process."
        return $false
    }
    $origin = "http://127.0.0.1:$UsePort"
    try {
        Invoke-WebRequest -Method Post -Uri "$origin/api/shutdown" -Headers @{ Origin = $origin } -TimeoutSec 2 -UseBasicParsing | Out-Null
    } catch {}
    $waitUntil = (Get-Date).AddSeconds(5)
    while ((Get-Date) -lt $waitUntil) {
        $still = Get-ProcInfo $ProcId
        if (-not $still) { return $true }
        Start-Sleep -Milliseconds 200
    }
    if (Test-OurServerProcess $ProcId) {
        Stop-Process -Id $ProcId -Force -ErrorAction SilentlyContinue
    }
    Start-Sleep -Milliseconds 300
    return -not [bool](Get-ProcInfo $ProcId)
}

$info = Read-ServerJson
if ($info -and $info.port) { $Port = [int]$info.port }

$targetPid = 0
if ($info -and $info.pid) {
    $jsonPid = [int]$info.pid
    if (Test-OurServerProcess $jsonPid) {
        $targetPid = $jsonPid
    } elseif (Get-ProcInfo $jsonPid) {
        Write-Info "server.json pid=$jsonPid is not a verified CS2Radar process; ignoring stale pid."
    }
}

if ($targetPid -eq 0) {
    $listening = Test-PortListen $Port
    if (-not $listening) {
        Clear-RunFiles
        Write-Info "Not running. Nothing to stop."
        exit 0
    }
    $listenPids = Get-ListenPids $Port
    foreach ($cand in $listenPids) {
        if (Test-OurServerProcess $cand) { $targetPid = $cand; break }
    }
    if ($targetPid -eq 0) {
        Write-Info "not touching it"
        exit 0
    }
}

Write-Info "Stopping CS2Radar pid=$targetPid port=$Port"
$stopped = Stop-OurPid $targetPid $Port
Clear-RunFiles
if ($stopped) {
    Write-Info "Stopped."
    exit 0
}
Write-Err "Stop requested but process may still be running. Re-check with scripts\status.bat"
exit 1
