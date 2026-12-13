from __future__ import annotations

import csv
import ctypes
import ctypes.wintypes as wintypes
import io
import os
import re
import subprocess
import sys
import winreg
from dataclasses import dataclass, field
from typing import Any

from consts import (
    AUTOLOGGER_HIVE,
    CLASS_HIVE,
    CONTROL_HIVE,
    HIVE,
    IFEO_HIVE,
    IMAGEPATH_REPLACEMENTS,
    PER_USER_INSTANCE_FLAG,
    SERVICES_HIVE,
    USER_MODE_TYPE_THRESHOLD,
)

# ---------------------------------------------------------------------------
# Win32 Constants & Structures
# ---------------------------------------------------------------------------
SC_MANAGER_ENUMERATE_SERVICE = 0x0004
SC_MANAGER_CONNECT = 0x0001
SERVICE_QUERY_STATUS = 0x0004
SERVICE_STATE_ALL = 0x00000003
SERVICE_WIN32 = 0x00000030
SERVICE_DRIVER = 0x0000000B
SERVICE_RUNNING = 0x00000004
SC_ENUM_PROCESS_INFO = 0
ERROR_MORE_DATA = 234

TH32CS_SNAPPROCESS = 0x00000002


class SERVICE_STATUS_PROCESS(ctypes.Structure):
    _fields_ = [
        ("dwServiceType", wintypes.DWORD),
        ("dwCurrentState", wintypes.DWORD),
        ("dwControlsAccepted", wintypes.DWORD),
        ("dwWin32ExitCode", wintypes.DWORD),
        ("dwServiceSpecificExitCode", wintypes.DWORD),
        ("dwCheckPoint", wintypes.DWORD),
        ("dwWaitHint", wintypes.DWORD),
        ("dwProcessId", wintypes.DWORD),
        ("dwServiceFlags", wintypes.DWORD),
    ]


