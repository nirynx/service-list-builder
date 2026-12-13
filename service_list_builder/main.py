from __future__ import annotations

import argparse
import logging
import os
import sys

from consts import VERSION
from engine import (
    auto_resolve_dependencies,
    build_plan_from_ini,
    generate_scripts,
    run_batch_script,
    validate_dependencies,
)
from snapshot import (
    generate_restore_script_from_snapshot,
    load_baseline_snapshot,
)
from win32_utils import (
    collect_services_metadata,
    get_dependencies,
    is_admin,
)

LOG_CLI = logging.getLogger("CLI")


def _get_app_base_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="service-list-builder",
        description="INI-driven Windows Service, Driver, Task & Process Stripper (GUI + CLI)",
    )

    parser.add_argument("--gui", action="store_true", help="launch the interactive GUI (default when no CLI action is given)")
    parser.add_argument("--config", metavar="<config>", type=str, help="path to lists.ini config file")
    parser.add_argument("--get-dependencies", metavar="<service>", type=str, help="return the full dependency tree for a service")
    parser.add_argument("--restore-baseline", action="store_true", help="generate (and with --apply, run) baseline restore script")

    parser.add_argument("--disable-running", action="store_true", help="only disable services in the config that are currently running")
    parser.add_argument("--kernel-mode", action="store_true", help="include kernel-mode services with --get-dependencies")
    parser.add_argument("--disable-service-warning", action="store_true", help="suppress non-Microsoft services warning")
    parser.add_argument("--auto-resolve", action="store_true", help="automatically keep missing required dependencies")
    parser.add_argument("--svchost-merge", action="store_true", help="force SvcHostSplitThresholdInKB merging")
    parser.add_argument("--apply", action="store_true", help="execute the generated script immediately (requires Administrator)")

    args = parser.parse_args(argv)
    if args.kernel_mode and not args.get_dependencies:
        parser.error("--kernel-mode can only be used with --get-dependencies")
    if args.disable_running and not args.config:
        parser.error("--disable-running requires --config")
    return args


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(format="[%(name)s] %(levelname)s: %(message)s", level=logging.INFO)
    args = parse_args(argv)
    base_dir = _get_app_base_dir()

    no_cli_action = not any([args.config, args.get_dependencies, args.restore_baseline])
    if args.gui or no_cli_action:
        from gui import launch_gui
        return launch_gui(base_dir, initial_ini=args.config)

    print(f"service-list-builder Version {VERSION} - GPLv3\n")
    services_map = collect_services_metadata(include_company=True)

    if args.get_dependencies:
        target = args.get_dependencies.lower()
        if target not in services_map:
            LOG_CLI.error("%s does not exist as a service", args.get_dependencies)
            return 1
        info = services_map[target]
        deps = sorted(get_dependencies(info.name, args.kernel_mode, services_map), key=str.lower)
        if not deps:
            print(f"{info.name} has 0 dependencies")
        else:
            print(f"{info.name} depends on {', '.join(deps)}")
        return 0

    if args.restore_baseline:
        baseline = load_baseline_snapshot(base_dir)
        if baseline is None:
            LOG_CLI.error("No baseline_snapshot.json found in %s\\backups", base_dir)
            return 1
        out_dir = os.path.join(base_dir, "build", "restore-latest")
        os.makedirs(out_dir, exist_ok=True)
        restore_path = os.path.join(out_dir, "Services-Restore-Baseline.bat")
        with open(restore_path, "w", encoding="utf-8", newline="\r\n") as fh:
            fh.write(generate_restore_script_from_snapshot(baseline, services_map, only_changed=True) + "\n")
        LOG_CLI.info("Generated baseline restore script: %s", restore_path)
        if args.apply:
            if not is_admin():
                LOG_CLI.error("administrator privileges required for --apply")
                return 1
            code, out = run_batch_script(restore_path, base_dir)
            print(out)
            return code
        return 0

    if os.path.splitext(args.config)[1].lower() != ".ini":
        LOG_CLI.error("config must be a .ini file")
        return 1
    if not os.path.exists(args.config):
        LOG_CLI.error("config file %s not found", args.config)
        return 1

    plan = build_plan_from_ini(args.config, services_map, disable_running_only=args.disable_running)
    if args.svchost_merge:
        plan.svchost_merge = True

    if args.auto_resolve:
        for ch in auto_resolve_dependencies(plan, services_map):
            LOG_CLI.info("Auto-resolve: %s", ch)

    dep_report = validate_dependencies(plan, services_map)
    if dep_report.has_errors:
        for svc, missing in dep_report.missing_enabled_deps.items():
            LOG_CLI.error("%s depends on %s", svc, ", ".join(sorted(missing)))
        for dep, req_by in dep_report.required_by_active.items():
            LOG_CLI.error("%s is required by %s", dep, ", ".join(sorted(req_by)))
        LOG_CLI.info("Re-run with --auto-resolve or update your .ini to keep required dependencies.")
        return 1

    result = generate_scripts(plan, services_map, base_dir)

    if not (args.disable_service_warning or plan.disable_service_warning):
        non_ms_cnt = len(result.non_microsoft_disabled)
        unk_cnt = len(result.unknown_vendor_disabled)
        if non_ms_cnt + unk_cnt > 0:
            LOG_CLI.warning(
                "%d non-Microsoft and %d unknown-vendor services included in disable script. "
                "Use --disable-service-warning or set disable_service_warning = true in [settings].",
                non_ms_cnt,
                unk_cnt,
            )

    LOG_CLI.info(
        "Built scripts in %s (services=%d, drivers=%d, tasks=%d, autologgers=%d, ifeo=%d, renamed=%d)",
        result.build_dir,
        result.services_disabled_count,
        result.drivers_disabled_count,
        result.tasks_disabled_count,
        result.autologgers_disabled_count,
        result.ifeo_blocked_count,
        result.renamed_binaries_count,
    )

    if args.apply:
        if not is_admin():
            LOG_CLI.error("administrator privileges required for --apply")
            return 1
        code, out = run_batch_script(result.disable_script_path, base_dir)
        print(out)
        return code

    return 0


if __name__ == "__main__":
    sys.exit(main())
