# CS2Radar start helper. ASCII-only for Windows PowerShell 5.1.
param(
    [int]$Port = 0,
    [switch]$Demo,
    [switch]$NoBuild,
    [switch]$Foreground
)

$ErrorActionPreference = 'Stop'
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $ProjectRoot 'backend'
$VenvPython = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
$WebDir = Join-Path $ProjectRoot 'web'
$DistIndex = Join-Path $WebDir 'dist\index.html'
$DataDir = Join-Path $ProjectRoot 'data'
$RunDir = Join-Path $DataDir 'run'
$LogDir = Join-Path $ProjectRoot 'logs'
$ServerJson = Join-Path $RunDir 'server.json'
$LockPath = Join-Path $RunDir 'start.lock'
$OutLog = Join-Path $LogDir 'server.out.log'
$ErrLog = Join-Path $LogDir 'server.err.log'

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
    $rootNorm = $ProjectRoot.TrimEnd('\')
    $venvNorm = (Join-Path $ProjectRoot '.venv').TrimEnd('\')
    $exeOk = $false
    if ($exe) {
        $exeOk = $exe.StartsWith($venvNorm, [System.StringComparison]::OrdinalIgnoreCase) -or `
                 $exe.StartsWith($rootNorm, [System.StringComparison]::OrdinalIgnoreCase)
    }
    $cmdOk = $cmd.IndexOf($rootNorm, [System.StringComparison]::OrdinalIgnoreCase) -ge 0
    return [bool]($exeOk -or $cmdOk)
}

function Test-Health([int]$HealthPort) {
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$HealthPort/api/health" -TimeoutSec 2
        if ($null -eq $resp) { return $false }
        return ([string]$resp.status -eq 'ok')
    } catch {
        return $false
    }
}

function Read-ServerJson {
    if (-not (Test-Path $ServerJson)) { return $null }
    try {
        return (Get-Content -Path $ServerJson -Raw -ErrorAction Stop | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Write-ServerJson([hashtable]$Fields) {
    $merged = @{}
    $existing = Read-ServerJson
    if ($existing) {
        foreach ($prop in $existing.PSObject.Properties) {
            $merged[$prop.Name] = $prop.Value
        }
    }
    foreach ($key in $Fields.Keys) {
        $merged[$key] = $Fields[$key]
    }
    $json = ($merged | ConvertTo-Json)
    $utf8 = New-Object System.Text.UTF8Encoding $false
    [System.IO.File]::WriteAllText($ServerJson, $json, $utf8)
}

function Get-SafeLogTail([string]$Path, [int]$Lines = 40) {
    if (-not (Test-Path $Path)) { return @() }
    $raw = Get-Content -Path $Path -Tail $Lines -ErrorAction SilentlyContinue
    $safe = @()
    foreach ($line in @($raw)) {
        if ($line -match '(?i)Authorization|Bearer|key') { continue }
        $safe += $line
    }
    return $safe
}

function Stop-StartedPid([int]$ProcId) {
    if ($ProcId -le 0) { return }
    if (-not (Test-OurServerProcess $ProcId)) { return }
    try { Stop-Process -Id $ProcId -Force -ErrorAction SilentlyContinue } catch {}
}

function Get-OurListenPid([int]$ListenPort, $Info) {
    $listenPids = Get-ListenPids $ListenPort
    foreach ($cand in $listenPids) {
        if (Test-OurServerProcess $cand) { return [int]$cand }
    }
    if ($Info -and $Info.pid) {
        $jsonPid = [int]$Info.pid
        if (Test-OurServerProcess $jsonPid) { return $jsonPid }
    }
    return 0
}

if (-not (Test-Path $VenvPython)) {
    Write-Err ".venv\Scripts\python.exe not found. Run scripts\install.bat first."
    exit 1
}

if (-not (Test-Path $DistIndex)) {
    if ($NoBuild) {
        Write-Info "web\dist\index.html missing and -NoBuild set; continuing without frontend build."
    } else {
        Write-Info "Frontend build missing; running npm run build ..."
        $npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
        if (-not $npm) {
            Write-Err "npm.cmd not found. Run scripts\install.bat first."
            exit 1
        }
        Push-Location $WebDir
        try {
            & npm.cmd run build
            if ($LASTEXITCODE -ne 0) {
                Write-Err "npm run build failed."
                exit 1
            }
        } finally {
            Pop-Location
        }
        if (-not (Test-Path $DistIndex)) {
            Write-Err "web\dist\index.html still missing after build."
            exit 1
        }
    }
}

if (-not (Test-Path $RunDir)) { New-Item -ItemType Directory -Path $RunDir -Force | Out-Null }
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Path $LogDir -Force | Out-Null }

$info = Read-ServerJson
if (Test-PortListen $Port) {
    $ourPid = Get-OurListenPid $Port $info
    if ($ourPid -gt 0) {
        if (Test-Health $Port) {
            Write-Info "already running"
            Write-Info "pid=$ourPid url=http://127.0.0.1:$Port/"
            Write-Info "Stop with: scripts\stop.bat"
            exit 0
        }
        Write-Err "This project process is listening on port $Port but /api/health is not ok. Run scripts\stop.bat, then start again."
        exit 1
    }
    Write-Err "port occupied by another process; not terminating it"
    exit 1
}

$lockStream = $null
$lockDeadline = (Get-Date).AddSeconds(8)
while ($null -eq $lockStream -and (Get-Date) -lt $lockDeadline) {
    try {
        $lockStream = [System.IO.File]::Open($LockPath, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
    } catch {
        if (Test-Health $Port) {
            Write-Info "already running"
            Write-Info "url=http://127.0.0.1:$Port/"
            exit 0
        }
        $stale = $false
        if (Test-Path $LockPath) {
            try {
                $age = ((Get-Date) - (Get-Item $LockPath).LastWriteTime).TotalSeconds
                if ($age -ge 30 -and -not (Test-PortListen $Port)) { $stale = $true }
            } catch {}
        }
        if ($stale) {
            try { Remove-Item $LockPath -Force -ErrorAction SilentlyContinue } catch {}
        }
        Start-Sleep -Milliseconds 300
    }
}
if ($null -eq $lockStream) {
    Write-Err "Could not acquire data\run\start.lock. Another start may be in progress."
    exit 1
}

try {
    $info = Read-ServerJson
    if (Test-PortListen $Port) {
        $ourPid = Get-OurListenPid $Port $info
        if ($ourPid -gt 0 -and (Test-Health $Port)) {
            Write-Info "already running"
            Write-Info "pid=$ourPid url=http://127.0.0.1:$Port/"
            exit 0
        }
        if ($ourPid -eq 0) {
            Write-Err "port occupied by another process; not terminating it"
            exit 1
        }
        Write-Err "This project process is listening on port $Port but /api/health is not ok. Run scripts\stop.bat, then start again."
        exit 1
    }

    $demoFlag = [bool]$Demo
    if ($env:CS2RADAR_DEMO -eq '1') { $demoFlag = $true }
    # Child inherits this process environment: demo mode is isolated to data\demo.db; prod mode never uses demo DB.
    if ($demoFlag) {
        $env:CS2RADAR_DEMO = '1'
        Remove-Item Env:CS2RADAR_DB -ErrorAction SilentlyContinue
        $dbPath = Join-Path $DataDir 'demo.db'
    } else {
        Remove-Item Env:CS2RADAR_DEMO -ErrorAction SilentlyContinue
        if ($env:CS2RADAR_DB) { $dbPath = $env:CS2RADAR_DB } else { $dbPath = Join-Path $DataDir 'cs2radar.db' }
    }
    $env:CS2RADAR_PORT = "$Port"
    $env:CS2RADAR_HOST = '127.0.0.1'

    if ($Foreground) {
        Write-Info "Starting in foreground on http://127.0.0.1:$Port/ demo=$demoFlag"
        Write-Info "Press Ctrl+C to stop."
        Push-Location $BackendDir
        try {
            & $VenvPython -m cs2radar.app
            exit $LASTEXITCODE
        } finally {
            Pop-Location
        }
    }

    if (Test-Path $OutLog) { Remove-Item $OutLog -Force -ErrorAction SilentlyContinue }
    if (Test-Path $ErrLog) { Remove-Item $ErrLog -Force -ErrorAction SilentlyContinue }

    Write-Info "Starting background server on 127.0.0.1:$Port demo=$demoFlag"
    $proc = $null
    try {
        $proc = Start-Process -FilePath $VenvPython -ArgumentList @('-m', 'cs2radar.app') `
            -WorkingDirectory $BackendDir `
            -RedirectStandardOutput $OutLog `
            -RedirectStandardError $ErrLog `
            -WindowStyle Hidden `
            -PassThru
    } catch {
        Write-Info "Start-Process with Hidden+redirect failed; retrying without WindowStyle."
        $proc = Start-Process -FilePath $VenvPython -ArgumentList @('-m', 'cs2radar.app') `
            -WorkingDirectory $BackendDir `
            -RedirectStandardOutput $OutLog `
            -RedirectStandardError $ErrLog `
            -PassThru
    }

    if (-not $proc) {
        Write-Err "Start-Process failed."
        exit 1
    }

    $startedAt = [datetime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    Write-ServerJson @{
        pid            = [int]$proc.Id
        port           = [int]$Port
        started_at_utc = $startedAt
        project_dir    = $ProjectRoot
        db_path        = $dbPath
        demo           = [bool]$demoFlag
        module         = 'cs2radar.app'
    }

    $healthy = $false
    $deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $deadline) {
        if ($proc.HasExited) { break }
        if (Test-Health $Port) { $healthy = $true; break }
        Start-Sleep -Milliseconds 300
    }

    if ($healthy) {
        $live = Read-ServerJson
        $livePid = [int]$proc.Id
        if ($live -and $live.pid) { $livePid = [int]$live.pid }
        Write-Info "Ready: http://127.0.0.1:$Port/"
        Write-Info "pid=$livePid"
        Write-Info "Stop with: scripts\stop.bat"
        exit 0
    }

    Write-Err "Health check failed for http://127.0.0.1:$Port/api/health"
    Write-Info "Last server.err.log lines (redacted):"
    foreach ($line in (Get-SafeLogTail $ErrLog 40)) { Write-Host $line }
    Write-Info "Last server.out.log lines (redacted):"
    foreach ($line in (Get-SafeLogTail $OutLog 20)) { Write-Host $line }

    Stop-StartedPid ([int]$proc.Id)
    $after = Read-ServerJson
    if ($after -and $after.pid) {
        $childPid = [int]$after.pid
        if ($childPid -ne [int]$proc.Id) { Stop-StartedPid $childPid }
    }
    if (Test-Path $ServerJson) { Remove-Item $ServerJson -Force -ErrorAction SilentlyContinue }
    exit 1
} finally {
    if ($null -ne $lockStream) {
        try { $lockStream.Close() } catch {}
        try { $lockStream.Dispose() } catch {}
    }
    if (Test-Path $LockPath) { Remove-Item $LockPath -Force -ErrorAction SilentlyContinue }
}
