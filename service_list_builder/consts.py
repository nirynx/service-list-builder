VERSION = "2.0.0"

# 0x10 and above are user-mode services
# https://learn.microsoft.com/en-us/dotnet/api/system.serviceprocess.servicetype
USER_MODE_TYPE_THRESHOLD = 0x10
PER_USER_INSTANCE_FLAG = 0x80

HIVE = "SYSTEM\\CurrentControlSet"
CONTROL_HIVE = f"{HIVE}\\Control"
SERVICES_HIVE = f"{HIVE}\\Services"
AUTOLOGGER_HIVE = f"{CONTROL_HIVE}\\WMI\\Autologger"
CLASS_HIVE = f"{CONTROL_HIVE}\\Class"
IFEO_HIVE = "SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Image File Execution Options"

START_TYPE_NAMES = {
    0: "Boot",
    1: "System",
    2: "Automatic",
    3: "Manual",
    4: "Disabled",
}

SERVICE_TYPE_NAMES = {
    0x1: "Kernel Driver",
    0x2: "File System Driver",
    0x4: "Adapter",
    0x8: "Recognizer Driver",
    0x10: "Win32 Own Process",
    0x20: "Win32 Share Process",
    0x50: "Per-User Own Template",
    0x60: "Per-User Share Template",
    0xD0: "Per-User Own Instance",
    0xE0: "Per-User Share Instance",
    0x100: "Interactive Process",
    0x110: "Win32 Own Interactive",
    0x120: "Win32 Share Interactive",
    0x210: "Win32 Packaged Process",
}

# Lowercase keys for resolving Windows Service ImagePath prefixes
IMAGEPATH_REPLACEMENTS = {
    "\\systemroot\\": "%SystemRoot%\\",
    "system32\\": "%SystemRoot%\\System32\\",
    "\\??\\": "",
}


def make_script_header(
    script_role: str,
    auto_elevate_nsudo: bool = True,
    needs_software_hive: bool = False,
) -> str:
    """Build a robust batch header supporting online NSudo TI auto-elevation and WinRE offline hive loading."""
    nsudo_block = ""
    if auto_elevate_nsudo:
        nsudo_block = r"""
REM Auto-elevate via NSudoLG.exe (TrustedInstaller + All Privileges) when running online
if /i "%~1"=="--ti-elevated" goto :elevated
if /i "%SystemDrive%"=="X:" goto :elevated
whoami /user 2>nul | find /i "S-1-5-18" >nul && goto :elevated

set "NSUDO_EXE="
if exist "%~dp0NSudoLG.exe" set "NSUDO_EXE=%~dp0NSudoLG.exe"
if not defined NSUDO_EXE if exist "%~dp0..\NSudoLG.exe" set "NSUDO_EXE=%~dp0..\NSudoLG.exe"
if not defined NSUDO_EXE if exist "%~dp0..\..\service_list_builder\NSudo\NSudoLG.exe" set "NSUDO_EXE=%~dp0..\..\service_list_builder\NSudo\NSudoLG.exe"

if defined NSUDO_EXE (
    echo [INFO] Elevating with TrustedInstaller privileges via NSudoLG...
    "%NSUDO_EXE%" -U:T -P:E -Wait cmd /c ""%~f0" --ti-elevated %*"
    exit /b %errorlevel%
) else (
    echo [WARN] NSudoLG.exe not found; continuing with current privileges.
    echo [WARN] Some protected Windows services may require TrustedInstaller privileges.
)

:elevated
"""

    software_load = ""
    if needs_software_hive:
        software_load = r"""
    reg load "HKLM\tempSOFTWARE" "%DRIVE_LETTER%:\Windows\System32\config\SOFTWARE" >nul 2>&1
    if not %errorlevel% == 0 (
        echo [WARN] Failed to load SOFTWARE hive; IFEO/policy entries in SOFTWARE will be skipped.
        set "SOFTWARE_HIVE="
    ) else (
        set "SOFTWARE_HIVE=tempSOFTWARE"
    )
"""
    else:
        software_load = r"""
    set "SOFTWARE_HIVE=SOFTWARE"
"""

    software_online = r"""
    set "SOFTWARE_HIVE=SOFTWARE"
"""

    return rf"""@echo off
setlocal EnableExtensions DisableDelayedExpansion
REM ============================================================================
REM This script ({script_role}) was built using service-list-builder v{VERSION}
REM ---> IMPORTANT: Do NOT run this script on any system other than the one it was generated on <---
REM ============================================================================
{nsudo_block}
REM Set drive letter to target (auto-detected online; edit to target partition in WinRE)
set "DRIVE_LETTER=%SystemDrive:~0,1%"
if /i "%SystemDrive%"=="X:" set "DRIVE_LETTER=C"

REM Set AUTO_REBOOT=1 to reboot automatically without prompting
set "AUTO_REBOOT=0"
set "NO_PROMPT=0"
for %%A in (%*) do (
    if /i "%%~A"=="--auto-reboot" set "AUTO_REBOOT=1"
    if /i "%%~A"=="--no-prompt" set "NO_PROMPT=1"
)

set "loadHive=0"
if /i not "%DRIVE_LETTER%"=="%SystemDrive:~0,1%" set "loadHive=1"
if /i "%SystemDrive%"=="X:" set "loadHive=1"

if "%loadHive%"=="1" (
    echo [INFO] Loading offline SYSTEM hive from %DRIVE_LETTER%:\Windows\System32\config\SYSTEM ...
    reg load "HKLM\tempSYSTEM" "%DRIVE_LETTER%:\Windows\System32\config\SYSTEM"
    if not %errorlevel% == 0 (
        echo [ERROR] Failed to load SYSTEM hive. Is DRIVE_LETTER=%DRIVE_LETTER% correct?
        pause
        exit /b 1
    )
    set "HIVE=tempSYSTEM\ControlSet001"
{software_load}
) else (
    set "HIVE={HIVE}"
{software_online}
)

reg query "HKLM\%HIVE%" >nul 2>&1 || (
    echo [ERROR] Target registry hive HKLM\%HIVE% does not exist or could not be loaded.
    pause
    exit /b 1
)

set /a "OK_COUNT=0"
set /a "FAIL_COUNT=0"
echo [INFO] Applying {script_role} on %DRIVE_LETTER%: (HKLM\%HIVE%)...
echo.
"""


SCRIPT_FOOTER = r"""
echo.
echo [INFO] Finished: %OK_COUNT% succeeded, %FAIL_COUNT% failed/skipped.

if "%loadHive%"=="1" (
    echo [INFO] Unloading offline registry hives...
    reg unload "HKLM\tempSYSTEM" >nul 2>&1
    if defined SOFTWARE_HIVE if /i "%SOFTWARE_HIVE%"=="tempSOFTWARE" reg unload "HKLM\tempSOFTWARE" >nul 2>&1
)

if "%AUTO_REBOOT%"=="1" (
    echo [INFO] Rebooting immediately...
    shutdown /r /f /t 0
    exit /b 0
)

if /i "%SystemDrive%"=="X:" (
    echo [INFO] Offline changes applied. You may now reboot into Windows.
    if not "%NO_PROMPT%"=="1" pause
    exit /b 0
)

if "%NO_PROMPT%"=="1" (
    echo [INFO] Completed in non-interactive mode. Please restart Windows to apply changes.
    exit /b 0
)

choice /C YN /N /M "Reboot now to apply all service/driver changes? [Y/N]: "
if errorlevel 2 (
    echo [INFO] Reboot skipped. Please restart Windows when ready.
    pause
    exit /b 0
)
shutdown /r /f /t 0
exit /b 0
"""