class ENUM_SERVICE_STATUS_PROCESSW(ctypes.Structure):
    _fields_ = [
        ("lpServiceName", wintypes.LPWSTR),
        ("lpDisplayName", wintypes.LPWSTR),
        ("ServiceStatusProcess", SERVICE_STATUS_PROCESS),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


@dataclass
class ServiceInfo:
    name: str
    display_name: str
    description: str
    service_type: int
    start_type: int | None
    image_path: str | None
    resolved_binary: str | None
    company_name: str | None
    is_microsoft: bool | None
    dependencies: list[str] = field(default_factory=list)
    running: bool = False
    pid: int = 0

    @property
    def is_user_mode(self) -> bool:
        return self.service_type >= USER_MODE_TYPE_THRESHOLD

    @property
    def is_per_user_template(self) -> bool:
        return (self.service_type & 0x40) == 0x40 and (self.service_type & PER_USER_INSTANCE_FLAG) == 0


# ---------------------------------------------------------------------------
# Privilege & Elevation Helpers
# ---------------------------------------------------------------------------

def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def is_running_as_system() -> bool:
    try:
        res = subprocess.run(
            ["whoami", "/user"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return "S-1-5-18" in res.stdout
    except Exception:
        return False


def find_nsudo_path(base_dir: str | None = None) -> str | None:
    candidates: list[str] = []
    if base_dir:
        candidates.append(os.path.join(base_dir, "NSudoLG.exe"))
        candidates.append(os.path.join(base_dir, "NSudo", "NSudoLG.exe"))
    if getattr(sys, "frozen", False):
        exe_dir = os.path.dirname(sys.executable)
        candidates.append(os.path.join(exe_dir, "NSudoLG.exe"))
        candidates.append(os.path.join(exe_dir, "NSudo", "NSudoLG.exe"))
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(os.path.join(meipass, "NSudoLG.exe"))
            candidates.append(os.path.join(meipass, "NSudo", "NSudoLG.exe"))
    pkg_dir = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(pkg_dir, "NSudo", "NSudoLG.exe"))
    candidates.append(os.path.join(pkg_dir, "NSudoLG.exe"))
    candidates.append(os.path.join(os.path.dirname(pkg_dir), "NSudoLG.exe"))

    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def relaunch_as_admin(extra_args: list[str] | None = None) -> bool:
    """Trigger UAC elevation for the current script/executable."""
    if is_admin():
        return False
    params = " ".join(
        f'"{arg}"' if " " in arg else arg
        for arg in (extra_args if extra_args is not None else sys.argv[1:])
    )
    if getattr(sys, "frozen", False):
        exe = sys.executable
    else:
        exe = sys.executable
        script = os.path.abspath(sys.argv[0])
        params = f'"{script}" {params}'.strip()
    ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
    return int(ret) > 32


# ---------------------------------------------------------------------------
# Registry Helpers
# ---------------------------------------------------------------------------

def read_value(
    path: str,
    value_name: str,
    root: int = winreg.HKEY_LOCAL_MACHINE,
) -> Any | None:
    try:
        with winreg.OpenKey(
            root,
            path,
            0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            return winreg.QueryValueEx(key, value_name)[0]
    except OSError:
        return None


def read_value_with_type(
    path: str,
    value_name: str,
    root: int = winreg.HKEY_LOCAL_MACHINE,
) -> tuple[Any, int] | None:
    try:
        with winreg.OpenKey(
            root,
            path,
            0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            return winreg.QueryValueEx(key, value_name)
    except OSError:
        return None


def enum_subkeys(path: str, root: int = winreg.HKEY_LOCAL_MACHINE) -> list[str]:
    subkeys: list[str] = []
    try:
        with winreg.OpenKey(
            root,
            path,
            0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            num_subkeys = winreg.QueryInfoKey(key)[0]
            for i in range(num_subkeys):
                subkeys.append(winreg.EnumKey(key, i))
    except OSError:
        pass
    return subkeys


def key_exists(path: str, root: int = winreg.HKEY_LOCAL_MACHINE) -> bool:
    try:
        with winreg.OpenKey(
            root,
            path,
            0,
            winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ):
            return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Win32 File Version & Process/SCM Inspection (Zero third-party deps)
# ---------------------------------------------------------------------------

_version_dll = ctypes.windll.version
_advapi32 = ctypes.windll.advapi32
_kernel32 = ctypes.windll.kernel32

_advapi32.OpenSCManagerW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD]
_advapi32.OpenSCManagerW.restype = wintypes.HANDLE
_advapi32.CloseServiceHandle.argtypes = [wintypes.HANDLE]
_advapi32.CloseServiceHandle.restype = wintypes.BOOL
_advapi32.EnumServicesStatusExW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPCWSTR,
]
_advapi32.EnumServicesStatusExW.restype = wintypes.BOOL

_kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_kernel32.Process32FirstW.restype = wintypes.BOOL
_kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
_kernel32.Process32NextW.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL

_version_dll.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
_version_dll.GetFileVersionInfoSizeW.restype = wintypes.DWORD
_version_dll.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
_version_dll.GetFileVersionInfoW.restype = wintypes.BOOL
_version_dll.VerQueryValueW.argtypes = [
    ctypes.c_void_p,
    wintypes.LPCWSTR,
    ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(wintypes.UINT),
]
_version_dll.VerQueryValueW.restype = wintypes.BOOL


def get_file_metadata(file_path: str, attribute: str) -> str:
    """Read a StringFileInfo attribute (e.g. CompanyName) using version.dll."""
    size = _version_dll.GetFileVersionInfoSizeW(file_path, None)
    if not size:
        return ""

    buf = ctypes.create_string_buffer(size)
    if not _version_dll.GetFileVersionInfoW(file_path, 0, size, buf):
        return ""

    class LANGANDCODEPAGE(ctypes.Structure):
        _fields_ = [("wLanguage", wintypes.WORD), ("wCodePage", wintypes.WORD)]

    ptr = ctypes.c_void_p()
    length = wintypes.UINT()
    if not _version_dll.VerQueryValueW(
        buf,
        "\\VarFileInfo\\Translation",
        ctypes.byref(ptr),
        ctypes.byref(length),
    ):
        return ""

    if not ptr.value or length.value < ctypes.sizeof(LANGANDCODEPAGE):
        return ""

    lang_cp = ctypes.cast(ptr, ctypes.POINTER(LANGANDCODEPAGE)).contents
    sub_block = f"\\StringFileInfo\\{lang_cp.wLanguage:04x}{lang_cp.wCodePage:04x}\\{attribute}"

    val_ptr = ctypes.c_void_p()
    val_len = wintypes.UINT()
    if not _version_dll.VerQueryValueW(
        buf,
        sub_block,
        ctypes.byref(val_ptr),
        ctypes.byref(val_len),
    ):
        return ""

    if not val_ptr.value or val_len.value == 0:
        return ""

    return ctypes.wstring_at(val_ptr.value)


def resolve_image_path(image_path: str | None) -> str | None:
    if not image_path or not isinstance(image_path, str):
        return None

    path_match = re.match(r'.*?\.(exe|sys)\b', image_path.strip().lstrip('"'), re.IGNORECASE)
    if path_match is None:
        return None

    candidate = os.path.expandvars(path_match.group(0)).strip('"')
    lower_candidate = candidate.lower()

    system_root = os.environ.get("SystemRoot", "C:\\Windows")
    for prefix, replacement in IMAGEPATH_REPLACEMENTS.items():
        if lower_candidate.startswith(prefix):
            expanded_rep = os.path.expandvars(replacement)
            if prefix == "\\systemroot\\":
                expanded_rep = system_root.rstrip("\\") + "\\"
            elif prefix == "system32\\":
                expanded_rep = os.path.join(system_root, "System32") + "\\"
            candidate = expanded_rep + candidate[len(prefix):]
            break

    return candidate if os.path.exists(candidate) else None


def get_running_service_states() -> dict[str, tuple[bool, int]]:
    """Return {service_name_lower: (is_running, pid)} via EnumServicesStatusExW."""
    states: dict[str, tuple[bool, int]] = {}
    scm = _advapi32.OpenSCManagerW(None, None, SC_MANAGER_ENUMERATE_SERVICE)
    if not scm:
        return states

    try:
        for svc_type_mask in (SERVICE_WIN32, SERVICE_DRIVER):
            bytes_needed = wintypes.DWORD(0)
            services_returned = wintypes.DWORD(0)
            resume_handle = wintypes.DWORD(0)

            _advapi32.EnumServicesStatusExW(
                scm,
                SC_ENUM_PROCESS_INFO,
                svc_type_mask,
                SERVICE_STATE_ALL,
                None,
                0,
                ctypes.byref(bytes_needed),
                ctypes.byref(services_returned),
                ctypes.byref(resume_handle),
                None,
            )

            if bytes_needed.value == 0:
                continue

            buf = ctypes.create_string_buffer(bytes_needed.value)
            resume_handle.value = 0
            ok = _advapi32.EnumServicesStatusExW(
                scm,
                SC_ENUM_PROCESS_INFO,
                svc_type_mask,
                SERVICE_STATE_ALL,
                buf,
                bytes_needed.value,
                ctypes.byref(bytes_needed),
                ctypes.byref(services_returned),
                ctypes.byref(resume_handle),
                None,
            )
            if not ok:
                continue

            entries = ctypes.cast(buf, ctypes.POINTER(ENUM_SERVICE_STATUS_PROCESSW))
            for idx in range(services_returned.value):
                entry = entries[idx]
                if entry.lpServiceName:
                    st = entry.ServiceStatusProcess
                    states[entry.lpServiceName.lower()] = (
                        st.dwCurrentState == SERVICE_RUNNING,
                        int(st.dwProcessId),
                    )
    finally:
        _advapi32.CloseServiceHandle(scm)

    return states


def get_running_process_list() -> list[tuple[int, str]]:
    """Return list of (pid, exe_name) currently running on Windows."""
    processes: list[tuple[int, str]] = []
    snap = _kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == wintypes.HANDLE(-1).value:
        return processes

    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if _kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                processes.append((int(entry.th32ProcessID), entry.szExeFile))
                if not _kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        _kernel32.CloseHandle(snap)
    return processes


def get_present_services() -> dict[str, str]:
    """Return {lowercase_name: actual_name}, skipping per-user session instances (0x80)."""
    present: dict[str, str] = {}
    for service_name in enum_subkeys(SERVICES_HIVE):
        service_type = read_value(f"{SERVICES_HIVE}\\{service_name}", "Type")
        if service_type is not None and (int(service_type) & PER_USER_INSTANCE_FLAG) == PER_USER_INSTANCE_FLAG:
            continue
        present[service_name.lower()] = service_name
    return present


def collect_services_metadata(include_company: bool = True) -> dict[str, ServiceInfo]:
    """Collect rich metadata for all installed services and kernel drivers."""
    running_states = get_running_service_states()
    company_cache: dict[str, str] = {}
    result: dict[str, ServiceInfo] = {}

    for service_name in enum_subkeys(SERVICES_HIVE):
        reg_path = f"{SERVICES_HIVE}\\{service_name}"
        raw_type = read_value(reg_path, "Type")
        if raw_type is None:
            continue
        service_type = int(raw_type)
        if (service_type & PER_USER_INSTANCE_FLAG) == PER_USER_INSTANCE_FLAG:
            continue

        start_raw = read_value(reg_path, "Start")
        start_type = int(start_raw) if start_raw is not None else None
        display_raw = read_value(reg_path, "DisplayName")
        display_name = str(display_raw) if display_raw else service_name
        # Clean indirect resource strings like @%SystemRoot%\system32\...,-123
        if display_name.startswith("@"):
            display_name = service_name

        desc_raw = read_value(reg_path, "Description")
        description = str(desc_raw) if desc_raw and not str(desc_raw).startswith("@") else ""

        image_path_raw = read_value(reg_path, "ImagePath")
        image_path = str(image_path_raw) if image_path_raw else None

        deps_raw = read_value(reg_path, "DependOnService")
        dependencies = [str(d) for d in deps_raw if d] if isinstance(deps_raw, list) else []

        resolved_bin: str | None = None
        company: str | None = None
        is_ms: bool | None = None

        if include_company and image_path:
            resolved_bin = resolve_image_path(image_path)
            if resolved_bin:
                cache_key = resolved_bin.lower()
                if cache_key not in company_cache:
                    company_cache[cache_key] = get_file_metadata(resolved_bin, "CompanyName")
                company = company_cache[cache_key] or None
                if company is not None:
                    is_ms = "microsoft" in company.lower()

        is_run, pid = running_states.get(service_name.lower(), (False, 0))
        result[service_name.lower()] = ServiceInfo(
            name=service_name,
            display_name=display_name,
            description=description,
            service_type=service_type,
            start_type=start_type,
            image_path=image_path,
            resolved_binary=resolved_bin,
            company_name=company,
            is_microsoft=is_ms,
            dependencies=dependencies,
            running=is_run,
            pid=pid,
        )

    return result


def get_dependencies(
    service: str,
    kernel_mode: bool,
    services_map: dict[str, ServiceInfo] | None = None,
    _visited: set[str] | None = None,
) -> set[str]:
    """Safely compute recursive service dependencies without crashing on missing Type keys."""
    if _visited is None:
        _visited = set()
    lower = service.lower()
    if lower in _visited:
        return set()
    _visited.add(lower)

    if services_map is not None:
        info = services_map.get(lower)
        raw_deps = info.dependencies if info else []
    else:
        val = read_value(f"{SERVICES_HIVE}\\{service}", "DependOnService")
        raw_deps = [str(d) for d in val if d] if isinstance(val, list) else []

    if not raw_deps:
        return set()

    filtered: list[str] = []
    seen_lower: set[str] = set()
    for dep in raw_deps:
        dep_lower = dep.lower()
        if dep_lower in seen_lower:
            continue
        if services_map is not None and dep_lower in services_map:
            canonical = services_map[dep_lower].name
        else:
            canonical = dep

        if kernel_mode:
            filtered.append(canonical)
            seen_lower.add(dep_lower)
        else:
            if services_map is not None:
                dep_info = services_map.get(dep_lower)
                dep_type = dep_info.service_type if dep_info else None
            else:
                dep_type = read_value(f"{SERVICES_HIVE}\\{dep}", "Type")
            if dep_type is not None and int(dep_type) >= USER_MODE_TYPE_THRESHOLD:
                filtered.append(canonical)
                seen_lower.add(dep_lower)

    result: dict[str, str] = {d.lower(): d for d in filtered}
    for dep in filtered:
        for child in get_dependencies(dep, kernel_mode, services_map, _visited):
            result.setdefault(child.lower(), child)
    return set(result.values())


def get_class_filters() -> dict[str, dict[str, list[str]]]:
    """Return {class_guid: {'LowerFilters': [...], 'UpperFilters': [...]}}."""
    filters: dict[str, dict[str, list[str]]] = {}
    for class_id in enum_subkeys(CLASS_HIVE):
        entry: dict[str, list[str]] = {}
        for ftype in ("LowerFilters", "UpperFilters"):
            val = read_value(f"{CLASS_HIVE}\\{class_id}", ftype)
            if isinstance(val, list):
                entry[ftype] = [str(x) for x in val]
        if entry:
            filters[class_id] = entry
    return filters


def get_autologgers() -> dict[str, int | None]:
    """Return {autologger_name: start_value}."""
    loggers: dict[str, int | None] = {}
    for name in enum_subkeys(AUTOLOGGER_HIVE):
        start_val = read_value(f"{AUTOLOGGER_HIVE}\\{name}", "Start")
        loggers[name] = int(start_val) if start_val is not None else None
    return loggers


def get_svchost_split_threshold() -> int | None:
    val = read_value(CONTROL_HIVE, "SvcHostSplitThresholdInKB")
    return int(val) if val is not None else None


def get_ifeo_debugger(exe_name: str) -> str | None:
    val = read_value(f"{IFEO_HIVE}\\{exe_name}", "Debugger")
    return str(val) if val is not None else None


def get_scheduled_tasks_status() -> dict[str, str]:
    """Return {task_full_name: status_string} by querying Windows Task Scheduler."""
    tasks: dict[str, str] = {}
    try:
        res = subprocess.run(
            ["schtasks", "/Query", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if res.returncode != 0:
            return tasks
        reader = csv.reader(io.StringIO(res.stdout))
        for row in reader:
            if len(row) >= 3 and row[0].startswith("\\"):
                tasks[row[0]] = row[2].strip()
    except Exception:
        pass
    return tasks


def get_total_ram_kb() -> int:
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("ullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
        return int(stat.ullTotalPhys // 1024)
    return 16 * 1024 * 1024
