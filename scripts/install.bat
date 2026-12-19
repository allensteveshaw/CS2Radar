@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0.."
set "ROOT=%CD%"

echo [CS2Radar] Install started.
echo [CS2Radar] Project: %ROOT%

set "PYLAUNCH="
py -3.12 -c "import sys" >nul 2>&1
if not errorlevel 1 set "PYLAUNCH=py -3.12"

if not defined PYLAUNCH (
  echo [CS2Radar] ERROR: Python 3.12 launcher py -3.12 was not found.
  echo [CS2Radar] PATH python may be the Inkscape interpreter and is not used.
  exit /b 1
)

echo [CS2Radar] Using launcher: %PYLAUNCH%

set "NEED_VENV=0"
if not exist "%ROOT%\.venv\Scripts\python.exe" set "NEED_VENV=1"
if exist "%ROOT%\.venv\pyvenv.cfg" (
  findstr /I /C:"Inkscape" "%ROOT%\.venv\pyvenv.cfg" >nul 2>&1
  if not errorlevel 1 set "NEED_VENV=1"
)

if "%NEED_VENV%"=="1" (
  echo [CS2Radar] Creating virtual environment .venv ...
  if exist "%ROOT%\.venv" (
    echo [CS2Radar] Invalid .venv. Move it aside and run install again.
    exit /b 1
  )
  set "BASEPY="
  for /f "delims=" %%I in ('py -3.12 -c "import sys; print(sys.executable)" 2^>nul') do set "BASEPY=%%I"
  if defined BASEPY (
    echo [CS2Radar] Recreating venv with: !BASEPY!
    "!BASEPY!" -m venv "%ROOT%\.venv"
  ) else (
    %PYLAUNCH% -m venv "%ROOT%\.venv"
  )
  if errorlevel 1 (
    echo [CS2Radar] ERROR: failed to create .venv
    exit /b 1
  )
)

if not exist "%ROOT%\.venv\Scripts\python.exe" (
  echo [CS2Radar] ERROR: .venv\Scripts\python.exe is missing after venv create.
  exit /b 1
)

findstr /I /C:"Inkscape" "%ROOT%\.venv\pyvenv.cfg" >nul 2>&1
if not errorlevel 1 (
  echo [CS2Radar] ERROR: .venv still points at Inkscape Python. Aborting.
  exit /b 1
)

echo [CS2Radar] Installing backend dependencies ...
if not exist "%ROOT%\backend\requirements.lock.txt" (
  echo [CS2Radar] ERROR: backend\requirements.lock.txt not found.
  exit /b 1
)
"%ROOT%\.venv\Scripts\python.exe" -m pip install -r "%ROOT%\backend\requirements.lock.txt"
if errorlevel 1 (
  echo [CS2Radar] ERROR: pip install failed.
  exit /b 1
)

if not exist "%ROOT%\web\node_modules" (
  echo [CS2Radar] Installing frontend dependencies ...
  pushd "%ROOT%\web"
  if exist "package-lock.json" (
    call npm.cmd ci --no-audit --no-fund
  ) else (
    call npm.cmd install --no-audit --no-fund
  )
  if errorlevel 1 (
    popd
    echo [CS2Radar] ERROR: npm dependency install failed.
    exit /b 1
  )
  popd
)

echo [CS2Radar] Building frontend ...
pushd "%ROOT%\web"
call npm.cmd run build
if errorlevel 1 (
  popd
  echo [CS2Radar] ERROR: npm run build failed.
  exit /b 1
)
popd

echo [CS2Radar] Install finished.
echo [CS2Radar] Next: scripts\start.bat
exit /b 0
