from __future__ import annotations

import logging
import os
import shutil
import subprocess
from configparser import ConfigParser
from dataclasses import dataclass, field
from datetime import datetime

from catalog import (
    BOOT_CRITICAL_KERNEL_DRIVERS,
    BOOT_CRITICAL_USER_SERVICES,
)
from consts import (
    SCRIPT_FOOTER,
    make_script_header,
)
from snapshot import (
    capture_snapshot,
    generate_restore_script_from_snapshot,
    save_baseline_if_missing,
    save_history_snapshot,
)
from win32_utils import (
    ServiceInfo,
    find_nsudo_path,
    get_autologgers,
    get_class_filters,
    get_dependencies,
    get_ifeo_debugger,
    get_svchost_split_threshold,
    read_value_with_type,
)

LOG = logging.getLogger("service-list-builder")

# Default threshold for merging svchost.exe (0x04000000 = 64 GB in KB)
SVCHOST_MERGE_THRESHOLD_KB = 0x04000000


@dataclass
class BuildPlan:
    enabled_services: set[str] = field(default_factory=set)          # [enabled_services] whitelist
    disabled_services: set[str] = field(default_factory=set)         # [individual_disabled_services] + [disabled_drivers]
    disabled_tasks: set[str] = field(default_factory=set)            # [disabled_tasks]
    disabled_autologgers: set[str] = field(default_factory=set)      # [disabled_autologgers]
    ifeo_block_exes: set[str] = field(default_factory=set)           # [ifeo_block]
    rename_binaries: set[str] = field(default_factory=set)           # [rename_binaries]
    svchost_merge: bool = False                                      # [settings] svchost_merge
    apply_privacy_tweaks: bool = False                               # [settings] apply_privacy_tweaks
    disable_running_only: bool = False                               # [settings] disable_running_only
    disable_service_warning: bool = False                            # [settings] disable_service_warning
    expert_unlock: bool = False                                      # [settings] expert_unlock

    @property
    def is_whitelist_mode(self) -> bool:
        return bool(self.enabled_services)


@dataclass
class DependencyReport:
    missing_enabled_deps: dict[str, set[str]] = field(default_factory=dict)
    required_by_active: dict[str, set[str]] = field(default_factory=dict)

    @property
    def has_errors(self) -> bool:
        return bool(self.missing_enabled_deps or self.required_by_active)


@dataclass
class BuildResult:
    build_dir: str
    disable_script_path: str
    enable_script_path: str
    baseline_script_path: str
    services_disabled_count: int
    drivers_disabled_count: int
    tasks_disabled_count: int
    autologgers_disabled_count: int
    ifeo_blocked_count: int
    renamed_binaries_count: int
    non_microsoft_disabled: list[str]
    unknown_vendor_disabled: list[str]


def _case_map(services_map: dict[str, ServiceInfo]) -> dict[str, str]:
    return {lower: info.name for lower, info in services_map.items()}


def is_boot_critical(service_name: str) -> bool:
    lower = service_name.lower()
    return (
        lower in {s.lower() for s in BOOT_CRITICAL_USER_SERVICES}
        or lower in {d.lower() for d in BOOT_CRITICAL_KERNEL_DRIVERS}
    )


def compute_effective_disable_set(
    plan: BuildPlan,
    services_map: dict[str, ServiceInfo],
) -> set[str]:
    """Compute the final set of service/driver names that will be set to Start=4."""
    present_names = _case_map(services_map)
    disabled: set[str] = set()

    for s in plan.disabled_services:
        actual = present_names.get(s.lower())
        if actual:
            disabled.add(actual)

    if plan.is_whitelist_mode:
        enabled_lower = {s.lower() for s in plan.enabled_services}
        for lower, info in services_map.items():
            if lower in enabled_lower:
                continue
            if info.is_user_mode:
                disabled.add(info.name)

    if not plan.expert_unlock:
        critical_lower = {s.lower() for s in BOOT_CRITICAL_USER_SERVICES} | {
            d.lower() for d in BOOT_CRITICAL_KERNEL_DRIVERS
        }
        disabled = {s for s in disabled if s.lower() not in critical_lower}

    if plan.disable_running_only:
        disabled = {
            s for s in disabled
            if services_map.get(s.lower()) and services_map[s.lower()].running
        }

    return disabled


