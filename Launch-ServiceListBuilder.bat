@echo off
setlocal EnableExtensions
title Service List Builder v2.0

:: Auto-request Administrator elevation via UAC
net session >nul 2>&1
if not %errorlevel%==0 (
    echo [INFO] Requesting Administrator privileges...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b 0
)

cd /d "%~dp0"

if exist "service-list-builder.exe" (
    start "" "service-list-builder.exe" %*
    exit /b 0
)

if exist "build\service-list-builder\service-list-builder.exe" (
    start "" "build\service-list-builder\service-list-builder.exe" %*
    exit /b 0
)

where python >nul 2>&1
if %errorlevel%==0 (
    python "%~dp0service_list_builder\main.py" %*
    if not %errorlevel%==0 pause
    exit /b %errorlevel%
)

where py >nul 2>&1
if %errorlevel%==0 (
    py -3 "%~dp0service_list_builder\main.py" %*
    if not %errorlevel%==0 pause
    exit /b %errorlevel%
)

echo [ERROR] Neither service-list-builder.exe nor Python 3 was found.
echo Please install Python 3.10+ from https://www.python.org/ or build the EXE with build.ps1.
pause
exit /b 1
