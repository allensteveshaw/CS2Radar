# Test a copy of the release executable with no development PATH, keys or working data.
$ErrorActionPreference = 'Stop'
$test = Join-Path ([IO.Path]::GetTempPath()) ('cs2radar-smoke-' + [guid]::NewGuid().ToString('N'))
New-Item -Type Directory -Path $test | Out-Null
$exe = Join-Path $test 'CS2Radar-Windows-x64.exe'
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'dist\CS2Radar-Windows-x64.exe') -Destination $exe
function Start-RadarTest {
    $process = Start-Process -FilePath $exe -ArgumentList '--no-browser' -WorkingDirectory $test -PassThru -WindowStyle Hidden
    for ($attempt=0; $attempt -lt 40; $attempt++) {
        Start-Sleep -Milliseconds 500
        if ($process.HasExited) { throw "Early exit: $($process.ExitCode)" }
        $child = Get-CimInstance Win32_Process -Filter "ParentProcessId=$($process.Id) AND Name='CS2Radar-Windows-x64.exe'" | Select-Object -First 1
        if (-not $child) {continue}
        $listener = Get-NetTCPConnection -LocalAddress 127.0.0.1 -State Listen -OwningProcess $child.ProcessId -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($listener) {
            $base = "http://127.0.0.1:$($listener.LocalPort)"
            if ((Invoke-RestMethod "$base/api/health").status -eq 'ok') {
                return @{process=$process;base=$base;child=(Get-Process -Id $child.ProcessId)}
            }
        }
    }
    throw "No healthy server in isolated process $($process.Id)"
}
function Stop-RadarTest($app) {
    if (-not $app.child.CloseMainWindow()) {
        Invoke-RestMethod ($app.base+'/api/shutdown') -Method Post -ContentType application/json -Body '{}' | Out-Null
    }
    if (-not $app.process.WaitForExit(20000)) {throw 'Shutdown timeout'}
}
$env:LOCALAPPDATA = $test
$env:TEMP = $test
$env:TMP = $test
function Test-BundledWidget($base, $expected) {
    $widget = @(Get-ChildItem -LiteralPath $test -Filter CS2Radar-Widget-x64.exe -File -Recurse)
    if ($widget.Count -ne 1) {throw 'Embedded widget missing or ambiguous'}
    $original = Join-Path $PSScriptRoot '..\widget\out\CS2Radar-Widget-x64.exe'
    if ((Get-FileHash -LiteralPath $widget[0].FullName).Hash -ne (Get-FileHash -LiteralPath $original).Hash) {throw 'Widget mismatch'}
    $port = ([Uri]$base).Port
    $p = Start-Process -FilePath $widget[0].FullName -ArgumentList "--check-api=$port" -WindowStyle Hidden -PassThru
    if (-not $p.WaitForExit(20000) -or $p.ExitCode -ne $expected) {throw "Widget API check failed: $($p.ExitCode)"}
    Write-Output "PASS bundled widget, port $port, check exit $expected"
}
$env:STEAMDT_API_KEY = ''
$env:DASHSCOPE_API_KEY = ''
$env:DEEPSEEK_API_KEY = ''
$env:PATH = "$env:SystemRoot\system32;$env:SystemRoot"
$run = Start-RadarTest
$base = $run.base
try {
    Test-BundledWidget $base 0
    $b = Invoke-RestMethod "$base/api/bootstrap"
    if ($b.demo -or $b.steamdt.configured -or $b.ai.configured -or -not $b.first_run) {throw 'Not a fresh install'}
    if (-not $b.guide.desktop -or $b.guide.dismissed -or $b.guide.catalog -lt 10000) {throw 'Setup state unavailable'}
    $found = Invoke-RestMethod "$base/api/market/search?q=Redline"
    if (-not $found.total) {throw 'Bundled search index missing'}
    $null = Invoke-RestMethod "$base/api/guide/dismiss" -Method Post -Headers @{Origin=$base;'X-CS2Radar'='guide'}
    if ((Invoke-RestMethod "$base/api/holdings").total -ne 0) {throw 'Unexpected items'}
    if ((Invoke-WebRequest "$base/research" -UseBasicParsing).Content -notmatch 'src="(/assets/[^"]+\.js)"') {throw 'No frontend bundle'}
    $asset = $Matches[1]
    if ((Invoke-WebRequest "$base$asset" -UseBasicParsing).RawContentLength -lt 10000) {throw 'Incomplete JS'}
    if ((Invoke-WebRequest "$base/logo.svg" -UseBasicParsing).StatusCode -ne 200) {throw 'Missing logo'}
    $copy = Start-Process -FilePath $exe -ArgumentList '--no-browser' -WorkingDirectory $test -PassThru -WindowStyle Hidden
    if (-not $copy.WaitForExit(15000)) {throw 'Duplicate process still running'}
    $demo = Invoke-RestMethod "$base/api/demo/start" -Method Post -ContentType application/json -Body '{}'
    Test-BundledWidget $base 8
    if (-not $demo.demo -or (Invoke-RestMethod "$base/api/holdings").total -lt 1) {throw 'No demo inventory'}
    if ((Invoke-RestMethod "$base/api/market?range=all").daily.Count -lt 20) {throw 'Missing chart'}
    $null = Invoke-RestMethod "$base/api/backup" -Method Post -ContentType application/json -Body '{}'
    if (-not (Test-Path "$test\CS2RadarDesktop\backups\*.db")) {throw 'Missing local backup'}
    Write-Output "PASS first run, browser resources, empty DB, second-launch guard, demo, market, backup at $base"
} finally { Stop-RadarTest $run }
$run = Start-RadarTest
try {
    if (-not (Invoke-RestMethod ($run.base+'/api/bootstrap')).demo) {throw 'Demo state lost'}
    $null = Invoke-RestMethod ($run.base+'/api/demo/stop') -Method Post -ContentType application/json -Body '{}'
    if (-not (Invoke-RestMethod ($run.base+'/api/bootstrap')).guide.dismissed) {throw 'Guide preference lost'}
    if ((Invoke-RestMethod ($run.base+'/api/holdings')).total -ne 0) {throw 'Demo data leaked'}
    Write-Output 'PASS restart, persistent demo mode and isolated live inventory'
} finally { Stop-RadarTest $run }
Write-Output 'PASS service stopped'