def validate_dependencies(
    plan: BuildPlan,
    services_map: dict[str, ServiceInfo],
) -> DependencyReport:
    """Check forward and reverse dependencies, safely skipping already-disabled services."""
    report = DependencyReport()
    present_names = _case_map(services_map)
    disabled_set = compute_effective_disable_set(plan, services_map)
    disabled_lower = {s.lower() for s in disabled_set}
    enabled_lower = {s.lower() for s in plan.enabled_services}

    if plan.is_whitelist_mode:
        for svc in plan.enabled_services:
            deps = get_dependencies(svc, kernel_mode=False, services_map=services_map)
            missing = {
                present_names[d.lower()]
                for d in deps
                if d.lower() in present_names and d.lower() not in enabled_lower
            }
            if missing:
                actual_svc = present_names.get(svc.lower(), svc)
                report.missing_enabled_deps[actual_svc] = missing

    for lower, info in services_map.items():
        if lower in disabled_lower:
            continue
        if info.start_type == 4:
            continue

        deps = get_dependencies(info.name, kernel_mode=True, services_map=services_map)
        for dep in deps:
            dep_lower = dep.lower()
            if dep_lower not in services_map:
                continue
            if dep_lower in disabled_lower:
                actual_dep = services_map[dep_lower].name
                report.required_by_active.setdefault(actual_dep, set()).add(info.name)

    return report


def auto_resolve_dependencies(
    plan: BuildPlan,
    services_map: dict[str, ServiceInfo],
) -> list[str]:
    """Automatically resolve dependency conflicts by keeping required dependencies."""
    changes: list[str] = []
    for _ in range(10):
        report = validate_dependencies(plan, services_map)
        if not report.has_errors:
            break

        adjusted = False
        for kept_svc, missing in report.missing_enabled_deps.items():
            for dep in sorted(missing):
                if plan.is_whitelist_mode:
                    plan.enabled_services.add(dep)
                    changes.append(f"Added '{dep}' to [enabled_services] (required by '{kept_svc}')")
                before = len(plan.disabled_services)
                plan.disabled_services = {s for s in plan.disabled_services if s.lower() != dep.lower()}
                if len(plan.disabled_services) < before:
                    changes.append(f"Removed '{dep}' from disabled list (required by '{kept_svc}')")
                adjusted = True

        for dep, dependents in report.required_by_active.items():
            dep_info = services_map.get(dep.lower())
            if plan.is_whitelist_mode and dep_info and dep_info.is_user_mode:
                plan.enabled_services.add(dep)
            before = len(plan.disabled_services)
            plan.disabled_services = {s for s in plan.disabled_services if s.lower() != dep.lower()}
            if len(plan.disabled_services) < before or (plan.is_whitelist_mode and dep_info and dep_info.is_user_mode):
                sample = ", ".join(sorted(dependents)[:3])
                changes.append(f"Kept '{dep}' (required by active service(s): {sample})")
                adjusted = True

        if not adjusted:
            break
    return changes


