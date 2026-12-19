# CS2Radar status helper. ASCII-only for Windows PowerShell 5.1.
param(
    [int]$Port = 0
)

$ErrorActionPreference = 'Continue'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$ServerJson = Join-Path $ProjectRoot 'data\run\server.json'

if ($Port -le 0) {
    if ($env:CS2RADAR_PORT) { $Port = [int]$env:CS2RADAR_PORT } else { $Port = 8765 }
}

function Write-Info([string]$Message) { Write-Host "[CS2Radar] $Message" }

function Test-PortListen([int]$ListenPort) {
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

$info = $null
if (Test-Path $ServerJson) {
    try { $info = Get-Content -Path $ServerJson -Raw | ConvertFrom-Json } catch { $info = $null }
}

if ($info) {
    Write-Info "server.json pid=$($info.pid) port=$($info.port) started_at_utc=$($info.started_at_utc) demo=$($info.demo)"
    Write-Info "project_dir=$($info.project_dir)"
    Write-Info "db_path=$($info.db_path)"
    if ($info.port) { $Port = [int]$info.port }
} else {
    Write-Info "server.json not found"
}

$listening = Test-PortListen $Port
Write-Info "port $Port listening=$listening"

$health = 'unreachable'
try {
    $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 2
    $health = [string]$resp.status
    Write-Info "health status=$health demo=$($resp.demo) db=$($resp.db)"
} catch {
    Write-Info "health check failed"
}

if ($health -eq 'ok') {
    Write-Info "RUNNING http://127.0.0.1:$Port/"
    exit 0
}
if ($listening) {
    Write-Info "PORT BUSY but health is not ok"
    exit 1
}
Write-Info "NOT RUNNING"
exit 0
