from __future__ import annotations

import json
import os
import platform
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from catalog import BLOAT_IFEO_EXECUTABLES
from consts import (
    AUTOLOGGER_HIVE,
    CLASS_HIVE,
    CONTROL_HIVE,
    IFEO_HIVE,
    SCRIPT_FOOTER,
    SERVICES_HIVE,
    VERSION,
    make_script_header,
)
from win32_utils import (
    ServiceInfo,
    get_autologgers,
    get_class_filters,
    get_ifeo_debugger,
    get_scheduled_tasks_status,
    get_svchost_split_threshold,
)


@dataclass
class SystemSnapshot:
    version: str
    created_at: str
    computer_name: str
    os_release: str
    services: dict[str, int]
    class_filters: dict[str, dict[str, list[str]]]
    svchost_split_threshold: int | None
    autologgers: dict[str, int | None]
    tasks: dict[str, str] = field(default_factory=dict)
    ifeo: dict[str, str | None] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SystemSnapshot:
        return cls(
            version=str(data.get("version", VERSION)),
            created_at=str(data.get("created_at", "")),
            computer_name=str(data.get("computer_name", "")),
            os_release=str(data.get("os_release", "")),
            services={str(k): int(v) for k, v in data.get("services", {}).items()},
            class_filters=data.get("class_filters", {}),
            svchost_split_threshold=data.get("svchost_split_threshold"),
            autologgers=data.get("autologgers", {}),
            tasks=data.get("tasks", {}),
            ifeo=data.get("ifeo", {}),
        )


def capture_snapshot(
    services_map: dict[str, ServiceInfo],
    include_tasks: bool = True,
) -> SystemSnapshot:
    services_starts: dict[str, int] = {}
    for info in services_map.values():
        if info.start_type is not None:
            services_starts[info.name] = info.start_type

    ifeo_map: dict[str, str | None] = {}
    for exe in BLOAT_IFEO_EXECUTABLES:
        dbg = get_ifeo_debugger(exe)
        if dbg is not None:
            ifeo_map[exe] = dbg

    tasks = get_scheduled_tasks_status() if include_tasks else {}

    return SystemSnapshot(
        version=VERSION,
        created_at=datetime.now().isoformat(timespec="seconds"),
        computer_name=platform.node(),
        os_release=f"{platform.system()} {platform.release()} ({platform.version()})",
        services=services_starts,
        class_filters=get_class_filters(),
        svchost_split_threshold=get_svchost_split_threshold(),
        autologgers=get_autologgers(),
        tasks=tasks,
        ifeo=ifeo_map,
    )


def get_baseline_path(base_dir: str) -> str:
    return os.path.join(base_dir, "backups", "baseline_snapshot.json")


def load_baseline_snapshot(base_dir: str) -> SystemSnapshot | None:
    path = get_baseline_path(base_dir)
    if not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return SystemSnapshot.from_dict(json.load(fh))


def save_baseline_if_missing(
    base_dir: str,
    services_map: dict[str, ServiceInfo],
    include_tasks: bool = True,
    force: bool = False,
) -> tuple[SystemSnapshot, bool]:
    """Save immutable baseline snapshot if absent (or forced). Returns (snapshot, created_now)."""
    baseline_path = get_baseline_path(base_dir)
    os.makedirs(os.path.dirname(baseline_path), exist_ok=True)

    if not force and os.path.isfile(baseline_path):
        existing = load_baseline_snapshot(base_dir)
        if existing is not None:
            return existing, False

    snap = capture_snapshot(services_map, include_tasks=include_tasks)
    with open(baseline_path, "w", encoding="utf-8") as fh:
        json.dump(snap.to_dict(), fh, indent=2)
    return snap, True