def _parse_ini_config(
    config: ConfigParser,
    services_map: dict[str, ServiceInfo],
    disable_running_only: bool = False,
) -> BuildPlan:
    present_names = _case_map(services_map)

    def _parse_svc_section(section_name: str) -> set[str]:
        if not config.has_section(section_name):
            return set()
        out: set[str] = set()
        for key in config[section_name]:
            actual = present_names.get(key.strip().lower())
            if actual:
                out.add(actual)
        return out

    enabled_services = _parse_svc_section("enabled_services")
    disabled_services = _parse_svc_section("individual_disabled_services") | _parse_svc_section("disabled_drivers")

    rename_binaries: set[str] = set()
    if config.has_section("rename_binaries"):
        rename_binaries = {k.strip() for k in config["rename_binaries"] if k.strip()}

    disabled_tasks: set[str] = set()
    if config.has_section("disabled_tasks"):
        disabled_tasks = {k.strip() for k in config["disabled_tasks"] if k.strip()}

    disabled_autologgers: set[str] = set()
    if config.has_section("disabled_autologgers"):
        disabled_autologgers = {k.strip() for k in config["disabled_autologgers"] if k.strip()}

    ifeo_block_exes: set[str] = set()
    if config.has_section("ifeo_block"):
        ifeo_block_exes = {k.strip() for k in config["ifeo_block"] if k.strip()}

    svchost_merge = False
    apply_privacy_tweaks = False
    expert_unlock = False
    disable_service_warning = False
    ini_running_only = False

    if config.has_section("settings"):
        svchost_merge = config.getboolean("settings", "svchost_merge", fallback=False)
        apply_privacy_tweaks = config.getboolean("settings", "apply_privacy_tweaks", fallback=False)
        expert_unlock = config.getboolean("settings", "expert_unlock", fallback=False)
        disable_service_warning = config.getboolean("settings", "disable_service_warning", fallback=False)
        ini_running_only = config.getboolean("settings", "disable_running_only", fallback=False)

    return BuildPlan(
        enabled_services=enabled_services,
        disabled_services=disabled_services,
        disabled_tasks=disabled_tasks,
        disabled_autologgers=disabled_autologgers,
        ifeo_block_exes=ifeo_block_exes,
        rename_binaries=rename_binaries,
        svchost_merge=svchost_merge,
        apply_privacy_tweaks=apply_privacy_tweaks,
        disable_running_only=disable_running_only or ini_running_only,
        disable_service_warning=disable_service_warning,
        expert_unlock=expert_unlock,
    )


def build_plan_from_ini(
    config_path: str,
    services_map: dict[str, ServiceInfo],
    disable_running_only: bool = False,
) -> BuildPlan:
    """Load a v1.x or v2.0 lists.ini file into a BuildPlan."""
    config = ConfigParser(
        allow_no_value=True,
        delimiters=("=",),
        inline_comment_prefixes=("#", ";"),
    )
    config.optionxform = lambda optionstr: optionstr
    config.read(config_path, encoding="utf-8")
    return _parse_ini_config(config, services_map, disable_running_only=disable_running_only)


def build_plan_from_ini_text(
    ini_text: str,
    services_map: dict[str, ServiceInfo],
    disable_running_only: bool = False,
) -> BuildPlan:
    """Parse raw INI text directly into a BuildPlan."""
    config = ConfigParser(
        allow_no_value=True,
        delimiters=("=",),
        inline_comment_prefixes=("#", ";"),
    )
    config.optionxform = lambda optionstr: optionstr
    config.read_string(ini_text)
    return _parse_ini_config(config, services_map, disable_running_only=disable_running_only)


def format_plan_as_ini(plan: BuildPlan, services_map: dict[str, ServiceInfo] | None = None) -> str:
    """Serialize a BuildPlan into a clean INI string."""
    user_disabled: list[str] = []
    driver_disabled: list[str] = []
    for svc in sorted(plan.disabled_services, key=str.lower):
        info = services_map.get(svc.lower()) if services_map else None
        if info is not None and not info.is_user_mode:
            driver_disabled.append(svc)
        else:
            user_disabled.append(svc)

    lines: list[str] = [
        "# service-list-builder configuration",
        "# [enabled_services]: Whitelist of user-mode services to KEEP (if non-empty, all other user-mode services are disabled).",
        "# [individual_disabled_services]: Specific user-mode services to disable (works with or without a whitelist).",
        "",
        "[enabled_services]",
    ]
    lines.extend(sorted(plan.enabled_services, key=str.lower))

    lines.extend(["", "[individual_disabled_services]"])
    lines.extend(user_disabled)

    lines.extend(["", "[disabled_drivers]"])
    lines.extend(driver_disabled)

    lines.extend(["", "[rename_binaries]"])
    lines.extend(sorted(plan.rename_binaries, key=str.lower))

    lines.extend(["", "[disabled_tasks]"])
    lines.extend(sorted(plan.disabled_tasks, key=str.lower))

    lines.extend(["", "[disabled_autologgers]"])
    lines.extend(sorted(plan.disabled_autologgers, key=str.lower))

    lines.extend(["", "[ifeo_block]"])
    lines.extend(sorted(plan.ifeo_block_exes, key=str.lower))

    lines.extend([
        "",
        "[settings]",
        f"svchost_merge = {'true' if plan.svchost_merge else 'false'}",
        f"apply_privacy_tweaks = {'true' if plan.apply_privacy_tweaks else 'false'}",
        f"disable_running_only = {'true' if plan.disable_running_only else 'false'}",
        f"disable_service_warning = {'true' if plan.disable_service_warning else 'false'}",
        f"expert_unlock = {'true' if plan.expert_unlock else 'false'}",
        "",
    ])
    return "\n".join(lines)


