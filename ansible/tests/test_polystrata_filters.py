#!/usr/bin/env python3
"""Local contract tests for the PolyStrata Ansible deployment logic."""

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILTER_PATH = ROOT / "tests" / "filter_plugins" / "polystrata_filters.py"
FIXTURES = ROOT / "tests" / "fixtures"

spec = importlib.util.spec_from_file_location("polystrata_filters", FILTER_PATH)
assert spec and spec.loader
filters = importlib.util.module_from_spec(spec)
spec.loader.exec_module(filters)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class GuestAgentTests(unittest.TestCase):
    def test_static_running_is_accepted(self) -> None:
        service = {"state": "running", "status": "static"}
        self.assertTrue(filters.guest_agent_accepted(service))

    def test_enabled_running_is_accepted(self) -> None:
        self.assertTrue(
            filters.guest_agent_accepted({"state": "running", "status": "enabled"})
        )

    def test_stopped_or_missing_is_rejected(self) -> None:
        self.assertFalse(
            filters.guest_agent_accepted({"state": "stopped", "status": "static"})
        )
        self.assertFalse(filters.guest_agent_accepted(None))

    def test_captured_systemctl_shape(self) -> None:
        fields = dict(
            line.split("=", 1)
            for line in fixture("guest_agent_static_running.txt").splitlines()
        )
        self.assertEqual(fields["ActiveState"], "active")
        self.assertEqual(fields["SubState"], "running")
        self.assertEqual(fields["UnitFileState"], "static")


class MemoryTests(unittest.TestCase):
    def test_configured_and_usable_memory_are_distinct(self) -> None:
        result = filters.memory_assessment(32797192, 32 * 1024**3, 32)
        self.assertTrue(result["configured_ok"])
        self.assertFalse(result["usable_ok"])
        self.assertEqual(result["configured_gib"], 32.0)
        self.assertLess(result["usable_gib"], 32.0)

    def test_kernel_reserved_memory_is_visible(self) -> None:
        result = filters.memory_assessment(16 * 1024**2, 32 * 1024**3, 32)
        self.assertTrue(result["configured_ok"])
        self.assertFalse(result["usable_ok"])

    def test_fixture_memtotal(self) -> None:
        line = next(
            line for line in fixture("meminfo.txt").splitlines() if line.startswith("MemTotal:")
        )
        kib = int(line.split()[1])
        self.assertEqual(kib, 32797192)


class DiskTests(unittest.TestCase):
    def test_actual_bytes_and_deficit(self) -> None:
        result = filters.disk_assessment(100485087232, 81_400_000_000)
        self.assertTrue(result["ok"])
        self.assertEqual(result["deficit_bytes"], 0)

    def test_measured_deficit_is_reported(self) -> None:
        result = filters.disk_assessment(60_000_000_000, 81_400_000_000)
        self.assertFalse(result["ok"])
        self.assertEqual(result["deficit_bytes"], 21_400_000_000)


class NvidiaTests(unittest.TestCase):
    def test_full_vram_value_is_parsed(self) -> None:
        rows = filters.nvidia_gpu_rows(fixture("nvidia_smi_p40.csv"))
        self.assertEqual(rows[0]["memory_mib"], 24576)
        self.assertEqual(rows[0]["driver_major"], 580)
        self.assertEqual(rows[0]["compute_capability"], "6.1")

    def test_actual_lspci_field_is_parsed(self) -> None:
        self.assertEqual(
            filters.pci_kernel_driver(fixture("lspci_nvidia.txt")), "nvidia"
        )

    def test_no_active_driver_is_none(self) -> None:
        output = fixture("lspci_nvidia.txt").replace(
            "Kernel driver in use: nvidia", "Kernel modules: nvidiafb"
        )
        self.assertIsNone(filters.pci_kernel_driver(output))


class ArtifactTests(unittest.TestCase):
    def test_absent_directories_report_missing_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state = filters.artifact_state(
                {
                    "engine": str(Path(directory) / "engine-cuda12" / "strata"),
                    "metadata": str(Path(directory) / "engine-cuda12" / "BUILD.json"),
                }
            )
        self.assertEqual(state, {"engine": False, "metadata": False})

    def test_existing_and_missing_model_artifacts(self) -> None:
        expected = {"one.gguf": "aaa", "two.gguf": "bbb"}
        self.assertFalse(
            filters.model_artifacts_valid(
                {"one.gguf": True, "two.gguf": False},
                {"one.gguf": "aaa"},
                expected,
            )
        )
        self.assertFalse(
            filters.model_artifacts_valid(
                {"one.gguf": True, "two.gguf": True},
                {"one.gguf": "aaa", "two.gguf": "wrong"},
                expected,
            )
        )
        self.assertTrue(
            filters.model_artifacts_valid(
                {"one.gguf": True, "two.gguf": True},
                {"one.gguf": "aaa", "two.gguf": "bbb"},
                expected,
            )
        )


class InstallationDecisionTests(unittest.TestCase):
    def test_first_run_requires_engine_then_model_and_config(self) -> None:
        decision = filters.installation_decision("sha", "sha", False, False, False)
        self.assertTrue(decision["install_engine_required"])
        self.assertFalse(decision["install_model_required"])

        decision = filters.installation_decision("sha", "sha", True, False, False)
        self.assertFalse(decision["install_engine_required"])
        self.assertTrue(decision["install_model_required"])

        decision = filters.installation_decision("sha", "sha", True, False, True)
        self.assertTrue(decision["install_config_required"])

    def test_second_run_requires_no_installation(self) -> None:
        decision = filters.installation_decision("sha", "sha", True, True, True)
        self.assertFalse(decision["reinstall_required"])
        self.assertFalse(decision["install_engine_required"])
        self.assertFalse(decision["install_model_required"])
        self.assertFalse(decision["install_config_required"])

    def test_wrong_source_requires_reinstall(self) -> None:
        decision = filters.installation_decision("old", "sha", True, True, True)
        self.assertTrue(decision["reinstall_required"])


class ServiceDecisionTests(unittest.TestCase):
    def test_runtime_change_requires_restart(self) -> None:
        self.assertTrue(filters.service_restart_required(["engine"]))
        self.assertTrue(filters.service_restart_required(["model_config"]))
        self.assertTrue(filters.service_restart_required(["systemd_unit"]))

    def test_non_runtime_change_does_not_require_restart(self) -> None:
        self.assertFalse(filters.service_restart_required(["model_marker"]))
        self.assertFalse(filters.service_restart_required([]))


class NvidiaRebootTests(unittest.TestCase):
    def test_reboot_only_after_package_change_without_ready_driver(self) -> None:
        self.assertTrue(filters.nvidia_reboot_required(True, False))
        self.assertFalse(filters.nvidia_reboot_required(False, False))
        self.assertFalse(filters.nvidia_reboot_required(True, True))


class ContractFixtureTests(unittest.TestCase):
    def test_engine_metadata_contract(self) -> None:
        metadata = json.loads(fixture("engine_build_valid.json"))
        self.assertEqual(metadata["source"], "local")
        self.assertEqual(metadata["toolkit"], 12)
        self.assertEqual(metadata["archs"], [61])

    def test_model_config_contract(self) -> None:
        config = json.loads(fixture("model_config_valid.json"))
        self.assertEqual(config["cuda"], 12)
        self.assertEqual(config["port"], 8080)
        self.assertTrue(config["exe"].endswith("/engine-cuda12/strata"))


if __name__ == "__main__":
    unittest.main()
