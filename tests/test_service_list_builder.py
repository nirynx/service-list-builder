from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

PKG_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "service_list_builder"))
if PKG_DIR not in sys.path:
    sys.path.insert(0, PKG_DIR)

from catalog import BOOT_CRITICAL_USER_SERVICES, MINIMAL_CORE_WHITELIST
from engine import (
    BuildPlan,
    auto_resolve_dependencies,
    build_plan_from_ini,
    build_plan_from_ini_text,
    compute_effective_disable_set,
    export_plan_to_ini,
    generate_bisect_scripts,
    generate_scripts,
    validate_dependencies,
)
from snapshot import (
    generate_restore_script_from_snapshot,
    load_baseline_snapshot,
    save_baseline_if_missing,
)
from win32_utils import ServiceInfo, get_dependencies


def _make_mock_services() -> dict[str, ServiceInfo]:
    items = [
        ServiceInfo("RpcSs", "Remote Procedure Call", "", 0x20, 2, r"C:\Windows\System32\svchost.exe", None, "Microsoft Corporation", True, ["DcomLaunch", "RpcEptMapper"], True, 500),
        ServiceInfo("DcomLaunch", "DCOM Server Process Launcher", "", 0x20, 2, r"C:\Windows\System32\svchost.exe", None, "Microsoft Corporation", True, [], True, 500),
        ServiceInfo("RpcEptMapper", "RPC Endpoint Mapper", "", 0x20, 2, r"C:\Windows\System32\svchost.exe", None, "Microsoft Corporation", True, [], True, 500),
        ServiceInfo("Dhcp", "DHCP Client", "", 0x20, 2, r"C:\Windows\System32\svchost.exe", None, "Microsoft Corporation", True, ["nsi", "Afd"], True, 900),
        ServiceInfo("nsi", "Network Store Interface", "", 0x20, 2, r"C:\Windows\System32\svchost.exe", None, "Microsoft Corporation", True, ["nsiproxy"], True, 900),
        ServiceInfo("Audiosrv", "Windows Audio", "", 0x20, 2, r"C:\Windows\System32\svchost.exe", None, "Microsoft Corporation", True, ["AudioEndpointBuilder", "RpcSs"], True, 1200),
        ServiceInfo("AudioEndpointBuilder", "Audio Endpoint Builder", "", 0x20, 2, r"C:\Windows\System32\svchost.exe", None, "Microsoft Corporation", True, [], True, 1200),
        ServiceInfo("DiagTrack", "Connected User Experiences and Telemetry", "", 0x10, 2, r"C:\Windows\System32\svchost.exe", None, "Microsoft Corporation", True, ["RpcSs"], True, 1500),
        ServiceInfo("WSearch", "Windows Search", "", 0x10, 2, r"C:\Windows\System32\SearchIndexer.exe", None, "Microsoft Corporation", True, ["RpcSs"], True, 1600),
        ServiceInfo("AlreadyOffSvc", "Already Disabled Service", "", 0x10, 4, r"C:\Windows\System32\svchost.exe", None, "Microsoft Corporation", True, ["DiagTrack"], False, 0),
        ServiceInfo("NvContainerLocalSystem", "NVIDIA Display Container LS", "", 0x10, 2, r"C:\Program Files\NVIDIA\nvcontainer.exe", None, "NVIDIA Corporation", False, [], True, 2100),
        ServiceInfo("CDPUserSvc", "Connected Devices Platform User Service", "", 0x60, 2, r"C:\Windows\System32\svchost.exe", None, "Microsoft Corporation", True, [], False, 0),
        ServiceInfo("Ndu", "Windows Network Data Usage Monitoring Driver", "", 0x1, 2, r"system32\drivers\Ndu.sys", None, "Microsoft Corporation", True, [], True, 0),
        ServiceInfo("rdyboost", "ReadyBoost", "", 0x1, 0, r"system32\drivers\rdyboost.sys", None, "Microsoft Corporation", True, [], True, 0),
        ServiceInfo("Afd", "Ancillary Function Driver", "", 0x1, 1, r"system32\drivers\afd.sys", None, "Microsoft Corporation", True, [], True, 0),
        ServiceInfo("nsiproxy", "NSI Proxy Service Driver", "", 0x1, 1, r"system32\drivers\nsiproxy.sys", None, "Microsoft Corporation", True, [], True, 0),
        ServiceInfo("OrphanDepSvc", "Service With Missing Dep Type", "", 0x10, 3, None, None, None, None, ["NonExistentDep"], False, 0),
    ]
    return {s.name.lower(): s for s in items}