def save_history_snapshot(base_dir: str, snap: SystemSnapshot) -> str:
    hist_dir = os.path.join(base_dir, "backups", "history")
    os.makedirs(hist_dir, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = os.path.join(hist_dir, f"snapshot_{stamp}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(snap.to_dict(), fh, indent=2)
    return path


def _reg_add_cmd(cmd: str) -> str:
    return f'{cmd} >nul 2>&1 && set /a "OK_COUNT+=1" || set /a "FAIL_COUNT+=1"'


def generate_restore_script_from_snapshot(
    snapshot: SystemSnapshot,
    current_services: dict[str, ServiceInfo] | None = None,
    only_changed: bool = True,
) -> str:
    """Build a full batch script restoring services, filters, svchost, autologgers, IFEO, and tasks."""
    lines: list[str] = [
        make_script_header(
            f"Baseline Restore ({snapshot.created_at})",
            auto_elevate_nsudo=True,
            needs_software_hive=True,
        ),
    ]

    # 1. Restore Class LowerFilters / UpperFilters
    for class_id, filters in sorted(snapshot.class_filters.items()):
        for ftype, vals in filters.items():
            joined = "\\0".join(vals)
            lines.append(
                _reg_add_cmd(
                    f'reg.exe add "HKLM\\%HIVE%\\Control\\Class\\{class_id}" '
                    f'/v "{ftype}" /t REG_MULTI_SZ /d "{joined}" /f'
                )
            )

    # 2. Restore Services & Drivers Start values
    for svc_name, orig_start in sorted(snapshot.services.items(), key=lambda kv: kv[0].lower()):
        if only_changed and current_services is not None:
            cur = current_services.get(svc_name.lower())
            if cur is not None and cur.start_type == orig_start:
                continue
        lines.append(
            _reg_add_cmd(
                f'reg.exe add "HKLM\\%HIVE%\\Services\\{svc_name}" '
                f'/v "Start" /t REG_DWORD /d "{orig_start}" /f'
            )
        )

    # 3. Restore SvcHostSplitThresholdInKB
    if snapshot.svchost_split_threshold is not None:
        lines.append(
            _reg_add_cmd(
                f'reg.exe add "HKLM\\%HIVE%\\Control" '
                f'/v "SvcHostSplitThresholdInKB" /t REG_DWORD /d "{snapshot.svchost_split_threshold}" /f'
            )
        )
    else:
        lines.append(
            f'reg.exe delete "HKLM\\%HIVE%\\Control" /v "SvcHostSplitThresholdInKB" /f >nul 2>&1'
        )

    # 4. Restore Autologgers
    for logger_name, orig_start in sorted(snapshot.autologgers.items(), key=lambda kv: kv[0].lower()):
        if orig_start is not None:
            lines.append(
                _reg_add_cmd(
                    f'reg.exe add "HKLM\\%HIVE%\\Control\\WMI\\Autologger\\{logger_name}" '
                    f'/v "Start" /t REG_DWORD /d "{orig_start}" /f'
                )
            )

    # 5. Restore IFEO Debugger entries
    lines.append('if defined SOFTWARE_HIVE (')
    for exe in sorted(BLOAT_IFEO_EXECUTABLES):
        orig_dbg = snapshot.ifeo.get(exe)
        if orig_dbg is not None:
            lines.append(
                f'    reg.exe add "HKLM\\%SOFTWARE_HIVE%\\Microsoft\\Windows NT\\CurrentVersion\\Image File Execution Options\\{exe}" '
                f'/v "Debugger" /t REG_SZ /d "{orig_dbg}" /f >nul 2>&1'
            )
        else:
            lines.append(
                f'    reg.exe delete "HKLM\\%SOFTWARE_HIVE%\\Microsoft\\Windows NT\\CurrentVersion\\Image File Execution Options\\{exe}" '
                f'/v "Debugger" /f >nul 2>&1'
            )
    lines.append(')')

    # 6. Restore Scheduled Tasks that were originally Ready/Running
    if snapshot.tasks:
        lines.append('if /i not "%SystemDrive%"=="X:" (')
        for task_name, status in sorted(snapshot.tasks.items()):
            if status.lower() in ("ready", "running"):
                lines.append(f'    schtasks /Change /TN "{task_name}" /Enable >nul 2>&1')
        lines.append(')')

    lines.append(SCRIPT_FOOTER)
    return "\n".join(lines)


def create_windows_restore_point(description: str = "service-list-builder pre-tweak backup") -> tuple[bool, str]:
    """Attempt to create a Windows System Restore Point via PowerShell."""
    ps_cmd = (
        f'Enable-ComputerRestore -Drive "$env:SystemDrive\\" -ErrorAction SilentlyContinue; '
        f'Checkpoint-Computer -Description "{description}" -RestorePointType "MODIFY_SETTINGS"'
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if res.returncode == 0:
            return True, "System Restore Point created successfully."
        err = (res.stderr or res.stdout or "Unknown error").strip()
        return False, f"Restore Point failed: {err}"
    except Exception as exc:
        return False, f"Restore Point failed: {exc}"