def export_plan_to_ini(
    plan: BuildPlan,
    out_path: str,
    services_map: dict[str, ServiceInfo] | None = None,
) -> None:
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(format_plan_as_ini(plan, services_map=services_map))


def _reg_cmd(cmd: str) -> str:
    return f'{cmd} >nul 2>&1 && set /a "OK_COUNT+=1" || set /a "FAIL_COUNT+=1"'


def _safe_rename_target(relative_path: str) -> tuple[str, str, str]:
    clean = relative_path.strip().rstrip("\\/")
    if not clean.startswith("\\"):
        clean = "\\" + clean
    base_name = os.path.basename(clean)
    disabled_name = f"{base_name}.disabled"
    return clean, base_name, disabled_name


def generate_scripts(
    plan: BuildPlan,
    services_map: dict[str, ServiceInfo],
    base_dir: str,
    build_root: str | None = None,
) -> BuildResult:
    """Generate Services-Disable.bat, Services-Enable.bat, Services-Restore-Baseline.bat, and copy NSudoLG."""
    baseline_snap, created_baseline = save_baseline_if_missing(base_dir, services_map, include_tasks=False)
    if not created_baseline:
        save_history_snapshot(base_dir, capture_snapshot(services_map, include_tasks=False))

    disabled_set = compute_effective_disable_set(plan, services_map)
    disabled_lower = {s.lower() for s in disabled_set}

    ds_lines: list[str] = []
    es_lines: list[str] = []
    needs_software_hive = bool(plan.ifeo_block_exes or plan.apply_privacy_tweaks)

    # 1. Binary / Folder Renaming
    sys_drive = os.environ.get("SystemDrive", "C:")
    renamed_count = 0
    for raw_bin in sorted(plan.rename_binaries, key=str.lower):
        clean_rel, base_name, disabled_name = _safe_rename_target(raw_bin)
        full_local_path = f"{sys_drive}{clean_rel}"
        if not os.path.exists(full_local_path):
            LOG.info("Binary/folder does not exist: %s... skipping", full_local_path)
            continue
        renamed_count += 1
        if base_name.lower().endswith(".exe"):
            ds_lines.append(f'taskkill /f /im "{base_name}" >nul 2>&1')
        ds_lines.append(f'takeown /f "%DRIVE_LETTER%:{clean_rel}" /a >nul 2>&1')
        ds_lines.append(f'icacls "%DRIVE_LETTER%:{clean_rel}" /grant Administrators:F >nul 2>&1')
        ds_lines.append(
            f'REN "%DRIVE_LETTER%:{clean_rel}" "{disabled_name}" >nul 2>&1 '
            '&& set /a "OK_COUNT+=1" || set /a "FAIL_COUNT+=1"'
        )
        es_lines.append(
            f'REN "%DRIVE_LETTER%:{clean_rel}.disabled" "{base_name}" >nul 2>&1 '
            '&& set /a "OK_COUNT+=1" || set /a "FAIL_COUNT+=1"'
        )

    # 2. Control\Class UpperFilters / LowerFilters (case-insensitive)
    class_filters = get_class_filters()
    for class_id, filters in sorted(class_filters.items()):
        for ftype, original in filters.items():
            new_vals = [drv for drv in original if drv.lower() not in disabled_lower]
            if new_vals != original:
                ds_lines.append(
                    _reg_cmd(
                        f'reg.exe add "HKLM\\%HIVE%\\Control\\Class\\{class_id}" '
                        f'/v "{ftype}" /t REG_MULTI_SZ /d "{"\\0".join(new_vals)}" /f'
                    )
                )
                es_lines.append(
                    _reg_cmd(
                        f'reg.exe add "HKLM\\%HIVE%\\Control\\Class\\{class_id}" '
                        f'/v "{ftype}" /t REG_MULTI_SZ /d "{"\\0".join(original)}" /f'
                    )
                )

    # 3. Services & Kernel Drivers Start=4
    svc_count = 0
    drv_count = 0
    non_ms: list[str] = []
    unknown_vendor: list[str] = []

    for svc_name in sorted(disabled_set, key=str.lower):
        info = services_map.get(svc_name.lower())
        if info is None or info.start_type is None:
            continue
        if info.is_user_mode:
            svc_count += 1
        else:
            drv_count += 1
        if info.is_microsoft is False:
            non_ms.append(svc_name)
        elif info.is_microsoft is None:
            unknown_vendor.append(svc_name)

        ds_lines.append(
            _reg_cmd(f'reg.exe add "HKLM\\%HIVE%\\Services\\{svc_name}" /v "Start" /t REG_DWORD /d "4" /f')
        )
        es_lines.append(
            _reg_cmd(
                f'reg.exe add "HKLM\\%HIVE%\\Services\\{svc_name}" /v "Start" /t REG_DWORD /d "{info.start_type}" /f'
            )
        )

    # 4. Svchost Process Merging
    if plan.svchost_merge:
        orig_thresh = get_svchost_split_threshold()
        ds_lines.append(
            _reg_cmd(
                f'reg.exe add "HKLM\\%HIVE%\\Control" /v "SvcHostSplitThresholdInKB" '
                f'/t REG_DWORD /d "{SVCHOST_MERGE_THRESHOLD_KB}" /f'
            )
        )
        if orig_thresh is not None:
            es_lines.append(
                _reg_cmd(
                    f'reg.exe add "HKLM\\%HIVE%\\Control" /v "SvcHostSplitThresholdInKB" '
                    f'/t REG_DWORD /d "{orig_thresh}" /f'
                )
            )
        else:
            es_lines.append('reg.exe delete "HKLM\\%HIVE%\\Control" /v "SvcHostSplitThresholdInKB" /f >nul 2>&1')

    # 5. ETW Autologgers
    autologgers = get_autologgers()
    autologger_count = 0
    for logger in sorted(plan.disabled_autologgers, key=str.lower):
        if logger in autologgers:
            orig_start = autologgers[logger]
            autologger_count += 1
            ds_lines.append(
                _reg_cmd(
                    f'reg.exe add "HKLM\\%HIVE%\\Control\\WMI\\Autologger\\{logger}" /v "Start" /t REG_DWORD /d "0" /f'
                )
            )
            if orig_start is not None:
                es_lines.append(
                    _reg_cmd(
                        f'reg.exe add "HKLM\\%HIVE%\\Control\\WMI\\Autologger\\{logger}" /v "Start" /t REG_DWORD /d "{orig_start}" /f'
                    )
                )

    # 6. IFEO Executable Blocks
    ifeo_count = 0
    if plan.ifeo_block_exes:
        ds_lines.append('if defined SOFTWARE_HIVE (')
        es_lines.append('if defined SOFTWARE_HIVE (')
        for exe in sorted(plan.ifeo_block_exes, key=str.lower):
            ifeo_count += 1
            orig_dbg = get_ifeo_debugger(exe)
            ds_lines.append(f'    taskkill /f /im "{exe}" >nul 2>&1')
            ds_lines.append(
                f'    reg.exe add "HKLM\\%SOFTWARE_HIVE%\\Microsoft\\Windows NT\\CurrentVersion\\Image File Execution Options\\{exe}" '
                f'/v "Debugger" /t REG_SZ /d "systray.exe" /f >nul 2>&1 && set /a "OK_COUNT+=1" || set /a "FAIL_COUNT+=1"'
            )
            if orig_dbg is not None:
                es_lines.append(
                    f'    reg.exe add "HKLM\\%SOFTWARE_HIVE%\\Microsoft\\Windows NT\\CurrentVersion\\Image File Execution Options\\{exe}" '
                    f'/v "Debugger" /t REG_SZ /d "{orig_dbg}" /f >nul 2>&1'
                )
            else:
                es_lines.append(
                    f'    reg.exe delete "HKLM\\%SOFTWARE_HIVE%\\Microsoft\\Windows NT\\CurrentVersion\\Image File Execution Options\\{exe}" '
                    f'/v "Debugger" /f >nul 2>&1 && set /a "OK_COUNT+=1" || set /a "FAIL_COUNT+=1"'
                )
        ds_lines.append(')')
        es_lines.append(')')

    # 7. Background Apps, Telemetry & Edge Startup Boost Tweaks
    if plan.apply_privacy_tweaks:
        tweaks: list[tuple[str, str, str, str]] = [
            (r"Policies\Microsoft\Windows\DataCollection", "AllowTelemetry", "REG_DWORD", "0"),
            (r"Policies\Microsoft\Windows\AppPrivacy", "LetAppsRunInBackground", "REG_DWORD", "2"),
            (r"Policies\Microsoft\Windows\CloudContent", "DisableWindowsConsumerFeatures", "REG_DWORD", "1"),
            (r"Policies\Microsoft\Windows\WindowsCopilot", "TurnOffWindowsCopilot", "REG_DWORD", "1"),
            (r"Policies\Microsoft\Dsh", "AllowNewsAndInterests", "REG_DWORD", "0"),
            (r"Policies\Microsoft\Edge", "StartupBoostEnabled", "REG_DWORD", "0"),
            (r"Policies\Microsoft\Edge", "BackgroundModeEnabled", "REG_DWORD", "0"),
            (r"Microsoft\Windows\CurrentVersion\Policies\System", "EnableFirstLogonAnimation", "REG_DWORD", "0"),
        ]
        ds_lines.append('if defined SOFTWARE_HIVE (')
        es_lines.append('if defined SOFTWARE_HIVE (')
        for subkey, val_name, reg_type, new_val in tweaks:
            orig = read_value_with_type(f"SOFTWARE\\{subkey}", val_name)
            ds_lines.append(
                f'    reg.exe add "HKLM\\%SOFTWARE_HIVE%\\{subkey}" /v "{val_name}" /t {reg_type} /d "{new_val}" /f >nul 2>&1'
            )
            if orig is not None:
                es_lines.append(
                    f'    reg.exe add "HKLM\\%SOFTWARE_HIVE%\\{subkey}" /v "{val_name}" /t {reg_type} /d "{orig[0]}" /f >nul 2>&1'
                )
            else:
                es_lines.append(
                    f'    reg.exe delete "HKLM\\%SOFTWARE_HIVE%\\{subkey}" /v "{val_name}" /f >nul 2>&1'
                )
        ds_lines.append(')')
        es_lines.append(')')

    # 8. Scheduled Tasks
    task_count = 0
    if plan.disabled_tasks:
        ds_lines.append('if /i not "%SystemDrive%"=="X:" (')
        es_lines.append('if /i not "%SystemDrive%"=="X:" (')
        for task in sorted(plan.disabled_tasks):
            task_count += 1
            ds_lines.append(
                f'    schtasks /Change /TN "{task}" /Disable >nul 2>&1 && set /a "OK_COUNT+=1" || set /a "FAIL_COUNT+=1"'
            )
            es_lines.append(
                f'    schtasks /Change /TN "{task}" /Enable >nul 2>&1 && set /a "OK_COUNT+=1" || set /a "FAIL_COUNT+=1"'
            )
        ds_lines.append(')')
        es_lines.append(')')

    ds_full = [
        make_script_header("Services-Disable", auto_elevate_nsudo=True, needs_software_hive=needs_software_hive),
        *ds_lines,
        SCRIPT_FOOTER,
    ]
    es_full = [
        make_script_header("Services-Enable", auto_elevate_nsudo=True, needs_software_hive=needs_software_hive),
        *es_lines,
        SCRIPT_FOOTER,
    ]

    if build_root is None:
        build_root = os.path.join(base_dir, "build")
    build_dir = os.path.join(build_root, f"build-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
    os.makedirs(build_dir, exist_ok=True)

    ds_path = os.path.join(build_dir, "Services-Disable.bat")
    es_path = os.path.join(build_dir, "Services-Enable.bat")
    baseline_path = os.path.join(build_dir, "Services-Restore-Baseline.bat")

    with open(ds_path, "w", encoding="utf-8", newline="\r\n") as fh:
        fh.write("\n".join(ds_full) + "\n")
    with open(es_path, "w", encoding="utf-8", newline="\r\n") as fh:
        fh.write("\n".join(es_full) + "\n")

    baseline_content = generate_restore_script_from_snapshot(baseline_snap, only_changed=False)
    with open(baseline_path, "w", encoding="utf-8", newline="\r\n") as fh:
        fh.write(baseline_content + "\n")

    export_plan_to_ini(plan, os.path.join(build_dir, "lists_used.ini"), services_map=services_map)

    nsudo_src = find_nsudo_path(base_dir)
    if nsudo_src:
        shutil.copy2(nsudo_src, os.path.join(build_dir, "NSudoLG.exe"))

    return BuildResult(
        build_dir=build_dir,
        disable_script_path=ds_path,
        enable_script_path=es_path,
        baseline_script_path=baseline_path,
        services_disabled_count=svc_count,
        drivers_disabled_count=drv_count,
        tasks_disabled_count=task_count,
        autologgers_disabled_count=autologger_count,
        ifeo_blocked_count=ifeo_count,
        renamed_binaries_count=renamed_count,
        non_microsoft_disabled=sorted(non_ms, key=str.lower),
        unknown_vendor_disabled=sorted(unknown_vendor, key=str.lower),
    )


def generate_bisect_scripts(
    disabled_services: list[str],
    services_map: dict[str, ServiceInfo],
    out_dir: str,
) -> tuple[str, str]:
    """Generate Half-A / Half-B enable scripts for fast binary-search debugging."""
    os.makedirs(out_dir, exist_ok=True)
    sorted_svcs = sorted(disabled_services, key=str.lower)
    mid = max(1, len(sorted_svcs) // 2)
    halves = [
        ("Debug-Enable-Half-A.bat", sorted_svcs[:mid]),
        ("Debug-Enable-Half-B.bat", sorted_svcs[mid:]),
    ]
    paths: list[str] = []
    for filename, subset in halves:
        lines = [make_script_header(filename, auto_elevate_nsudo=True, needs_software_hive=False)]
        for svc in subset:
            info = services_map.get(svc.lower())
            orig_start = info.start_type if info and info.start_type is not None and info.start_type != 4 else 3
            lines.append(
                _reg_cmd(
                    f'reg.exe add "HKLM\\%HIVE%\\Services\\{svc}" /v "Start" /t REG_DWORD /d "{orig_start}" /f'
                )
            )
        lines.append(SCRIPT_FOOTER)
        path = os.path.join(out_dir, filename)
        with open(path, "w", encoding="utf-8", newline="\r\n") as fh:
            fh.write("\n".join(lines) + "\n")
        paths.append(path)
    return paths[0], paths[1]


def run_batch_script(script_path: str, base_dir: str | None = None) -> tuple[int, str]:
    """Execute a generated batch script non-interactively with NSudoLG if available."""
    nsudo = find_nsudo_path(base_dir or os.path.dirname(script_path))
    if nsudo:
        cmd = [nsudo, "-U:T", "-P:E", "-Wait", "cmd", "/c", f'"{script_path}" --ti-elevated --no-prompt']
    else:
        cmd = ["cmd", "/c", script_path, "--no-prompt"]
    res = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=120,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    output = (res.stdout or "") + ("\n" + res.stderr if res.stderr else "")
    return res.returncode, output.strip()