class TestServiceListBuilder(unittest.TestCase):
    def test_get_dependencies_null_safe_and_deduped(self) -> None:
        svcs = _make_mock_services()
        deps_user = get_dependencies("OrphanDepSvc", kernel_mode=False, services_map=svcs)
        deps_all = get_dependencies("OrphanDepSvc", kernel_mode=True, services_map=svcs)
        self.assertEqual(deps_user, set())
        self.assertEqual(deps_all, {"NonExistentDep"})

    def test_already_disabled_service_does_not_block_dependency_disable(self) -> None:
        svcs = _make_mock_services()
        plan = BuildPlan(disabled_services={"DiagTrack"})
        report = validate_dependencies(plan, svcs)
        self.assertFalse(report.has_errors)

    def test_whitelist_dependency_validation_and_auto_resolve(self) -> None:
        svcs = _make_mock_services()
        plan = BuildPlan(enabled_services={"Audiosrv", "RpcSs", "DcomLaunch", "RpcEptMapper"})
        report = validate_dependencies(plan, svcs)
        self.assertTrue(report.has_errors)
        self.assertIn("Audiosrv", report.missing_enabled_deps)
        self.assertIn("AudioEndpointBuilder", report.missing_enabled_deps["Audiosrv"])

        changes = auto_resolve_dependencies(plan, svcs)
        self.assertTrue(changes)
        self.assertFalse(validate_dependencies(plan, svcs).has_errors)

    def test_boot_critical_locked_unless_expert_unlock(self) -> None:
        svcs = _make_mock_services()
        plan = BuildPlan(disabled_services={"RpcSs", "DiagTrack"}, expert_unlock=False)
        eff = compute_effective_disable_set(plan, svcs)
        self.assertIn("DiagTrack", eff)
        self.assertNotIn("RpcSs", eff)

        plan.expert_unlock = True
        eff_unlocked = compute_effective_disable_set(plan, svcs)
        self.assertIn("RpcSs", eff_unlocked)

    def test_minimal_core_whitelist_never_disables_boot_critical(self) -> None:
        svcs = _make_mock_services()
        plan = BuildPlan(enabled_services=set(MINIMAL_CORE_WHITELIST) & {s.name for s in svcs.values()})
        auto_resolve_dependencies(plan, svcs)
        eff = compute_effective_disable_set(plan, svcs)
        for crit in BOOT_CRITICAL_USER_SERVICES:
            self.assertNotIn(crit, eff)
        self.assertIn("DiagTrack", eff)

    def test_ini_roundtrip_and_raw_text_parsing(self) -> None:
        svcs = _make_mock_services()
        plan = BuildPlan(
            enabled_services={"RpcSs", "DcomLaunch", "RpcEptMapper"},
            disabled_services={"Ndu"},
            disabled_tasks={r"\MyTask"},
            disabled_autologgers={"Telemetry"},
            ifeo_block_exes={"CompatTelRunner.exe"},
            rename_binaries={r"\Windows\System32\CompatTelRunner.exe"},
            svchost_merge=True,
            apply_privacy_tweaks=True,
            disable_running_only=True,
            disable_service_warning=True,
        )
        with tempfile.TemporaryDirectory() as tmp:
            ini_path = os.path.join(tmp, "lists.ini")
            export_plan_to_ini(plan, ini_path, services_map=svcs)
            loaded = build_plan_from_ini(ini_path, svcs)
            self.assertEqual(loaded.enabled_services, plan.enabled_services)
            self.assertEqual(loaded.disabled_services, plan.disabled_services)
            self.assertEqual(loaded.disabled_tasks, plan.disabled_tasks)
            self.assertEqual(loaded.disabled_autologgers, plan.disabled_autologgers)
            self.assertEqual(loaded.ifeo_block_exes, plan.ifeo_block_exes)
            self.assertEqual(loaded.rename_binaries, plan.rename_binaries)
            self.assertTrue(loaded.svchost_merge)
            self.assertTrue(loaded.apply_privacy_tweaks)
            self.assertTrue(loaded.disable_running_only)
            self.assertTrue(loaded.disable_service_warning)

            with open(ini_path, "r", encoding="utf-8") as fh:
                raw_text = fh.read()
            loaded_raw = build_plan_from_ini_text(raw_text, svcs)
            self.assertEqual(loaded_raw.enabled_services, plan.enabled_services)

    def test_baseline_snapshot_is_immutable(self) -> None:
        svcs = _make_mock_services()
        with tempfile.TemporaryDirectory() as tmp:
            with patch("snapshot.get_class_filters", return_value={"{guid}": {"LowerFilters": ["fvevol", "rdyboost"]}}), \
                 patch("snapshot.get_svchost_split_threshold", return_value=3670016), \
                 patch("snapshot.get_autologgers", return_value={"Telemetry": 1}), \
                 patch("snapshot.get_ifeo_debugger", return_value=None):
                snap1, created1 = save_baseline_if_missing(tmp, svcs, include_tasks=False)
                self.assertTrue(created1)
                self.assertEqual(snap1.services["DiagTrack"], 2)

                svcs["diagtrack"].start_type = 4
                snap2, created2 = save_baseline_if_missing(tmp, svcs, include_tasks=False)
                self.assertFalse(created2)
                self.assertEqual(snap2.services["DiagTrack"], 2)

                loaded = load_baseline_snapshot(tmp)
                self.assertIsNotNone(loaded)
                restore_script = generate_restore_script_from_snapshot(loaded, svcs, only_changed=True)
                self.assertIn('Services\\DiagTrack" /v "Start" /t REG_DWORD /d "2"', restore_script)
                self.assertIn('SvcHostSplitThresholdInKB" /t REG_DWORD /d "3670016"', restore_script)

    def test_generate_scripts_from_ini_and_bisect(self) -> None:
        svcs = _make_mock_services()
        ini_text = """
[enabled_services]
RpcSs
DcomLaunch
RpcEptMapper
Audiosrv
AudioEndpointBuilder
Dhcp
nsi

[disabled_drivers]
Ndu
rdyboost

[disabled_autologgers]
Telemetry

[ifeo_block]
CompatTelRunner.exe

[settings]
svchost_merge = true
apply_privacy_tweaks = true
"""
        plan = build_plan_from_ini_text(ini_text, svcs)
        with tempfile.TemporaryDirectory() as tmp:
            with patch("engine.get_class_filters", return_value={"{71a27cdd}": {"LowerFilters": ["fvevol", "rdyboost"]}}), \
                 patch("engine.get_svchost_split_threshold", return_value=3670016), \
                 patch("engine.get_autologgers", return_value={"Telemetry": 1}), \
                 patch("engine.get_ifeo_debugger", return_value=None), \
                 patch("engine.read_value_with_type", return_value=None), \
                 patch("snapshot.get_class_filters", return_value={"{71a27cdd}": {"LowerFilters": ["fvevol", "rdyboost"]}}), \
                 patch("snapshot.get_svchost_split_threshold", return_value=3670016), \
                 patch("snapshot.get_autologgers", return_value={"Telemetry": 1}), \
                 patch("snapshot.get_ifeo_debugger", return_value=None):
                res = generate_scripts(plan, svcs, tmp)

            self.assertTrue(os.path.isfile(res.disable_script_path))
            self.assertTrue(os.path.isfile(res.enable_script_path))
            self.assertTrue(os.path.isfile(res.baseline_script_path))

            with open(res.disable_script_path, "r", encoding="utf-8") as fh:
                ds_txt = fh.read()
            self.assertIn('Services\\DiagTrack" /v "Start" /t REG_DWORD /d "4"', ds_txt)
            self.assertIn('LowerFilters" /t REG_MULTI_SZ /d "fvevol"', ds_txt)
            self.assertIn('SvcHostSplitThresholdInKB', ds_txt)
            self.assertIn('reg unload "HKLM\\tempSYSTEM"', ds_txt)
            self.assertNotIn('SOFTWARE\\SOFTWARE', ds_txt)

            p1, p2 = generate_bisect_scripts(["DiagTrack", "WSearch", "Ndu", "rdyboost"], svcs, os.path.join(tmp, "bisect"))
            self.assertTrue(os.path.isfile(p1))
            self.assertTrue(os.path.isfile(p2))


if __name__ == "__main__":
    unittest.main(verbosity=2)
