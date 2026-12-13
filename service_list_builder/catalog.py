from __future__ import annotations

# ---------------------------------------------------------------------------
# Boot-Critical Services & Drivers (Locked by default unless Expert Unlock)
# ---------------------------------------------------------------------------

BOOT_CRITICAL_USER_SERVICES: frozenset[str] = frozenset({
    "Appinfo",                  # UAC elevation
    "BrokerInfrastructure",     # Background Tasks Infrastructure
    "CoreMessagingRegistrar",   # CoreMessaging
    "CryptSvc",                 # Cryptographic Services
    "DcomLaunch",               # DCOM Server Process Launcher
    "KeyIso",                   # CNG Key Isolation
    "LSM",                      # Local Session Manager
    "PlugPlay",                 # Plug and Play
    "Power",                    # Power service
    "ProfSvc",                  # User Profile Service
    "RpcEptMapper",             # RPC Endpoint Mapper
    "RpcSs",                    # Remote Procedure Call
    "SamSs",                    # Security Accounts Manager
    "SystemEventsBroker",       # System Events Broker
    "UserManager",              # User Manager
})

BOOT_CRITICAL_KERNEL_DRIVERS: frozenset[str] = frozenset({
    "ACPI", "AcpiDev", "acpiex", "acpipagr", "acpitime", "ahcache",
    "amdpsp", "BasicDisplay", "BasicRender", "cng", "CompositeBus",
    "disk", "DXGKrnl", "EhStorClass", "FileCrypt", "FileInfo", "fltmgr",
    "fvevol", "hidusb", "i8042prt", "intelpep", "kbdclass", "kbdhid",
    "ksecdd", "ksecpkg", "luafv", "mouclass", "mouhid", "mountmgr",
    "mshidkmdf", "msisadrv", "Ntfs", "nvme", "partmgr", "pci", "pcw",
    "pdc", "spaceport", "storahci", "stornvme", "storport", "storqosflt",
    "swenum", "tpm", "ucx01000", "umbus", "usbaudio", "usbhub", "USBHUB3",
    "USBXHCI", "vdrvroot", "vmbus", "vmbusr", "volmgr", "volmgrx",
    "volsnap", "volume", "Wdf01000", "Wof",
})

# Minimal Windows core + common connectivity services (helper for populating an empty whitelist)
MINIMAL_CORE_WHITELIST: frozenset[str] = BOOT_CRITICAL_USER_SERVICES | frozenset({
    "AudioEndpointBuilder",
    "Audiosrv",
    "BFE",
    "Dhcp",
    "Dnscache",
    "EventLog",
    "gpsvc",
    "Netman",
    "NetProfM",
    "NlaSvc",
    "nsi",
    "Schedule",
    "StateRepository",
    "TextInputManagementService",
    "Themes",
    "VaultSvc",
    "Wcmsvc",
    "Winmgmt",
    "WlanSvc",
})

# Optional reference catalogs for the Aggressive Extras tab & INI helpers
BLOAT_IFEO_EXECUTABLES: dict[str, str] = {
    "CompatTelRunner.exe": "Microsoft Compatibility Telemetry runner",
    "DeviceCensus.exe": "Device Census telemetry binary",
    "GameBarPresenceWriter.exe": "Xbox Game Bar presence writer",
    "MicrosoftEdgeUpdate.exe": "Microsoft Edge background updater",
    "MoUsoCoreWorker.exe": "Windows Update USO core worker",
    "MusNotification.exe": "Windows Update notification popup",
    "MusNotificationUx.exe": "Windows Update UX popup",
    "PhoneExperienceHost.exe": "Phone Link background host",
    "CrossDeviceService.exe": "Cross-Device Experience host",
    "SearchHost.exe": "Windows 11 SearchHost process (disables taskbar search box)",
    "SmartScreen.exe": "SmartScreen background filter process",
    "WaaSMedicAgent.exe": "Windows Update Medic agent",
    "WidgetService.exe": "Windows 11 Widgets background service",
    "Widgets.exe": "Windows 11 Widgets board process",
    "OneDrive.exe": "Microsoft OneDrive background sync client",
    "ai.exe": "Windows 11 Copilot / AI host process",
}

BLOAT_SCHEDULED_TASKS: dict[str, str] = {
    r"\Microsoft\Windows\Application Experience\Microsoft Compatibility Appraiser": "CompatTelRunner telemetry",
    r"\Microsoft\Windows\Application Experience\PcaPatchDbTask": "PCA DB updater",
    r"\Microsoft\Windows\Application Experience\ProgramDataUpdater": "Telemetry program data updater",
    r"\Microsoft\Windows\Application Experience\StartupAppTask": "Startup app impact telemetry",
    r"\Microsoft\Windows\Autochk\Proxy": "SQM/CEIP Autochk proxy",
    r"\Microsoft\Windows\Customer Experience Improvement Program\Consolidator": "CEIP Consolidator",
    r"\Microsoft\Windows\Customer Experience Improvement Program\UsbCeip": "USB CEIP telemetry",
    r"\Microsoft\Windows\Diagnosis\Scheduled": "Scheduled Windows diagnostics",
    r"\Microsoft\Windows\DiskDiagnostic\Microsoft-Windows-DiskDiagnosticDataCollector": "Disk diagnostic telemetry",
    r"\Microsoft\Windows\Feedback\Siuf\DmClient": "Feedback Hub DM client",
    r"\Microsoft\Windows\Maps\MapsToastTask": "Maps toast notification",
    r"\Microsoft\Windows\Maps\MapsUpdateTask": "Offline Maps updater",
    r"\Microsoft\Windows\UpdateOrchestrator\Schedule Scan": "Update Orchestrator scan",
    r"\Microsoft\Windows\UpdateOrchestrator\USO_UxBroker": "Update Orchestrator UX Broker",
    r"\Microsoft\Windows\WaaSMedic\PerformRemediation": "WaaSMedic auto-remediation",
    r"\Microsoft\Windows\Windows Error Reporting\QueueReporting": "WER error reporting",
    r"\Microsoft\Windows\WindowsUpdate\Scheduled Start": "Windows Update scheduled start",
    r"\MicrosoftEdgeUpdateTaskMachineCore": "Edge Updater core task",
    r"\MicrosoftEdgeUpdateTaskMachineUA": "Edge Updater user agent task",
}

BLOAT_AUTOLOGGERS: dict[str, str] = {
    "AppModel": "AppModel ETW trace",
    "CloudExperienceHostOobe": "Cloud Experience OOBE trace",
    "DiagLog": "Diagnostics ETW log",
    "Diagtrack-Listener": "DiagTrack telemetry listener",
    "LwtNetLog": "Lightweight network trace",
    "NetCore": "NetCore ETW trace",
    "NtfsLog": "NTFS background trace log",
    "RadioMgr": "Radio Manager trace",
    "ReadyBoot": "ReadyBoot trace",
    "SQMLogger": "Software Quality Metrics logger",
    "Telemetry": "Telemetry ETW session",
    "UBPM": "Unified Background Process Manager trace",
    "WdiContextLog": "WDI context trace",
    "WiFiSession": "Wi-Fi diagnostic session log",
}
