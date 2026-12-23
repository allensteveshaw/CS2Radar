$ErrorActionPreference = 'Stop'
Set-Location (Split-Path $PSScriptRoot -Parent)
$python = '.\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Run scripts\install.bat first.' }
& $python -m pip install --disable-pip-version-check 'pyinstaller==6.22.3' 'pywin32==312'
if ($LASTEXITCODE -ne 0) { throw 'Missing packaging tools' }
& .\widget\build.cmd test
if ($LASTEXITCODE -ne 0) { throw 'Widget tests failed' }
& .\widget\build.cmd
if ($LASTEXITCODE -ne 0) { throw 'Widget build failed' }
& $python windows/catalog.py
if ($LASTEXITCODE -ne 0) { throw 'Catalog build failed' }
npm.cmd --prefix web run build
if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
# Include only the production bundle and schema. Never collect the project root.
& $python -m PyInstaller --noconfirm --clean --onefile --windowed --noupx  `
  --log-level WARN --name CS2Radar-Windows-x64 --icon "$PWD/windows/radar.ico" `
  --workpath windows/build --distpath windows/dist --specpath windows/build `
  --paths "$PWD/backend" --paths "$PWD/scripts" --paths "$PWD/windows" `
  --add-data "$PWD/web/dist;web/dist" `
  --add-data "$PWD/windows/radar.ico;." `
  --add-data "$PWD/widget/out/CS2Radar-Widget-x64.exe;." `
  --add-data "$PWD/backend/cs2radar/migrations/0001_init.sql;cs2radar/migrations" `
  --add-data "$PWD/LICENSE;." `
  --add-data "$PWD/windows/build/public-items.json;." `
  --add-data "$PWD/windows/CSGO-API-LICENSE.txt;." `
  --hidden-import uvicorn.loops.asyncio --hidden-import uvicorn.protocols.http.h11_impl `
  --hidden-import uvicorn.lifespan.on --exclude-module pytest --exclude-module pytest_asyncio `
  windows/launcher.py
if ($LASTEXITCODE -ne 0) { throw 'Packaging failed' }
$binary = Get-Item 'windows/dist/CS2Radar-Windows-x64.exe'
$hash = (Get-FileHash -LiteralPath $binary.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
"$hash  $($binary.Name)" | Set-Content -Encoding ascii -LiteralPath 'windows/dist/SHA256SUMS.txt'
Write-Output $hash
