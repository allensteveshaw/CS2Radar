@echo off
setlocal
cd /d "%~dp0"
for /f "tokens=*" %%i in ('"%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath') do set "VS=%%i"
if not defined VS exit /b 1
call "%VS%\Common7\Tools\VsDevCmd.bat" -no_logo -arch=x64 -host_arch=x64
if errorlevel 1 exit /b 1
if not exist out mkdir out
if /i "%~1"=="test" (
 cl /nologo /utf-8 /std:c++20 /O2 /EHsc /MT /W4 /Fo:out\test_cadence.obj test_cadence.cpp /Fe:out\test_cadence.exe
 if errorlevel 1 exit /b 1
 out\test_cadence.exe
 exit /b
)
rc /nologo /fo out\widget.res widget.rc
if errorlevel 1 exit /b 1
cl /nologo /utf-8 /std:c++20 /O2 /EHsc /MT /DUNICODE /D_UNICODE /DNOMINMAX /W3 /Fo:out\radar.obj radar.cpp out\widget.res /Fe:out\CS2Radar-Widget-x64.exe /link /Brepro /SUBSYSTEM:WINDOWS /OPT:REF /OPT:ICF user32.lib gdi32.lib shell32.lib ole32.lib windowsapp.lib d2d1.lib dwrite.lib winhttp.lib advapi32.lib wtsapi32.lib comctl32.lib shcore.lib crypt32.lib
