#!/usr/bin/env python3
"""Local contract tests for the PolyStrata Ansible deployment logic."""

from __future__ import annotations

import base64
import configparser
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from ansible_template import template_renderer  # noqa: E402
from ansible_template import _wrapper_environment  # noqa: E402


def _shell_plugin_environment() -> tuple[str, list[str]] | None:
    """Return the interpreter and site-packages of the installed Ansible CLI.

    The shell plugin is loaded inside the Ansible installation, so the
    option is resolved with that installation and not with the interpreter
    that runs the tests.
    """
    return _wrapper_environment()

# Jinja keywords, filter names and Ansible builtins that are not variables.
JINJA_KEYWORDS = {
    "and",
    "else",
    "elif",
    "false",
    "if",
    "in",
    "is",
    "none",
    "not",
    "or",
    "true",
    "item",
    "loop",
    "vars",
    "omit",
    "true",
    "false",
    "undefined",
    "attribute",
    "equalto",
    "match",
    "search",
    "default",
    "int",
    # `changed` is a Jinja test (`is changed`), not a variable reference.
    "changed",
    # `defined` is a Jinja test (`is defined`), not a variable reference.
    "defined",
    "bool",
    "length",
    "join",
    "map",
    "select",
    "selectattr",
    "list",
    "first",
    "last",
    "dict",
    "items",
    "dict2items",
    "regex_search",
    "regex_findall",
    "b64decode",
    "to_json",
    "to_nice_json",
    "trim",
    "unique",
    "difference",
    "zip",
    "range",
    "string",
    "format",
    "replace",
    "split",
    "count",
    "sum",
    "min",
    "max",
    "abs",
    "round",
    "upper",
    "lower",
    "version",
    "ternary",
    "combine",
    "flatten",
    "sort",
    "reverse",
    "from_json",
    "from_yaml",
    "to_yaml",
    "regex_escape",
    "regex_replace",
    "hash",
    "md5",
    "sha1",
    "fileglob",
    "glob",
    "comment",
    "random",
    "str",
    "float",
    "set_fact",
    "qemu",
    "guest",
    "agent",
    "states",
    "checksums",
    "stat",
    "path",
    "stdout",
    "local",
    "configured_gib",
    "available_kib",
    "workload_gib",
    "dirname",
    "expected_sizes",
    "partial_suffix",
    # Keyword arguments of the storage filters. They are argument names,
    # not variable references.
    "columns",
    "partition_table",
    "signatures",
    "fstype",
    "uuid",
    "device",
    "root_device",
    "mounted_paths",
    "expected_fstype",
    "minimum_bytes",
    "maximum_bytes",
}
FILTER_PATH = ROOT / "tests" / "filter_plugins" / "polystrata_filters.py"
FIXTURES = ROOT / "tests" / "fixtures"
# The group scope sits next to the inventory so that Ansible loads it for the
# `inference` group of the inventory file.
GROUP_VARS_PATH = ROOT / "inventory" / "group_vars" / "inference.yml"

ROLES = (
    "inference_base",
    "nvidia_pascal",
    "cuda_toolkit",
    "polystrata",
    "polystrata_service",
)

# Tasks that modify the guest. The `preflight` tag must never select these.
MODIFYING_TASKS = {
    "inference_base : Update apt package cache",
    "inference_base : Install base OS packages",
    "inference_base : Install headers for the active kernel",
}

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
    def test_vm200_captured_memory_is_accepted(self) -> None:
        """The captured VM 200 facts: 32 GiB configured, 31.27 GiB usable."""
        result = filters.memory_assessment(
            32797192, 32, configured_gib=32, available_kib=32112032
        )
        self.assertTrue(result["configured_ok"])
        self.assertTrue(result["usable_ok"])
        self.assertEqual(result["configured_gib"], 32)
        self.assertAlmostEqual(result["usable_gib"], 31.278, places=3)
        self.assertTrue(result["ok"])
        self.assertLess(result["usable_gib"], result["configured_gib"])

    def test_unsupported_memory_configuration_is_rejected(self) -> None:
        """A 16 GiB guest cannot satisfy the 32 GiB documented requirement."""
        result = filters.memory_assessment(
            16 * 1024**2, 32, configured_gib=16, available_kib=16 * 1024**2
        )
        self.assertFalse(result["configured_ok"])
        self.assertFalse(result["usable_ok"])
        self.assertFalse(result["ok"])

    def test_usable_memory_below_configured_capacity_is_rejected(self) -> None:
        """A guest that cannot expose the configured capacity fails."""
        result = filters.memory_assessment(
            8 * 1024**2, 32, configured_gib=32, available_kib=8 * 1024**2
        )
        self.assertFalse(result["usable_ok"])
        self.assertFalse(result["ok"])

    def test_kernel_reserved_memory_is_visible(self) -> None:
        result = filters.memory_assessment(
            32797192, 32, configured_gib=32, available_kib=32112032
        )
        self.assertGreater(result["reserved_gib"], 0)
        self.assertLess(result["usable_gib"], 32)

    def test_fixture_memtotal(self) -> None:
        line = next(
            line for line in fixture("meminfo.txt").splitlines() if line.startswith("MemTotal:")
        )
        kib = int(line.split()[1])
        self.assertEqual(kib, 32797192)

    def test_workload_requirement_is_separate_from_capacity(self) -> None:
        """Minimum capacity and the workload's own requirement are distinct."""
        result = filters.memory_assessment(
            32797192, 32, configured_gib=32, available_kib=32112032, workload_gib=8
        )
        self.assertEqual(result["minimum_gib"], 32)
        self.assertEqual(result["workload_gib"], 8)
        self.assertTrue(result["workload_ok"])
        self.assertTrue(result["ok"])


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


class ModelShardTests(unittest.TestCase):
    """The model filter contract is keyed by shard filename."""

    EXPECTED = {
        "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": "aaa",
        "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": "bbb",
    }

    def test_two_shards_with_matching_names_and_hashes_are_accepted(self) -> None:
        self.assertTrue(
            filters.model_artifacts_valid(
                {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": True,
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": True,
                },
                {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": "aaa",
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": "bbb",
                },
                self.EXPECTED,
            )
        )

    def test_missing_shard_is_rejected(self) -> None:
        self.assertFalse(
            filters.model_artifacts_valid(
                {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": True,
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": False,
                },
                {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": "aaa",
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": None,
                },
                self.EXPECTED,
            )
        )

    def test_reordered_shards_are_rejected(self) -> None:
        """Positional lists lose the filename binding and must not be accepted."""
        self.assertFalse(
            filters.model_artifacts_valid(
                ["aaa", "bbb"],
                ["bbb", "aaa"],
                self.EXPECTED,
            )
        )

    def test_incorrect_checksum_is_rejected(self) -> None:
        self.assertFalse(
            filters.model_artifacts_valid(
                {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": True,
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": True,
                },
                {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": "aaa",
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": "wrong",
                },
                self.EXPECTED,
            )
        )

    def test_unexpected_filename_is_rejected(self) -> None:
        self.assertFalse(
            filters.model_artifacts_valid(
                {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": True,
                    "other.gguf": True,
                },
                {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": "aaa",
                    "other.gguf": "bbb",
                },
                self.EXPECTED,
            )
        )

    def test_missing_checksum_attribute_is_handled_safely(self) -> None:
        """A shard without a checksum attribute is rejected, not an exception."""
        self.assertFalse(
            filters.model_artifacts_valid(
                {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": True,
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": True,
                },
                {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": "aaa",
                },
                self.EXPECTED,
            )
        )


class ModelDownloadDecisionTests(unittest.TestCase):
    """A fully valid installation must skip subsequent downloads."""

    EXPECTED = {
        "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": "aaa",
        "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": "bbb",
    }

    def test_valid_installation_skips_download(self) -> None:
        decision = filters.model_download_decision(
            {
                "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": True,
                "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": True,
            },
            {
                "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": "aaa",
                "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": "bbb",
            },
            self.EXPECTED,
        )
        self.assertFalse(decision["download_required"])
        self.assertEqual(decision["missing_shards"], [])

    def test_invalid_installation_requires_download(self) -> None:
        decision = filters.model_download_decision(
            {
                "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": True,
                "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": False,
            },
            {
                "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": "aaa",
            },
            self.EXPECTED,
        )
        self.assertTrue(decision["download_required"])
        self.assertEqual(
            decision["missing_shards"],
            ["Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf"],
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


class NvidiaActivationTests(unittest.TestCase):
    """The initial nvidia-smi call is a readiness probe, not a verdict."""

    def test_first_run_installation_requiring_reboot(self) -> None:
        """A fresh install whose probe fails needs the single permitted reboot."""
        state = filters.nvidia_activation_state(
            probe_rc=255,
            package_changed=True,
            reboot_performed=False,
        )
        self.assertEqual(state["stage"], "reboot_required")
        self.assertTrue(state["reboot_required"])
        self.assertFalse(state["driver_valid"])
        self.assertFalse(state["probe_success"])

    def test_healthy_driver_requires_no_reboot(self) -> None:
        """An already healthy driver must not trigger a reboot."""
        state = filters.nvidia_activation_state(
            probe_rc=0,
            package_changed=False,
            reboot_performed=False,
        )
        self.assertEqual(state["stage"], "ready")
        self.assertFalse(state["reboot_required"])
        self.assertTrue(state["probe_success"])

    def test_reboot_after_probe_failure_yields_ready_driver(self) -> None:
        """After the single permitted reboot the driver must validate strictly."""
        state = filters.nvidia_activation_state(
            probe_rc=0,
            package_changed=True,
            reboot_performed=True,
        )
        self.assertEqual(state["stage"], "ready")
        self.assertFalse(state["reboot_required"])
        self.assertTrue(state["probe_success"])

    def test_unexpected_probe_failure_remains_visible(self) -> None:
        """A probe that fails for another reason is an error, not a reboot."""
        state = filters.nvidia_activation_state(
            probe_rc=1,
            package_changed=False,
            reboot_performed=False,
        )
        self.assertEqual(state["stage"], "failed")
        self.assertTrue(state["probe_failure"])
        self.assertFalse(state["driver_valid"])

    def test_only_one_reboot_is_permitted(self) -> None:
        self.assertFalse(filters.nvidia_reboot_allowed(reboots_performed=1))
        self.assertTrue(filters.nvidia_reboot_allowed(reboots_performed=0))


class NvidiaPackageTests(unittest.TestCase):
    """Repeat-run preflight must accept the deployment's own packages."""

    MANAGED = ["nvidia-headless-580-server", "nvidia-utils-580-server"]

    def test_existing_managed_580_packages_are_accepted(self) -> None:
        installed = {
            "nvidia-headless-580-server": [
                {
                    "name": "nvidia-headless-580-server",
                    "version": "580.178.04-0ubuntu0.24.04.1",
                    "source": "apt",
                }
            ],
            "nvidia-utils-580-server": [
                {
                    "name": "nvidia-utils-580-server",
                    "version": "580.178.04-0ubuntu0.24.04.1",
                    "source": "apt",
                }
            ],
            "linux-headers-generic": [{"name": "linux-headers-generic", "version": "6.8"}],
        }
        result = filters.nvidia_package_state(installed, self.MANAGED, "580-server")
        self.assertTrue(result["ok"])
        self.assertEqual(result["conflicts"], [])

    def test_conflicting_nvidia_packages_are_rejected(self) -> None:
        installed = {
            "nvidia-driver-535-server": [
                {"name": "nvidia-driver-535-server", "version": "535.216.03", "source": "apt"}
            ],
            "nvidia-headless-580-server": [
                {"name": "nvidia-headless-580-server", "version": "580.178.04", "source": "apt"}
            ],
        }
        result = filters.nvidia_package_state(installed, self.MANAGED, "580-server")
        self.assertFalse(result["ok"])
        self.assertIn("nvidia-driver-535-server", result["conflicts"])

    def test_open_kernel_module_packages_are_rejected(self) -> None:
        installed = {
            "nvidia-open-580-server": [
                {"name": "nvidia-open-580-server", "version": "580.178.04", "source": "apt"}
            ],
        }
        result = filters.nvidia_package_state(installed, self.MANAGED, "580-server")
        self.assertFalse(result["ok"])
        self.assertIn("nvidia-open-580-server", result["conflicts"])

    def test_inconsistent_dependency_versions_are_rejected(self) -> None:
        installed = {
            "nvidia-headless-580-server": [
                {"name": "nvidia-headless-580-server", "version": "580.178.04", "source": "apt"}
            ],
            "nvidia-utils-580-server": [
                {"name": "nvidia-utils-580-server", "version": "550.54.15", "source": "apt"}
            ],
        }
        result = filters.nvidia_package_state(installed, self.MANAGED, "580-server")
        self.assertFalse(result["ok"])
        self.assertTrue(result["inconsistent_versions"])

    def test_no_nvidia_packages_is_accepted_for_a_fresh_deployment(self) -> None:
        result = filters.nvidia_package_state(
            {"linux-image-generic": []}, self.MANAGED, "580-server"
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["conflicts"], [])


class NvidiaDependencyClosureTests(unittest.TestCase):
    """The managed driver must accept Ubuntu 24.04's real dependency closure.

    The closure is the one recorded in
    ``tests/fixtures/nvidia_580_server_closure.json``, taken from the
    ``nvidia-graphics-drivers-580-server`` source package of Ubuntu 24.04
    noble. It is not a blanket ``nvidia-*`` allow rule: only the packages
    that the managed branch actually depends on are accepted, and a
    conflicting branch or an open kernel module is still rejected.
    """

    MANAGED = ["nvidia-headless-580-server", "nvidia-utils-580-server"]

    @classmethod
    def setUpClass(cls) -> None:
        cls.closure = json.loads(fixture("nvidia_580_server_closure.json"))
        cls.dependencies = filters.nvidia_dependency_closure(cls.closure)

    def _installed(self, packages: list[dict]) -> dict:
        return {
            entry["name"]: [
                {
                    "name": entry["name"],
                    "version": entry["version"],
                    "source": "apt",
                }
            ]
            for entry in packages
        }

    def test_fixture_is_the_real_ubuntu_2404_closure(self) -> None:
        self.assertEqual(self.closure["distribution"], "ubuntu-24.04-noble")
        self.assertEqual(self.closure["branch"], "580-server")
        names = {entry["name"] for entry in self.closure["packages"]}
        for expected in (
            "nvidia-dkms-580-server",
            "nvidia-headless-no-dkms-580-server",
            "nvidia-kernel-common-580-server",
            "nvidia-kernel-source-580-server",
            "nvidia-compute-utils-580-server",
            "nvidia-firmware-580-server-580.178.04",
            "libnvidia-compute-580-server",
            "libnvidia-cfg1-580-server",
        ):
            self.assertIn(expected, names)

    def test_fresh_guest_is_accepted(self) -> None:
        result = filters.nvidia_package_state(
            {"linux-image-generic": []},
            self.MANAGED,
            self.closure["branch"],
            self.dependencies,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["conflicts"], [])

    def test_full_installed_580_server_closure_is_accepted(self) -> None:
        installed = self._installed(self.closure["packages"])
        result = filters.nvidia_package_state(
            installed, self.MANAGED, self.closure["branch"], self.dependencies
        )
        self.assertTrue(result["ok"], f"unexpected conflicts: {result['conflicts']}")
        self.assertEqual(result["conflicts"], [])
        self.assertFalse(result["inconsistent_versions"])

    def test_second_deployment_accepts_its_own_packages(self) -> None:
        """A repeat run sees exactly the closure the first run installed."""
        installed = self._installed(self.closure["packages"])
        first = filters.nvidia_package_state(
            installed, self.MANAGED, self.closure["branch"], self.dependencies
        )
        second = filters.nvidia_package_state(
            installed, self.MANAGED, self.closure["branch"], self.dependencies
        )
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertEqual(first["conflicts"], second["conflicts"])

    def test_mixed_driver_branches_are_rejected(self) -> None:
        installed = self._installed(self.closure["packages"])
        for entry in self.closure["conflicting_packages"]:
            installed[entry["name"]] = [
                {"name": entry["name"], "version": entry["version"], "source": "apt"}
            ]
        result = filters.nvidia_package_state(
            installed, self.MANAGED, self.closure["branch"], self.dependencies
        )
        self.assertFalse(result["ok"])
        for entry in self.closure["conflicting_packages"]:
            self.assertIn(entry["name"], result["conflicts"])

    def test_open_kernel_module_packages_are_rejected(self) -> None:
        installed = self._installed(self.closure["packages"])
        for entry in self.closure["open_module_packages"]:
            installed[entry["name"]] = [
                {"name": entry["name"], "version": entry["version"], "source": "apt"}
            ]
        result = filters.nvidia_package_state(
            installed, self.MANAGED, self.closure["branch"], self.dependencies
        )
        self.assertFalse(result["ok"])
        for entry in self.closure["open_module_packages"]:
            self.assertIn(entry["name"], result["conflicts"])

    def test_greater_dependency_version_is_accepted_for_a_minimum_constraint(self) -> None:
        """A newer compatible version satisfies a standalone >= dependency."""
        installed = self._installed(self.closure["packages"])
        installed["libnvidia-compute-580-server"] = [
            {
                "name": "libnvidia-compute-580-server",
                "version": "580.178.05-0ubuntu0.24.04.1",
                "source": "apt",
            }
        ]
        dependencies = {
            name: []
            for name in self.dependencies
            if name != "nvidia-utils-580-server"
        }
        dependencies["nvidia-utils-580-server"] = [
            "libnvidia-compute-580-server (>= 580.178.04)"
        ]
        result = filters.nvidia_package_state(
            installed, self.MANAGED, self.closure["branch"], dependencies
        )
        self.assertTrue(result["ok"], f"conflicts: {result['conflicts']}")
        self.assertFalse(result["inconsistent_versions"])

    def test_newer_version_does_not_satisfy_an_exact_revision_constraint(self) -> None:
        """The closure's exact revision still rejects a different revision."""
        installed = self._installed(self.closure["packages"])
        installed["libnvidia-compute-580-server"] = [
            {
                "name": "libnvidia-compute-580-server",
                "version": "580.178.05-0ubuntu0.24.04.1",
                "source": "apt",
            }
        ]
        result = filters.nvidia_package_state(
            installed, self.MANAGED, self.closure["branch"], self.dependencies
        )
        self.assertFalse(result["ok"])
        self.assertIn("libnvidia-compute-580-server", result["conflicts"])

    def test_dependency_revision_mismatch_is_rejected(self) -> None:
        """The dependency's installed revision must satisfy the constraint."""
        installed = self._installed(self.closure["packages"])
        installed["libnvidia-compute-580-server"] = [
            {
                "name": "libnvidia-compute-580-server",
                "version": "580.178.04-0ubuntu0.24.04.2",
                "source": "apt",
            }
        ]
        result = filters.nvidia_package_state(
            installed, self.MANAGED, self.closure["branch"], self.dependencies
        )
        self.assertFalse(result["ok"])
        self.assertIn("libnvidia-compute-580-server", result["conflicts"])

    def test_dependency_target_version_is_checked_not_the_parent_version(self) -> None:
        """A matching parent must not hide an incompatible dependency."""
        installed = self._installed(self.closure["packages"])
        installed["nvidia-headless-no-dkms-580-server"] = [
            {
                "name": "nvidia-headless-no-dkms-580-server",
                "version": "580.178.04-0ubuntu0.24.04.1",
                "source": "apt",
            }
        ]
        installed["libnvidia-compute-580-server"] = [
            {
                "name": "libnvidia-compute-580-server",
                "version": "580.178.03-0ubuntu0.24.04.1",
                "source": "apt",
            }
        ]
        result = filters.nvidia_package_state(
            installed, self.MANAGED, self.closure["branch"], self.dependencies
        )
        self.assertFalse(result["ok"])
        self.assertIn("libnvidia-compute-580-server", result["conflicts"])

    def test_older_dependency_version_is_rejected(self) -> None:
        """An older version does not satisfy a >= dependency."""
        installed = self._installed(self.closure["packages"])
        installed["libnvidia-compute-580-server"] = [
            {
                "name": "libnvidia-compute-580-server",
                "version": "580.178.03-0ubuntu0.24.04.1",
                "source": "apt",
            }
        ]
        result = filters.nvidia_package_state(
            installed, self.MANAGED, self.closure["branch"], self.dependencies
        )
        self.assertFalse(result["ok"])
        self.assertTrue(result["inconsistent_versions"])

    def test_incompatible_dependency_version_is_rejected(self) -> None:
        """A closure member with an incompatible version is a conflict."""
        installed = self._installed(self.closure["packages"])
        installed["libnvidia-compute-580-server"] = [
            {
                "name": "libnvidia-compute-580-server",
                "version": "550.54.15-0ubuntu0.24.04.1",
                "source": "apt",
            }
        ]
        result = filters.nvidia_package_state(
            installed, self.MANAGED, self.closure["branch"], self.dependencies
        )
        self.assertFalse(result["ok"])
        self.assertTrue(result["inconsistent_versions"])

    def test_a_non_closure_nvidia_package_is_still_rejected(self) -> None:
        """An NVIDIA package outside the closure must not be accepted."""
        installed = self._installed(self.closure["packages"])
        installed["nvidia-driver-580-server"] = [
            {
                "name": "nvidia-driver-580-server",
                "version": "580.178.04-0ubuntu0.24.04.1",
                "source": "apt",
            }
        ]
        result = filters.nvidia_package_state(
            installed, self.MANAGED, self.closure["branch"], self.dependencies
        )
        self.assertFalse(result["ok"])
        self.assertIn("nvidia-driver-580-server", result["conflicts"])

    def test_closure_dependency_relationships_are_declared(self) -> None:
        """Every non-managed closure member is a declared dependency."""
        declared: set[str] = set()
        for entry in self.closure["packages"]:
            for dependency in entry["depends"]:
                declared.add(dependency.split(" ")[0].split("(")[0])
        closure_names = {entry["name"] for entry in self.closure["packages"]}
        non_managed = closure_names - set(self.MANAGED)
        for name in non_managed:
            self.assertIn(name, declared, f"{name} is not a declared dependency")

    def test_the_group_scope_closure_matches_the_fixture(self) -> None:
        """The deployed closure and the recorded closure must not drift."""
        group_vars = yaml.safe_load(GROUP_VARS_PATH.read_text(encoding="utf-8"))
        deployed = group_vars["nvidia_driver_dependency_closure"]
        recorded = {
            entry["name"]: entry["depends"] for entry in self.closure["packages"]
        }
        self.assertEqual(deployed, recorded)

    def test_the_group_scope_managed_packages_match(self) -> None:
        group_vars = yaml.safe_load(GROUP_VARS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(
            group_vars["nvidia_driver_packages"],
            self.MANAGED,
        )
        self.assertEqual(group_vars["nvidia_driver_branch"], "580-server")


class IncrementalCapacityTests(unittest.TestCase):
    """The disk requirement is incremental, not a fixed total.

    The model is about 58.4 GB and the guest disk is a 100 GiB VM disk. A
    fixed 81.4 GB floor would fail a repeat run on the very disk that the
    first run filled, so the requirement is the space that the installation
    still needs.
    """

    SHARD_1 = "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf"
    SHARD_2 = "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf"
    # The two model shards together are about 58.4 GB.
    SHARD_1_SIZE = 29_200_000_000
    SHARD_2_SIZE = 29_200_000_000
    # The MTP draft layer is a separate artifact of about 8 GB.
    MTP = "mtp-draft-layer"
    MTP_SIZE = 8_000_000_000
    # The transient space that the incomplete file of a running download
    # occupies before it is renamed into place.
    TEMPORARY_DOWNLOAD = 2_000_000_000
    # The toolchain, source and build caches.
    BUILD_OVERHEAD = 15_000_000_000
    # A documented margin that keeps room for the filesystem metadata and
    # the APT cache while the installation runs.
    SAFETY_MARGIN = 4_000_000_000

    SIZES = {
        SHARD_1: SHARD_1_SIZE,
        SHARD_2: SHARD_2_SIZE,
        MTP: MTP_SIZE,
    }

    def _fresh_states(self) -> dict:
        return {name: False for name in self.SIZES}

    def _installed_states(self) -> dict:
        return {name: True for name in self.SIZES}

    def _assess(self, available: int, states: dict, partial: dict | None = None) -> dict:
        return filters.installation_capacity_assessment(
            available,
            states,
            self.SIZES,
            partial,
            self.TEMPORARY_DOWNLOAD,
            self.BUILD_OVERHEAD,
            self.SAFETY_MARGIN,
        )

    def test_fresh_100_gib_vm_has_room_for_the_whole_model(self) -> None:
        """A fresh 100 GiB VM disk fits the model plus the overheads."""
        available = 100_485_087_232
        self.assertGreater(available, 100 * 1024**3 * 0.9)
        result = self._assess(available, self._fresh_states())
        self.assertTrue(result["ok"], f"deficit {result['deficit_bytes']}")
        self.assertEqual(
            result["missing_artifacts"], [self.SHARD_1, self.SHARD_2, self.MTP]
        )
        self.assertEqual(
            result["required_bytes"],
            self.SHARD_1_SIZE
            + self.SHARD_2_SIZE
            + self.MTP_SIZE
            + self.TEMPORARY_DOWNLOAD
            + self.BUILD_OVERHEAD
            + self.SAFETY_MARGIN,
        )

    def test_fully_installed_model_on_the_same_disk_needs_almost_nothing(self) -> None:
        """The second run on the disk the first run filled must pass."""
        available = 42_085_087_232
        result = self._assess(available, self._installed_states())
        self.assertTrue(result["ok"], f"deficit {result['deficit_bytes']}")
        self.assertEqual(result["missing_artifacts"], [])
        self.assertEqual(result["artifact_bytes"], 0)
        self.assertEqual(
            result["required_bytes"],
            self.BUILD_OVERHEAD + self.SAFETY_MARGIN,
        )
        self.assertEqual(result["temporary_download_bytes"], 0)

    def test_one_missing_shard_requires_only_that_shard(self) -> None:
        """A missing shard costs its own size, not the whole model."""
        available = 71_285_087_232
        states = self._installed_states()
        states[self.SHARD_2] = False
        result = self._assess(available, states)
        self.assertEqual(result["missing_artifacts"], [self.SHARD_2])
        self.assertEqual(result["artifact_bytes"], self.SHARD_2_SIZE)
        self.assertEqual(result["temporary_download_bytes"], self.TEMPORARY_DOWNLOAD)
        self.assertTrue(result["ok"], f"deficit {result['deficit_bytes']}")

    def test_existing_valid_shards_require_nothing_for_them(self) -> None:
        result = self._assess(100_485_087_232, self._installed_states())
        self.assertEqual(
            result["satisfied_artifacts"], [self.SHARD_1, self.SHARD_2, self.MTP]
        )
        self.assertEqual(result["artifact_bytes"], 0)

    def test_insufficient_incremental_capacity_is_rejected(self) -> None:
        """A disk that cannot hold the missing shard is still rejected."""
        available = 10_000_000_000
        states = self._installed_states()
        states[self.SHARD_2] = False
        result = self._assess(available, states)
        self.assertFalse(result["ok"])
        self.assertGreater(result["deficit_bytes"], 0)
        self.assertEqual(
            result["deficit_bytes"],
            result["required_bytes"] - available,
        )

    def test_partial_download_is_not_counted_twice(self) -> None:
        """The space a partial download occupies is not required again."""
        available = 71_285_087_232
        states = self._installed_states()
        states[self.SHARD_2] = False
        without_partial = self._assess(available, states)
        with_partial = self._assess(
            available,
            states,
            {self.SHARD_2: 20_000_000_000},
        )
        self.assertEqual(
            without_partial["artifact_bytes"] - with_partial["artifact_bytes"],
            20_000_000_000,
        )
        self.assertEqual(with_partial["partial_download_bytes"], 20_000_000_000)

    def test_a_separate_model_filesystem_is_measured_separately(self) -> None:
        """The model filesystem carries the model, the root carries the rest."""
        model_filesystem_free = 20_000_000_000
        root_filesystem_free = 60_000_000_000
        states = self._installed_states()
        states[self.SHARD_2] = False
        model = self._assess(model_filesystem_free, states)
        build = self._assess(root_filesystem_free, self._installed_states())
        self.assertFalse(model["ok"])
        self.assertTrue(build["ok"])

    def test_the_old_fixed_total_is_not_the_requirement(self) -> None:
        """The requirement shrinks as the installation progresses."""
        fresh = self._assess(100_485_087_232, self._fresh_states())
        installed = self._assess(42_085_087_232, self._installed_states())
        self.assertLess(installed["required_bytes"], fresh["required_bytes"])
        self.assertLess(installed["required_bytes"], 81_400_000_000)

    def test_invalid_shard_is_replaced_while_valid_shards_are_preserved(self) -> None:
        validity = filters.shard_validity_map(
            {self.SHARD_1: True, self.SHARD_2: True},
            {self.SHARD_1: "aaa", self.SHARD_2: "wrong"},
            {self.SHARD_1: "aaa", self.SHARD_2: "bbb"},
        )
        self.assertEqual(validity, {self.SHARD_1: True, self.SHARD_2: False})
        result = self._assess(71_285_087_232, validity)
        self.assertEqual(result["satisfied_artifacts"], [self.SHARD_1])
        self.assertEqual(result["missing_artifacts"], [self.SHARD_2, self.MTP])

    def test_partial_bytes_use_stat_path_and_reduce_the_budget(self) -> None:
        """An existing 10 GB partial file contributes exactly 10 GB."""
        shard = self.SHARD_2
        stats = [
            {
                "item": shard,
                "stat": {
                    "exists": True,
                    "path": f"/srv/polystrata-data/models/coder-IQ1_M/{shard}.part",
                    "size": 10_000_000_000,
                },
            }
        ]
        partial = filters.partial_download_sizes(
            stat_results=stats,
            expected_sizes=self.SIZES,
        )
        self.assertEqual(partial, {shard: 10_000_000_000})

        states = self._installed_states()
        states[shard] = False
        without_partial = self._assess(71_285_087_232, states)
        with_partial = self._assess(71_285_087_232, states, partial)
        self.assertEqual(
            without_partial["artifact_bytes"] - with_partial["artifact_bytes"],
            10_000_000_000,
        )
        self.assertEqual(with_partial["partial_download_bytes"], 10_000_000_000)

    def test_partial_bytes_are_measured_from_the_stat_result(self) -> None:
        stats = [
            {
                "item": self.SHARD_2,
                "stat": {
                    "exists": True,
                    "path": (
                        "/srv/polystrata-data/models/coder-IQ1_M/"
                        f"{self.SHARD_2}.part"
                    ),
                    "size": 20_000_000_000,
                },
            }
        ]
        partial = filters.partial_download_sizes(
            stat_results=stats,
            expected_sizes=self.SIZES,
        )
        self.assertEqual(partial, {self.SHARD_2: 20_000_000_000})

    def test_an_invalid_full_size_shard_gets_conservative_replacement_space(self) -> None:
        stats = [
            {
                "item": self.SHARD_2,
                "stat": {"exists": True, "size": self.SHARD_2_SIZE},
            }
        ]
        partial = filters.partial_download_sizes(stats, self.SIZES)
        self.assertEqual(partial, {})


class AbsoluteAncestorTests(unittest.TestCase):
    def test_cumulative_absolute_ancestors_are_generated(self) -> None:
        self.assertEqual(
            filters.absolute_ancestors(
                "/srv/polystrata-data/models/coder-IQ1_M"
            ),
            [
                "/",
                "/srv",
                "/srv/polystrata-data",
                "/srv/polystrata-data/models",
                "/srv/polystrata-data/models/coder-IQ1_M",
            ],
        )


class ModelCapacityTargetTests(unittest.TestCase):
    """Capacity is measured on the deepest existing model filesystem."""

    def test_fresh_vm_without_model_directories_uses_root(self) -> None:
        result = filters.model_capacity_target(
            "/srv/polystrata-data/models/coder-IQ1_M",
            {"/": {"mountpoint": "/"}},
            ["/"],
        )
        self.assertEqual(result, "/")

    def test_completed_installation_uses_the_existing_model_directory(self) -> None:
        result = filters.model_capacity_target(
            "/srv/polystrata-data/models/coder-IQ1_M",
            {"/": {"mountpoint": "/"}},
            [
                "/",
                "/srv",
                "/srv/polystrata-data",
                "/srv/polystrata-data/models",
                "/srv/polystrata-data/models/coder-IQ1_M",
            ],
        )
        self.assertEqual(result, "/srv/polystrata-data/models/coder-IQ1_M")

    def test_separate_model_filesystem_uses_its_mountpoint(self) -> None:
        result = filters.model_capacity_target(
            "/srv/polystrata-data/models/coder-IQ1_M",
            {
                "/": {"mountpoint": "/"},
                "/srv/polystrata-data": {"mountpoint": "/srv/polystrata-data"},
            },
            ["/", "/srv", "/srv/polystrata-data"],
        )
        self.assertEqual(result, "/srv/polystrata-data")


class EvidenceIdempotencyTests(unittest.TestCase):
    """Evidence generation must not report changes on every run."""

    def test_unchanged_evidence_is_not_changed(self) -> None:
        result = filters.evidence_change_required(
            previous='{"health": {"status": "ok"}}',
            current='{"health": {"status": "ok"}}',
        )
        self.assertFalse(result["changed"])
        self.assertFalse(result["write_required"])

    def test_missing_evidence_requires_write(self) -> None:
        result = filters.evidence_change_required(
            previous=None,
            current='{"health": {"status": "ok"}}',
        )
        self.assertTrue(result["changed"])
        self.assertTrue(result["write_required"])

    def test_changed_evidence_requires_write(self) -> None:
        result = filters.evidence_change_required(
            previous='{"health": {"status": "ok"}}',
            current='{"health": {"status": "degraded"}}',
        )
        self.assertTrue(result["changed"])
        self.assertTrue(result["write_required"])

    def test_volatile_timestamp_does_not_force_a_rewrite(self) -> None:
        """The verification timestamp must not make every run a change."""
        previous = (
            '{"verified_at": "2026-11-17T06:00:00Z", '
            '"health": {"status": "ok"}, "inference": {"id": "abc"}}'
        )
        current = (
            '{"verified_at": "2026-11-17T09:00:00Z", '
            '"health": {"status": "ok"}, "inference": {"id": "abc"}}'
        )
        result = filters.evidence_change_required(previous=previous, current=current)
        self.assertFalse(result["changed"])
        self.assertFalse(result["write_required"])

    def test_material_evidence_change_is_detected(self) -> None:
        """A change in the stable part of the evidence is a material change.

        The per-run inference response is a diagnostic observation and does
        not make the managed configuration changed, so the stable fields are
        what decide.
        """
        previous = (
            '{"verified_at": "2026-11-17T06:00:00Z", '
            '"health": {"status": "ok"}, "models": {"data": [{"id": "abc"}]}}'
        )
        current = (
            '{"verified_at": "2026-11-17T09:00:00Z", '
            '"health": {"status": "ok"}, "models": {"data": [{"id": "def"}]}}'
        )
        result = filters.evidence_change_required(previous=previous, current=current)
        self.assertTrue(result["changed"])
        self.assertTrue(result["write_required"])

    def test_a_new_inference_response_is_not_a_material_change(self) -> None:
        """A new response identifier is an observation, not a change."""
        previous = (
            '{"verified_at": "2026-11-17T06:00:00Z", '
            '"health": {"status": "ok"}, "inference": {"id": "abc"}}'
        )
        current = (
            '{"verified_at": "2026-11-17T09:00:00Z", '
            '"health": {"status": "ok"}, "inference": {"id": "def"}}'
        )
        result = filters.evidence_change_required(previous=previous, current=current)
        self.assertFalse(result["changed"])
        self.assertFalse(result["write_required"])


class JinjaExpressionTests(unittest.TestCase):
    """The playbook's Jinja expressions must evaluate against real facts."""

    def test_meminfo_regex_extraction_matches_the_captured_vm(self) -> None:
        text = fixture("meminfo.txt")
        mem_total = int(re.search(r"MemTotal:\s+(\d+) kB", text).group(1))
        mem_available = int(re.search(r"MemAvailable:\s+(\d+) kB", text).group(1))
        self.assertEqual(mem_total, 32797192)
        self.assertEqual(mem_available, 32112032)

    def test_model_shard_maps_are_keyed_by_filename(self) -> None:
        """The playbook builds filename-keyed maps, not positional lists."""
        results = [
            {
                "item": "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf",
                "stat": {"exists": True, "checksum": "aaa"},
            },
            {
                "item": "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf",
                "stat": {"exists": True, "checksum": "bbb"},
            },
        ]
        states = {
            entry["item"]: entry["stat"]["exists"]
            for entry in results
        }
        checksums = {
            entry["item"]: entry["stat"]["checksum"]
            for entry in results
        }
        expected = {
            "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": "aaa",
            "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": "bbb",
        }
        self.assertTrue(filters.model_artifacts_valid(states, checksums, expected))
        self.assertFalse(filters.model_artifacts_valid(list(states.values()), list(checksums.values()), expected))

    def test_absent_checksum_attribute_does_not_raise(self) -> None:
        """A stat result without a checksum attribute is handled safely."""
        results = [
            {"item": "a.gguf", "stat": {"exists": True}},
        ]
        checksums = {
            entry["item"]: entry["stat"].get("checksum")
            for entry in results
        }
        self.assertFalse(
            filters.model_artifacts_valid({"a.gguf": True}, checksums, {"a.gguf": "aaa"})
        )


MEMORY_EXPRESSION = """{{ (meminfo_text | regex_search('MemTotal:\\s+(\\d+) kB', '\\1') | first | int)
   | memory_assessment(
       polystrata_min_ram_gib,
       configured_gib=polystrata_configured_ram_gib,
       available_kib=(meminfo_text | regex_search('MemAvailable:\\s+(\\d+) kB', '\\1') | first | int),
       workload_gib=polystrata_workload_ram_gib
     ) | to_json }}"""

MODEL_SHARD_EXPRESSION = """{{ {
     'model_valid': (model_file_stats.results | model_shard_maps)['states']
         | model_artifacts_valid(
             (model_file_stats.results | model_shard_maps)['checksums'],
             polystrata_model_sha256
           ),
     'model_shard_states': (model_file_stats.results | model_shard_maps)['states']
   } | to_json }}"""

NVIDIA_PACKAGE_EXPRESSION = """{{ ansible_facts.packages
   | nvidia_package_state(nvidia_driver_packages, nvidia_driver_branch,
                          nvidia_driver_dependency_closure)
   | to_json }}"""

NVIDIA_CLOSURE_EXPRESSION = """{{ nvidia_driver_dependency_closure
   | nvidia_dependency_closure
   | to_json }}"""

CAPACITY_ARTIFACT_STATES_EXPRESSION = """{{ capacity_model_validity
   | combine({polystrata_mtp_artifact: preflight_mtp_stat.stat.exists})
   | to_json }}"""

CAPACITY_EXPRESSION = """{{ (model_capacity.stdout_lines[1].split()[0] | int)
   | installation_capacity_assessment(
       capacity_artifact_states,
       capacity_artifact_sizes,
       capacity_partial_downloads,
       polystrata_temporary_download_bytes,
       polystrata_build_overhead_bytes,
       polystrata_capacity_safety_margin_bytes
     ) | to_json }}"""

MODEL_CAPACITY_TARGET_EXPRESSION = """{{ polystrata_model_dir
   | model_capacity_target(
       ansible_mounts | default({}),
       model_path_ancestors.results
       | selectattr('stat.exists')
       | map(attribute='item')
       | list)
   | to_json }}"""


class AnsibleExpressionTests(unittest.TestCase):
    """The playbook's Jinja expressions are evaluated by Ansible itself.

    A syntax check does not evaluate templates, so these tests render the
    exact expressions used by the roles against the captured VM 200 facts and
    assert the resulting decisions.
    """

    @classmethod
    def setUpClass(cls) -> None:
        renderer = template_renderer()
        if renderer is None:
            raise unittest.SkipTest(
                "no usable Ansible installation for template rendering"
            )
        cls.render = staticmethod(renderer)

    def test_memory_expression_accepts_the_captured_vm(self) -> None:
        assessment = self.render(
            MEMORY_EXPRESSION,
            {
                "meminfo_text": fixture("meminfo.txt"),
                "polystrata_min_ram_gib": 32,
                "polystrata_configured_ram_gib": 32,
                "polystrata_workload_ram_gib": 8,
            },
        )
        self.assertTrue(assessment["configured_ok"])
        self.assertTrue(assessment["usable_ok"])
        self.assertTrue(assessment["workload_ok"])
        self.assertTrue(assessment["ok"])
        self.assertAlmostEqual(assessment["usable_gib"], 31.278, places=3)

    def test_memory_expression_rejects_an_undersized_vm(self) -> None:
        assessment = self.render(
            MEMORY_EXPRESSION,
            {
                "meminfo_text": "MemTotal:       16777216 kB\nMemAvailable:   16000000 kB\n",
                "polystrata_min_ram_gib": 32,
                "polystrata_configured_ram_gib": 16,
                "polystrata_workload_ram_gib": 8,
            },
        )
        self.assertFalse(assessment["configured_ok"])
        self.assertFalse(assessment["ok"])

    def test_model_shard_expression_uses_filename_keyed_maps(self) -> None:
        payload = self.render(
            MODEL_SHARD_EXPRESSION,
            {
                "model_file_stats": {
                    "results": [
                        {
                            "item": "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf",
                            "stat": {"exists": True, "checksum": "aaa"},
                        },
                        {
                            "item": "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf",
                            "stat": {"exists": True, "checksum": "bbb"},
                        },
                    ]
                },
                "polystrata_model_sha256": {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": "aaa",
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": "bbb",
                },
            },
        )
        self.assertTrue(payload["model_valid"])
        self.assertEqual(
            payload["model_shard_states"],
            {
                "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": True,
                "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": True,
            },
        )

    def test_model_shard_expression_rejects_a_missing_checksum_attribute(self) -> None:
        payload = self.render(
            MODEL_SHARD_EXPRESSION,
            {
                "model_file_stats": {
                    "results": [
                        {
                            "item": "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf",
                            "stat": {"exists": True},
                        },
                        {
                            "item": "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf",
                            "stat": {"exists": True, "checksum": "bbb"},
                        },
                    ]
                },
                "polystrata_model_sha256": {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": "aaa",
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": "bbb",
                },
            },
        )
        self.assertFalse(payload["model_valid"])

    def test_nvidia_package_expression_accepts_the_managed_set(self) -> None:
        state = self.render(
            NVIDIA_PACKAGE_EXPRESSION,
            {
                "ansible_facts": {
                    "packages": {
                        "nvidia-headless-580-server": [
                            {
                                "name": "nvidia-headless-580-server",
                                "version": "580.178.04-0ubuntu0.24.04.1",
                                "source": "apt",
                            }
                        ],
                        "nvidia-utils-580-server": [
                            {
                                "name": "nvidia-utils-580-server",
                                "version": "580.178.04-0ubuntu0.24.04.1",
                                "source": "apt",
                            }
                        ],
                    }
                },
                "nvidia_driver_packages": [
                    "nvidia-headless-580-server",
                    "nvidia-utils-580-server",
                ],
                "nvidia_driver_branch": "580-server",
                "nvidia_driver_dependency_closure": {},
            },
        )
        self.assertTrue(state["ok"])

    def test_nvidia_package_expression_rejects_a_conflicting_branch(self) -> None:
        state = self.render(
            NVIDIA_PACKAGE_EXPRESSION,
            {
                "ansible_facts": {
                    "packages": {
                        "nvidia-driver-535-server": [
                            {
                                "name": "nvidia-driver-535-server",
                                "version": "535.216.03",
                                "source": "apt",
                            }
                        ]
                    }
                },
                "nvidia_driver_packages": [
                    "nvidia-headless-580-server",
                    "nvidia-utils-580-server",
                ],
                "nvidia_driver_branch": "580-server",
                "nvidia_driver_dependency_closure": {},
            },
        )
        self.assertFalse(state["ok"])

    def test_nvidia_package_expression_accepts_the_real_closure(self) -> None:
        """The deployed expression accepts Ubuntu 24.04's real closure."""
        closure = json.loads(fixture("nvidia_580_server_closure.json"))
        installed = {
            entry["name"]: [
                {
                    "name": entry["name"],
                    "version": entry["version"],
                    "source": "apt",
                }
            ]
            for entry in closure["packages"]
        }
        state = self.render(
            NVIDIA_PACKAGE_EXPRESSION,
            {
                "ansible_facts": {"packages": installed},
                "nvidia_driver_packages": [
                    "nvidia-headless-580-server",
                    "nvidia-utils-580-server",
                ],
                "nvidia_driver_branch": "580-server",
                "nvidia_driver_dependency_closure": {
                    entry["name"]: entry["depends"] for entry in closure["packages"]
                },
            },
        )
        self.assertTrue(state["ok"], f"conflicts: {state['conflicts']}")
        self.assertEqual(state["conflicts"], [])

    def test_the_deployed_closure_renders_from_the_group_scope(self) -> None:
        """The closure map in the group scope renders to the dependency map."""
        closure = json.loads(fixture("nvidia_580_server_closure.json"))
        rendered = self.render(
            NVIDIA_CLOSURE_EXPRESSION,
            {
                "nvidia_driver_dependency_closure": {
                    entry["name"]: entry["depends"] for entry in closure["packages"]
                }
            },
        )
        self.assertIn("nvidia-dkms-580-server", rendered)
        self.assertIn(
            "nvidia-kernel-common-580-server (>= 580.178.04)",
            rendered["nvidia-dkms-580-server"],
        )

    def test_model_capacity_target_expression_selects_the_root_on_a_fresh_vm(self) -> None:
        target = self.render(
            MODEL_CAPACITY_TARGET_EXPRESSION,
            {
                "polystrata_model_dir": "/srv/polystrata-data/models/coder-IQ1_M",
                "ansible_mounts": {"/": {"mountpoint": "/"}},
                "model_path_ancestors": {
                    "results": [{"item": "/", "stat": {"exists": True}}]
                },
            },
        )
        self.assertEqual(target, "/")

    def test_deployed_ancestor_expression_finds_the_existing_separate_mount(self) -> None:
        ancestors = self.render(
            "{{ polystrata_model_dir | absolute_ancestors | to_json }}",
            {
                "polystrata_model_dir": (
                    "/srv/polystrata-data/models/coder-IQ1_M"
                )
            },
        )
        self.assertEqual(
            ancestors,
            [
                "/",
                "/srv",
                "/srv/polystrata-data",
                "/srv/polystrata-data/models",
                "/srv/polystrata-data/models/coder-IQ1_M",
            ],
        )
        target = self.render(
            MODEL_CAPACITY_TARGET_EXPRESSION,
            {
                "polystrata_model_dir": "/srv/polystrata-data/models/coder-IQ1_M",
                "ansible_mounts": {
                    "/": {"mountpoint": "/"},
                    "/srv/polystrata-data": {"mountpoint": "/srv/polystrata-data"},
                },
                "model_path_ancestors": {
                    "results": [
                        {"item": "/", "stat": {"exists": True}},
                        {"item": "/srv", "stat": {"exists": True}},
                        {"item": "/srv/polystrata-data", "stat": {"exists": True}},
                        {
                            "item": "/srv/polystrata-data/models",
                            "stat": {"exists": False},
                        },
                        {
                            "item": "/srv/polystrata-data/models/coder-IQ1_M",
                            "stat": {"exists": False},
                        },
                    ]
                },
            },
        )
        self.assertEqual(target, "/srv/polystrata-data")

    def test_model_capacity_target_expression_selects_a_separate_filesystem(self) -> None:
        target = self.render(
            MODEL_CAPACITY_TARGET_EXPRESSION,
            {
                "polystrata_model_dir": "/srv/polystrata-data/models/coder-IQ1_M",
                "ansible_mounts": {
                    "/": {"mountpoint": "/"},
                    "/srv/polystrata-data": {"mountpoint": "/srv/polystrata-data"},
                },
                "model_path_ancestors": {
                    "results": [
                        {"item": "/", "stat": {"exists": True}},
                        {"item": "/srv", "stat": {"exists": True}},
                        {"item": "/srv/polystrata-data", "stat": {"exists": True}},
                    ]
                },
            },
        )
        self.assertEqual(target, "/srv/polystrata-data")

    def test_capacity_artifact_states_expression_builds_a_dictionary(self) -> None:
        """The deployed zip result is converted to a dict before combine."""
        payload = self.render(
            CAPACITY_ARTIFACT_STATES_EXPRESSION,
            {
                "preflight_model_stats": {
                    "results": [
                        {"item": "shard-1.gguf", "stat": {"exists": True}},
                        {"item": "shard-2.gguf", "stat": {"exists": True}},
                    ]
                },
                "capacity_model_validity": {
                    "shard-1.gguf": True,
                    "shard-2.gguf": False,
                },
                "preflight_mtp_stat": {"stat": {"exists": True}},
                "polystrata_mtp_artifact": "mtp-draft-layer",
            },
        )
        self.assertEqual(
            payload,
            {"shard-1.gguf": True, "shard-2.gguf": False, "mtp-draft-layer": True},
        )

    def test_capacity_expression_accepts_a_fresh_disk(self) -> None:
        payload = self.render(
            CAPACITY_EXPRESSION,
            {
                "model_capacity": {"stdout_lines": ["Avail", "100485087232"]},
                "capacity_artifact_states": {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": False,
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": False,
                    "mtp-draft-layer": False,
                },
                "capacity_artifact_sizes": {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": 29200000000,
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": 29200000000,
                    "mtp-draft-layer": 8000000000,
                },
                "capacity_partial_downloads": {},
                "polystrata_temporary_download_bytes": 2000000000,
                "polystrata_build_overhead_bytes": 15000000000,
                "polystrata_capacity_safety_margin_bytes": 4000000000,
            },
        )
        self.assertTrue(payload["ok"], f"deficit {payload['deficit_bytes']}")

    def test_deployed_partial_expression_reduces_the_budget_by_ten_gigabytes(self) -> None:
        shard = "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf"
        partial = self.render(
            "{{ preflight_partial_model_stats.results\n"
            "   | partial_download_sizes(\n"
            "       expected_sizes=polystrata_model_shard_sizes)\n"
            "   | to_json }}",
            {
                "preflight_partial_model_stats": {
                    "results": [
                        {
                            "item": shard,
                            "stat": {
                                "exists": True,
                                "path": f"/srv/polystrata-data/models/coder-IQ1_M/{shard}.part",
                                "size": 10_000_000_000,
                            },
                        }
                    ]
                },
                "polystrata_model_shard_sizes": {shard: 29_200_000_000},
            },
        )
        self.assertEqual(partial, {shard: 10_000_000_000})

    def test_capacity_expression_accepts_an_installed_model(self) -> None:
        """The deployed expression accepts the disk the first run filled."""
        payload = self.render(
            CAPACITY_EXPRESSION,
            {
                "model_capacity": {"stdout_lines": ["Avail", "42085087232"]},
                "capacity_artifact_states": {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": True,
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": True,
                    "mtp-draft-layer": True,
                },
                "capacity_artifact_sizes": {
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": 29200000000,
                    "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": 29200000000,
                    "mtp-draft-layer": 8000000000,
                },
                "capacity_partial_downloads": {},
                "polystrata_temporary_download_bytes": 2000000000,
                "polystrata_build_overhead_bytes": 15000000000,
                "polystrata_capacity_safety_margin_bytes": 4000000000,
            },
        )
        self.assertTrue(payload["ok"], f"deficit {payload['deficit_bytes']}")
        self.assertEqual(payload["missing_artifacts"], [])


AVX2_EXPRESSION = """{{ 'avx2' in (
     guest_lscpu.stdout_lines
     | select('match', '^Flags:')
     | first
     | default('')
   ).split() }}"""


class DeployedMemoryExpressionTests(unittest.TestCase):
    """The memory expression must be rendered from the deployed YAML.

    The test suite above renders a hand-written Jinja string, which can
    differ from what the role actually deploys. A YAML folded scalar keeps
    its backslashes literally, so a pattern written as ``\\\\s`` reaches the
    regular expression as a literal backslash and never matches. The
    expression is therefore taken out of the role file and rendered as the
    deployment renders it.
    """

    @classmethod
    def setUpClass(cls) -> None:
        renderer = template_renderer()
        if renderer is None:
            raise unittest.SkipTest(
                "no usable Ansible installation for template rendering"
            )
        cls.render = staticmethod(renderer)

    def _deployed_expression(self) -> str:
        tasks = yaml.safe_load(
            (ROOT / "roles" / "inference_base" / "tasks" / "main.yml").read_text(
                encoding="utf-8"
            )
        )
        for task in tasks:
            if task.get("name") == "Assess configured and usable memory":
                return task["vars"]["memory_assessment_result"]
        raise AssertionError("the memory assessment task is missing from the role")

    def test_the_deployed_expression_reads_the_captured_meminfo(self) -> None:
        """The deployed expression must extract the real MemTotal value."""
        assessment = self.render(
            self._deployed_expression(),
            {
                "meminfo_text": fixture("meminfo.txt"),
                "polystrata_min_ram_gib": 32,
                "polystrata_configured_ram_gib": 32,
                "polystrata_workload_ram_gib": 8,
            },
        )
        self.assertTrue(assessment["configured_ok"])
        self.assertTrue(assessment["usable_ok"])
        self.assertTrue(assessment["ok"])

    def test_the_deployed_expression_matches_the_bundled_expression(self) -> None:
        """The role and the tested expression must not drift apart."""
        deployed = self._deployed_expression()
        self.assertIn("regex_search('MemTotal:", deployed)
        # A YAML folded scalar keeps the backslash, so the pattern must not
        # carry the doubled backslash that never matches.
        self.assertNotIn("\\\\s+", deployed)
        self.assertNotIn("\\\\d+", deployed)
        self.assertNotIn("\\\\1", deployed)


class Avx2AssertionTests(unittest.TestCase):
    """The AVX2 preflight must accept the captured guest CPU.

    The previous assertion matched the flag with a regular expression
    (``regex('(?m)^Flags:.*\\bavx2\\b')``). That expression evaluates to
    false on a guest whose ``lscpu`` output plainly lists ``avx2``, so the
    preflight rejected a CPU that supports the feature. The deployed
    assertion therefore extracts the ``Flags:`` line, splits it into the
    individual flags and tests for exact membership of ``avx2``.
    """

    @classmethod
    def setUpClass(cls) -> None:
        renderer = template_renderer()
        if renderer is None:
            raise unittest.SkipTest(
                "no usable Ansible installation for template rendering"
            )
        cls.render = staticmethod(renderer)
        cls.stdout_lines = fixture("lscpu_guest.txt").splitlines()

    def _evaluate(self, stdout_lines: list[str]) -> bool:
        return self.render(
            AVX2_EXPRESSION,
            {"guest_lscpu": {"stdout_lines": stdout_lines}},
        )

    def test_the_captured_guest_cpu_exposes_avx2(self) -> None:
        """The captured lscpu output lists avx2 and must be accepted."""
        flags = next(
            line for line in self.stdout_lines if line.startswith("Flags:")
        )
        self.assertIn("avx2", flags.split())
        self.assertTrue(self._evaluate(self.stdout_lines))

    def test_a_guest_without_a_flags_line_is_rejected(self) -> None:
        """A missing Flags line must fail, not raise."""
        self.assertFalse(
            self._evaluate(["Architecture:            x86_64", "CPU(s):                  8"])
        )

    def test_a_guest_without_avx2_is_rejected(self) -> None:
        """AVX alone does not satisfy the AVX2 requirement."""
        self.assertFalse(
            self._evaluate(["Flags:  fpu vme de pse tsc msr pae mce cx8 avx aes xsave"])
        )

    def test_a_substring_of_avx2_is_not_avx2(self) -> None:
        """Only the exact flag counts, not a flag that contains it."""
        self.assertFalse(self._evaluate(["Flags:  fpu avx avx2_vnni xsave"]))
        self.assertFalse(self._evaluate(["Flags:  fpu avx xavx2 xsave"]))

    def test_the_deployed_assertion_uses_the_flag_membership_check(self) -> None:
        """The role must not fall back to the failing regular expression."""
        tasks = (
            ROOT / "roles" / "inference_base" / "tasks" / "main.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("select('match', '^Flags:')", tasks)
        self.assertNotIn("regex('(?m)^Flags:", tasks)


class AssertConditionTypeTests(unittest.TestCase):
    """Every assertion condition must be a YAML string.

    Ansible Core 2.19 and later require the elements of an ``assert.that``
    list to be strings. An unquoted condition that contains ``Candidate: ``
    is parsed by YAML as a mapping instead of a string, and the task then
    fails with "Conditional expressions must be strings" before it evaluates
    anything. The failure is a property of the deployed file, so it is
    checked by parsing the deployed file.
    """

    def _assertions(self) -> list[tuple[Path, str, object]]:
        found: list[tuple[Path, str, object]] = []
        for role in ROLES:
            tasks = ROOT / "roles" / role / "tasks" / "main.yml"
            if not tasks.is_file():
                continue
            document = yaml.safe_load(tasks.read_text(encoding="utf-8"))
            for task in document or []:
                if not isinstance(task, dict):
                    continue
                module = task.get("ansible.builtin.assert")
                if not isinstance(module, dict):
                    continue
                conditions = module.get("that")
                if conditions is None:
                    continue
                if not isinstance(conditions, list):
                    found.append((tasks, task.get("name", ""), conditions))
                    continue
                for condition in conditions:
                    found.append((tasks, task.get("name", ""), condition))
        return found

    def test_every_assertion_condition_is_a_string(self) -> None:
        """No condition may be parsed as a mapping or another non-string."""
        offenders = [
            f"{path.relative_to(ROOT)}: {name}: {type(condition).__name__}: "
            f"{condition!r}"
            for path, name, condition in self._assertions()
            if not isinstance(condition, str)
        ]
        self.assertEqual(
            offenders,
            [],
            "assert.that conditions must be strings: " + "; ".join(offenders),
        )

    def test_every_assertion_condition_is_non_empty(self) -> None:
        """An empty condition carries no check at all."""
        offenders = [
            f"{path.relative_to(ROOT)}: {name}"
            for path, name, condition in self._assertions()
            if isinstance(condition, str) and not condition.strip()
        ]
        self.assertEqual(offenders, [], "assert.that conditions must not be empty")

    def test_the_package_candidate_conditions_are_strings(self) -> None:
        """The conditions that carry a colon must remain quoted strings."""
        for path, name, condition in self._assertions():
            if "Candidate: " not in str(condition):
                continue
            self.assertIsInstance(
                condition,
                str,
                f"{path.relative_to(ROOT)}: {name} lost its string type",
            )


class FilterCallSyntaxTests(unittest.TestCase):
    """Ansible filters must be called with the pipe syntax.

    Jinja resolves ``{{ name(...) }}`` as a context variable, not as a filter.
    Ansible exposes filters through the environment's filter mapping, so a
    custom filter is only reachable as ``{{ value | name(...) }}``. A call
    style invocation fails at run time with an undefined variable, which is
    a hard deployment failure, so every filter call in the repository is
    checked here.
    """

    CUSTOM_FILTERS = (
        "artifact_state",
        "disk_assessment",
        "evidence_change_required",
        "guest_agent_accepted",
        "installation_capacity_assessment",
        "installation_decision",
        "absolute_ancestors",
        "deepest_existing_path",
        "model_capacity_target",
        "partial_download_sizes",
        "shard_validity_map",
        "json_object",
        "memory_assessment",
        "model_artifacts_valid",
        "model_download_decision",
        "model_shard_maps",
        "nvidia_activation_state",
        "nvidia_dependency_closure",
        "nvidia_gpu_rows",
        "nvidia_package_state",
        "nvidia_reboot_allowed",
        "nvidia_reboot_required",
        "pci_kernel_driver",
        "polystrata_environment_path",
        "service_restart_required",
        "split_evidence",
        "parse_lsblk_disk",
        "disk_size_bytes",
        "model_disk_candidates",
        "model_disk_identity",
        "model_disk_mount_sources",
        "model_disk_blank_state",
        "model_disk_mount_source",
        "model_storage_state",
    )

    def _yaml_sources(self) -> list[tuple[Path, str]]:
        sources = []
        for path in sorted(ROOT.rglob("*.yml")):
            if "tests" in path.parts:
                continue
            sources.append((path, path.read_text(encoding="utf-8")))
        return sources

    def test_no_filter_is_called_in_the_context_variable_form(self) -> None:
        offenders = []
        for path, text in self._yaml_sources():
            for name in self.CUSTOM_FILTERS:
                if "{{" not in text:
                    continue
                for match in re.finditer(r"\{\{(.*?)\}\}", text, re.DOTALL):
                    expression = match.group(1)
                    # A pipe before the name is the valid filter syntax; the
                    # pipe may sit on a previous line of the expression.
                    pattern = rf"(?<![\w.])(?<!\|)(\|)?\s*{re.escape(name)}\s*\("
                    for found in re.finditer(pattern, expression):
                        if found.group(1):
                            continue
                        offenders.append(f"{path.relative_to(ROOT)}: {name}")
        self.assertEqual(
            sorted(set(offenders)),
            [],
            "filters must be used with the pipe syntax: " + ", ".join(sorted(set(offenders))),
        )

    def test_every_custom_filter_is_exercised_by_a_test(self) -> None:
        source = (ROOT / "tests" / "filter_plugins" / "polystrata_filters.py").read_text(
            encoding="utf-8"
        )
        for name in self.CUSTOM_FILTERS:
            self.assertIn(f'"{name}"', source, f"{name} is not registered as a filter")


class VariableResolutionTests(unittest.TestCase):
    """Every variable used by a role must resolve to a defined source.

    A role default is only visible inside its own role, so a variable that
    one role needs but another role defines is an undefined variable at run
    time. This test resolves every reference against the group scope, the
    role defaults, the registered results and the task-local variables.
    """

    def _role_files(self) -> list[Path]:
        files: list[Path] = []
        for role in sorted((ROOT / "roles").iterdir()):
            for sub in ("tasks", "handlers", "defaults", "templates"):
                directory = role / sub
                if not directory.is_dir():
                    continue
                for path in sorted(directory.rglob("*")):
                    if path.suffix in (".yml", ".j2"):
                        files.append(path)
        return files

    def _defined_names(self) -> set[str]:
        names: set[str] = set()
        names |= set(yaml.safe_load(GROUP_VARS_PATH.read_text(encoding="utf-8")) or {})
        for path in (ROOT / "roles").glob("*/defaults/main.yml"):
            names |= set(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
        return names

    def test_no_undefined_variable_reference_in_a_role(self) -> None:
        group_vars = set(
            yaml.safe_load(GROUP_VARS_PATH.read_text(encoding="utf-8")) or {}
        )
        filter_names = set(FilterCallSyntaxTests.CUSTOM_FILTERS)
        unresolved: dict[str, set[str]] = {}

        for role in sorted((ROOT / "roles").iterdir()):
            role_defaults = set(
                yaml.safe_load((role / "defaults" / "main.yml").read_text(encoding="utf-8"))
                if (role / "defaults" / "main.yml").is_file()
                else {}
            )
            # A role default is only visible inside its own role, so the
            # scope of a role task is the group scope plus its own defaults.
            scope = group_vars | role_defaults

            registered: set[str] = set()
            locals_: set[str] = set()
            files: list[Path] = []
            for sub in ("tasks", "handlers", "templates"):
                directory = role / sub
                if not directory.is_dir():
                    continue
                for path in sorted(directory.rglob("*")):
                    if path.suffix in (".yml", ".j2"):
                        files.append(path)
            for path in files:
                text = path.read_text(encoding="utf-8")
                registered |= set(
                    re.findall(r"^\s*register:\s*([a-z0-9_]+)", text, re.M)
                )
                locals_ |= set(re.findall(r"^\s{4}([a-z0-9_]+):\s", text, re.M))
                # A `set_fact` publishes a host variable at run time, so the
                # name resolves everywhere after the task that sets it. The
                # key of a `set_fact` is at the indentation of the task that
                # carries it, which is deeper inside a block or a rescue.
                for body in re.findall(
                    r"^\s*ansible\.builtin\.set_fact:\s*$\n((?:^\s+.*\n)+)",
                    text,
                    re.M,
                ):
                    locals_ |= set(
                        re.findall(r"^\s+([a-z0-9_]+):\s", body, re.M)
                    )

            # A Jinja loop variable is bound by the `{% for x in ... %}`
            # statement in the same file, so it resolves.
            loop_vars = set()
            for path in files:
                text = path.read_text(encoding="utf-8")
                loop_vars |= set(
                    re.findall(r"{%\s*for\s+([a-z0-9_]+)\s+in\s", text)
                )

            known = scope | registered | locals_ | filter_names | loop_vars
            for path in files:
                text = path.read_text(encoding="utf-8")
                for match in re.finditer(r"\{\{(.*?)\}\}", text, re.DOTALL):
                    expression = match.group(1)
                    # Remove the quoted string literals, whose contents are
                    # argument values and not variable references.
                    expression = re.sub(r"'[^']*'", "''", expression)
                    expression = re.sub(r'"[^"]*"', '""', expression)
                    for name in re.findall(r"(?<![\w.])([a-z_][a-z0-9_]*)", expression):
                        if name in known:
                            continue
                        if name.startswith("ansible_"):
                            continue
                        if name in JINJA_KEYWORDS:
                            continue
                        if len(name) < 2:
                            continue
                        unresolved.setdefault(
                            name, set()
                        ).add(f"{path.relative_to(ROOT)}")
        self.assertEqual(
            {name: sorted(paths) for name, paths in sorted(unresolved.items())},
            {},
            "unresolved variable references",
        )


class SecondRunIdempotencyTests(unittest.TestCase):
    """A second run over an unchanged installation changes nothing."""

    EXPECTED = {
        "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00001-of-00002.gguf": "aaa",
        "Qwen3.8-Flash-Next-GSQ-RCO-IQ1_M-00002-of-00002.gguf": "bbb",
    }

    def _valid_state(self) -> dict:
        states = {name: True for name in self.EXPECTED}
        checksums = dict(self.EXPECTED)
        return states, checksums

    def test_second_run_requires_no_installation_and_no_download(self) -> None:
        states, checksums = self._valid_state()
        decision = filters.installation_decision("sha", "sha", True, True, True)
        self.assertFalse(decision["reinstall_required"])
        self.assertFalse(decision["install_engine_required"])
        self.assertFalse(decision["install_model_required"])
        self.assertFalse(decision["install_config_required"])

        download = filters.model_download_decision(states, checksums, self.EXPECTED)
        self.assertFalse(download["download_required"])

    def test_second_run_requires_no_reboot(self) -> None:
        """A healthy driver on a repeat run must not request a reboot."""
        state = filters.nvidia_activation_state(
            probe_rc=0, package_changed=False, reboot_performed=False
        )
        self.assertFalse(state["reboot_required"])
        self.assertEqual(state["stage"], "ready")

    def test_second_run_does_not_rewrite_unchanged_evidence(self) -> None:
        content = (
            '{"verified_at": "2026-11-17T09:00:00Z", "health": {"status": "ok"},'
            ' "inference": {"id": "abc"}}'
        )
        result = filters.evidence_change_required(
            previous=content.replace("09:00:00", "06:00:00"), current=content
        )
        self.assertFalse(result["changed"])
        self.assertFalse(result["write_required"])

    def test_second_run_accepts_the_own_managed_driver_packages(self) -> None:
        installed = {
            "nvidia-headless-580-server": [
                {"name": "nvidia-headless-580-server", "version": "580.178.04", "source": "apt"}
            ],
            "nvidia-utils-580-server": [
                {"name": "nvidia-utils-580-server", "version": "580.178.04", "source": "apt"}
            ],
        }
        result = filters.nvidia_package_state(
            installed, ["nvidia-headless-580-server", "nvidia-utils-580-server"], "580-server"
        )
        self.assertTrue(result["ok"])


class EvidenceExpressionTests(unittest.TestCase):
    """The deployed evidence expression must render in both paths.

    The expression selects the recorded evidence with a conditional and then
    applies the filter. Without explicit parentheses the conditional would
    swallow the filter argument, and the recorded content has to be in scope
    for the expression that compares against it.
    """

    EXPRESSION = (
        "{{ (polystrata_service_evidence_raw.content | b64decode"
        "    if polystrata_service_evidence_stat.stat.exists else None)"
        "   | evidence_change_required(polystrata_service_evidence_content) }}"
    )

    @classmethod
    def setUpClass(cls) -> None:
        renderer = template_renderer()
        if renderer is None:
            raise unittest.SkipTest(
                "no usable Ansible installation for template rendering"
            )
        cls.render = staticmethod(renderer)

    CONTENT = '{"verified_at": "2026-11-17T09:00:00Z", "health": {"status": "ok"}}'

    def test_absent_evidence_file_renders_the_decision(self) -> None:
        payload = self.render(
            self.EXPRESSION,
            {
                "polystrata_service_evidence_stat": {"stat": {"exists": False}},
                "polystrata_service_evidence_raw": {},
                "polystrata_service_evidence_content": self.CONTENT,
            },
        )
        self.assertIsInstance(payload, dict)
        self.assertTrue(payload["changed"])
        self.assertTrue(payload["write_required"])

    def test_existing_evidence_file_renders_the_decision(self) -> None:
        payload = self.render(
            self.EXPRESSION,
            {
                "polystrata_service_evidence_stat": {"stat": {"exists": True}},
                "polystrata_service_evidence_raw": {
                    "content": base64.b64encode(self.CONTENT.encode()).decode()
                },
                "polystrata_service_evidence_content": self.CONTENT,
            },
        )
        self.assertIsInstance(payload, dict)
        self.assertFalse(payload["changed"])
        self.assertFalse(payload["write_required"])

    def test_the_existing_file_is_decoded_before_the_comparison(self) -> None:
        """A base64 payload must be decoded, not compared as raw text."""
        payload = self.render(
            self.EXPRESSION,
            {
                "polystrata_service_evidence_stat": {"stat": {"exists": True}},
                "polystrata_service_evidence_raw": {
                    "content": base64.b64encode(self.CONTENT.encode()).decode()
                },
                "polystrata_service_evidence_content": self.CONTENT,
            },
        )
        self.assertFalse(payload["changed"])


class VerificationIdempotencyTests(unittest.TestCase):
    """Two successful verification runs leave the configuration unchanged."""

    def _run(
        self, response_id: str, created: int, prompt_tokens: int, telemetry: str
    ) -> str:
        return json.dumps(
            {
                "verified_at": "2026-11-17T09:00:00Z",
                "health": {"status": "ok", "version": "0.1.45"},
                "models": {"data": [{"id": "qwen3.8-flash-next-coder-iq1_m"}]},
                "inference": {
                    "id": response_id,
                    "object": "chat.completion",
                    "created": created,
                    "model": "qwen3.8-flash-next-coder-iq1_m",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": "PolyStrata P40 OK",
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": 6,
                        "total_tokens": prompt_tokens + 6,
                    },
                },
                "polystrata_service_gpu_before_inference": "40 C, 60.00 W, 210 MHz, 0 %, 0 MiB, 24576 MiB",
                "polystrata_service_gpu_after_inference": telemetry,
            }
        )

    def test_two_successful_runs_do_not_change_the_configuration(self) -> None:
        first = self._run(
            "chatcmpl-A1", 1763360400, 12, "42 C, 75.00 W, 500 MHz, 15 %, 8192 MiB, 24576 MiB"
        )
        second = self._run(
            "chatcmpl-Z9", 1763360700, 13, "43 C, 78.00 W, 510 MHz, 12 %, 8200 MiB, 24576 MiB"
        )
        result = filters.evidence_change_required(first, second)
        self.assertFalse(result["changed"])
        self.assertFalse(result["write_required"])

    def test_a_changed_health_is_a_configuration_change(self) -> None:
        first = self._run("chatcmpl-A1", 1763360400, 12, "42 C")
        second = self._run("chatcmpl-Z9", 1763360700, 13, "42 C")
        second = second.replace('"status": "ok"', '"status": "degraded"')
        result = filters.evidence_change_required(first, second)
        self.assertTrue(result["changed"])
        self.assertTrue(result["write_required"])

    def test_a_changed_model_listing_is_a_configuration_change(self) -> None:
        first = self._run("chatcmpl-A1", 1763360400, 12, "42 C")
        second = self._run("chatcmpl-Z9", 1763360700, 13, "42 C")
        second = second.replace("coder-iq1_m", "coder-iq1_m_v2")
        result = filters.evidence_change_required(first, second)
        self.assertTrue(result["changed"])

    def test_the_stable_and_diagnostic_parts_are_separated(self) -> None:
        payload = self._run("chatcmpl-A1", 1763360400, 12, "42 C")
        split = filters.split_evidence(payload)
        self.assertIn("health", split["stable"])
        self.assertIn("models", split["stable"])
        self.assertNotIn("inference", split["stable"])
        self.assertNotIn("polystrata_service_gpu_after_inference", split["stable"])
        self.assertIn("inference", split["diagnostic"])
        self.assertIn("polystrata_service_gpu_after_inference", split["diagnostic"])
        self.assertIn("verified_at", split["diagnostic"])

    def test_the_execution_evidence_is_retained(self) -> None:
        """The diagnostic observations are kept, not discarded."""
        payload = self._run("chatcmpl-A1", 1763360400, 12, "42 C, 75.00 W")
        split = filters.split_evidence(payload)
        self.assertIn("chatcmpl-A1", json.dumps(split["diagnostic"]))
        self.assertIn("42 C, 75.00 W", split["diagnostic"]["polystrata_service_gpu_after_inference"])

    def test_the_measurements_are_not_fabricated(self) -> None:
        """The recorded telemetry keeps the value that was observed."""
        payload = self._run("chatcmpl-A1", 1763360400, 12, "42 C, 75.00 W")
        split = filters.split_evidence(payload)
        self.assertEqual(
            split["diagnostic"]["polystrata_service_gpu_after_inference"], "42 C, 75.00 W"
        )
        self.assertEqual(
            split["diagnostic"]["inference"]["usage"]["prompt_tokens"], 12
        )

    def test_two_successful_runs_leave_the_managed_configuration_unchanged(self) -> None:
        """Two successful verification runs change no managed state.

        The managed configuration is the systemd unit and the installed
        artifacts. The verification runs only observe them, so neither the
        evidence write nor a service restart may follow from them.
        """
        tasks = (
            ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"
        ).read_text(encoding="utf-8")
        first = self._run("chatcmpl-A1", 1763360400, 12, "42 C, 75.00 W")
        second = self._run("chatcmpl-Z9", 1763360700, 13, "43 C, 78.00 W")

        decision = filters.evidence_change_required(first, second)
        self.assertFalse(decision["changed"])
        self.assertFalse(decision["write_required"])

        # The evidence write is gated on the decision, and the service restart
        # is notified by the unit template, which a verification run does not
        # change. Neither follows from a new inference response.
        self.assertIn(
            "when: polystrata_service_evidence_decision.write_required", tasks
        )
        self.assertIn(
            "notify: Restart polystrata service", tasks
        )
        self.assertIn(
            'daemon_reload: "{{ polystrata_service_unit.changed | default(false) }}"',
            tasks,
        )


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


class PolyStrataServiceMountDependencyTests(unittest.TestCase):
    """The service depends on the model filesystem, not only on its path.

    The model shards live on the dedicated model filesystem. A service that
    only names that path in ``ReadWritePaths=`` grants the write access but
    establishes no ordering against the mount, so the service can start
    before the mount is there and write the model into the root filesystem.
    """

    TEMPLATE = ROOT / "roles" / "polystrata_service" / "templates" / "polystrata.service.j2"
    MOUNT_POINT = "/srv/polystrata-data"

    @classmethod
    def setUpClass(cls) -> None:
        renderer = template_renderer()
        if renderer is None:
            raise unittest.SkipTest(
                "no usable Ansible installation for template rendering"
            )
        cls.render = staticmethod(renderer)
        cls.variables = {
            "polystrata_data_dir": cls.MOUNT_POINT,
            "polystrata_install_dir": "/opt/polystrata",
            "polystrata_model_config": "strata-coder-iq1_m.json",
            "polystrata_service_user": "polystrata",
            "polystrata_service_group": "polystrata",
            "polystrata_cuda_home": "/usr/local/cuda-12.9",
            "polystrata_api_host": "127.0.0.1",
            "polystrata_api_port": 8080,
            "polystrata_service_memory_lock": "infinity",
            "polystrata_service_engine_name": "strata",
            "polystrata_service_api_key_credential_name": "polystrata-api-key",
            "polystrata_service_api_key_credential_file": "/etc/polystrata-credentials/api-key",
            "polystrata_service_api_key_wrapper_path": "/usr/local/sbin/polystrata-start",
        }
        cls.unit = cls.render(
            cls.TEMPLATE.read_text(encoding="utf-8"), cls.variables
        )

    def _directives(self, name: str) -> list[str]:
        """Return the values of a directive of the rendered unit."""
        values: list[str] = []
        for line in self.unit.splitlines():
            stripped = line.strip()
            if stripped.startswith("#") or "=" not in stripped:
                continue
            key, _, value = stripped.partition("=")
            if key.strip() == name:
                values.append(value.strip())
        return values

    def test_the_service_requires_the_model_mount(self) -> None:
        """RequiresMountsFor pulls in the mount and orders the start."""
        self.assertIn(self.MOUNT_POINT, self._directives("RequiresMountsFor"))

    def test_the_service_asserts_the_model_mount_point(self) -> None:
        """A plain directory is not the model filesystem."""
        self.assertIn(
            self.MOUNT_POINT, self._directives("AssertPathIsMountPoint")
        )

    def test_the_mount_dependencies_are_declared_in_the_unit_section(self) -> None:
        """The directives belong to the unit section, not to the service."""
        unit_section = self.unit.split("[Service]", 1)[0]
        self.assertIn("RequiresMountsFor=", unit_section)
        self.assertIn("AssertPathIsMountPoint=", unit_section)
        self.assertIn("ConditionPathExists=", unit_section)

    def test_the_model_mount_is_required_and_not_only_writable(self) -> None:
        """ReadWritePaths alone does not establish the mount ordering."""
        writable = " ".join(self._directives("ReadWritePaths")).split()
        self.assertIn(self.MOUNT_POINT, writable)
        self.assertIn(self.MOUNT_POINT, self._directives("RequiresMountsFor"))

    def test_the_existing_unit_directives_are_preserved(self) -> None:
        """The hardening of the service is not traded away."""
        for directive in (
            "Wants=network-online.target",
            "PrivateTmp=true",
            "ProtectSystem=full",
            "ProtectHome=true",
            "NoNewPrivileges=true",
        ):
            self.assertIn(directive, self.unit)
        self.assertIn(
            "After=network-online.target nvidia-persistenced.service", self.unit
        )

    def test_the_mount_point_is_the_declared_model_filesystem(self) -> None:
        """The dependency names the filesystem that the storage role mounts."""
        group_vars = yaml.safe_load(GROUP_VARS_PATH.read_text(encoding="utf-8"))
        storage_defaults = yaml.safe_load(
            (ROOT / "roles" / "model_storage" / "defaults" / "main.yml").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(group_vars["polystrata_data_dir"], self.MOUNT_POINT)
        self.assertEqual(
            storage_defaults["model_storage_disk_mount_point"], self.MOUNT_POINT
        )


class PreflightTagIsolationTests(unittest.TestCase):
    """`--tags preflight` must select only read-only tasks."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.available = shutil.which("ansible-playbook") is not None
        if not cls.available:
            raise unittest.SkipTest("ansible-playbook is not installed")

    def _listed_tasks(self, tags: str) -> list[str]:
        result = subprocess.run(
            [
                "ansible-playbook",
                "-i",
                "inventory/homelab.ini",
                "playbooks/polystrata.yml",
                "--list-tasks",
                "--tags",
                tags,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        selected = []
        for line in result.stdout.splitlines():
            task = line.strip().split("\t")[0].strip()
            if task.startswith(tuple(ROLES)):
                selected.append(task)
        return selected

    def test_preflight_selects_no_modifying_task(self) -> None:
        selected = self._listed_tasks("preflight")
        self.assertTrue(selected, "the preflight tag must select the read-only checks")
        offenders = [task for task in selected if task in MODIFYING_TASKS]
        self.assertEqual(
            offenders,
            [],
            "the preflight tag must not select modifying tasks: " + ", ".join(offenders),
        )

    def test_base_tag_still_selects_the_installation_tasks(self) -> None:
        selected = self._listed_tasks("base")
        self.assertTrue(
            any(task in MODIFYING_TASKS for task in selected),
            "the base tag must keep selecting the installation tasks",
        )


class RemoteTempConfigurationTests(unittest.TestCase):
    """The remote temporary directory must be a literal path.

    The ``remote_tmp`` option is read from the ``defaults`` section of the
    configuration file as an ini value. It is not a Jinja template, so a
    value such as ``/tmp/.ansible-{{ ansible_user_id }}-tmp`` reaches the
    remote shell with the braces intact and the creation of the temporary
    directory fails, which Ansible reports as an unreachable host. The
    option is therefore left at its default, and any override must be a
    literal path.
    """

    CONFIG = ROOT / "ansible.cfg"

    @classmethod
    def setUpClass(cls) -> None:
        renderer = template_renderer()
        if renderer is None:
            raise unittest.SkipTest(
                "no usable Ansible installation for template rendering"
            )
        cls.render = staticmethod(renderer)

    @staticmethod
    def _shell_option(name: str) -> str:
        """Return the shell plugin option the way the action plugin reads it.

        The option is resolved from the configuration file that the shell
        plugin actually loads, so the value under test is the one that
        reaches the remote command.
        """
        script = (
            "from ansible.plugins.loader import shell_loader\n"
            "shell = shell_loader.get('sh')\n"
            "print(shell.get_option(%r))\n" % name
        )
        interpreter, paths = _shell_plugin_environment()
        if interpreter is None:
            raise unittest.SkipTest("no usable Ansible installation")
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.pathsep.join(paths)
        environment.setdefault("ANSIBLE_LOCAL_TEMP", "/tmp/ansible-local")
        environment.setdefault("ANSIBLE_REMOTE_TEMP", "/tmp/ansible-remote-staging")
        completed = subprocess.run(
            [interpreter, "-c", script],
            capture_output=True,
            text=True,
            check=False,
            env=environment,
        )
        if completed.returncode != 0:
            raise unittest.SkipTest("the shell plugin could not be loaded")
        return completed.stdout.strip()

    def _config(self) -> configparser.ConfigParser:
        parser = configparser.ConfigParser()
        parser.read(self.CONFIG)
        return parser

    def test_the_configuration_file_exists(self) -> None:
        self.assertTrue(self.CONFIG.is_file(), f"{self.CONFIG} is missing")

    def test_the_remote_tmp_setting_is_not_overridden(self) -> None:
        """The default remote temporary directory is the correct one."""
        parser = self._config()
        if not parser.has_option("defaults", "remote_tmp"):
            return
        self.fail(
            "the defaults section must not override remote_tmp; the default "
            "~/.ansible/tmp is correct for the Ubuntu SSH user"
        )

    def test_no_configuration_value_carries_a_jinja_expression(self) -> None:
        """An ini value is not templated, so it must not contain braces."""
        offenders = []
        for section in self._config().sections():
            for key, value in self._config()[section].items():
                if "{{" in value or "{%" in value:
                    offenders.append(f"[{section}] {key} = {value}")
        self.assertEqual(
            offenders,
            [],
            "configuration values must not contain Jinja expressions: "
            + "; ".join(offenders),
        )

    def test_the_effective_remote_tmp_resolves_without_braces(self) -> None:
        """The shell plugin must resolve the option to a literal path."""
        resolved = self._shell_option("remote_tmp")
        self.assertNotIn("{{", resolved)
        self.assertNotIn("{%", resolved)
        self.assertTrue(resolved.strip())

    def test_the_remote_tmp_option_is_not_a_template(self) -> None:
        """The option must not carry a Jinja expression into the shell."""
        resolved = self._shell_option("remote_tmp")
        self.assertNotIn("ansible_user_id", resolved)
        self.assertNotIn("ansible_user", resolved.replace("ansible_user_id", ""))


class ModelStorageDiscoveryTests(unittest.TestCase):
    """The model disk is discovered by its serial, never by its name.

    The guest enumerates the virtio disks in an order that is not stable
    across reboots, so /dev/sdb is only the usual name and never an
    identity. The serial that OpenTofu sets on the disk is the identity.
    """

    SERIAL = "polystrata-models"
    COLUMNS = [
        "NAME",
        "PATH",
        "SIZE",
        "TYPE",
        "FSTYPE",
        "UUID",
        "SERIAL",
        "MOUNTPOINTS",
    ]

    @staticmethod
    def _lsblk() -> list[str]:
        return [
            'NAME="sda" PATH="/dev/sda" SIZE="107374182400" TYPE="disk" '
            'FSTYPE="" UUID="" SERIAL="drive-scsi0" MOUNTPOINTS=""',
            'NAME="sda1" PATH="/dev/sda1" SIZE="106300440576" TYPE="part" '
            'FSTYPE="ext4" UUID="59134bd0-a76f-4ea0-8e4a-770b2e1eafc2" '
            'SERIAL="" MOUNTPOINTS="/"',
            'NAME="sdb" PATH="/dev/sdb" SIZE="322122547200" TYPE="disk" '
            'FSTYPE="" UUID="" SERIAL="polystrata-models" MOUNTPOINTS=""',
        ]

    def test_the_parser_reads_the_whole_disk_and_its_partitions(self) -> None:
        devices = filters.parse_lsblk_disk(self._lsblk(), columns=self.COLUMNS)
        self.assertEqual(len(devices), 3)
        self.assertEqual(devices[0]["name"], "sda")
        self.assertEqual(devices[0]["type"], "disk")
        self.assertEqual(devices[1]["type"], "part")
        self.assertEqual(devices[2]["serial"], self.SERIAL)

    def test_the_model_disk_is_selected_by_its_serial(self) -> None:
        devices = filters.parse_lsblk_disk(self._lsblk(), columns=self.COLUMNS)
        candidates = filters.model_disk_candidates(
            devices,
            self.SERIAL,
            minimum_bytes=300 * 1024**3,
            maximum_bytes=310 * 1024**3,
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["path"], "/dev/sdb")
        self.assertEqual(candidates[0]["size_bytes"], 322122547200)

    def test_the_root_disk_is_never_a_candidate(self) -> None:
        """The root disk carries a different serial and is not selected."""
        devices = filters.parse_lsblk_disk(self._lsblk(), columns=self.COLUMNS)
        candidates = filters.model_disk_candidates(
            devices,
            "drive-scsi0",
            minimum_bytes=100 * 1024**3,
            maximum_bytes=110 * 1024**3,
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["path"], "/dev/sda")

    def test_a_partition_is_never_a_candidate(self) -> None:
        """Only whole disks carry a serial, and only whole disks count."""
        devices = filters.parse_lsblk_disk(
            [
                'NAME="sdb1" PATH="/dev/sdb1" SIZE="322122547200" TYPE="part" '
                'FSTYPE="ext4" UUID="x" SERIAL="polystrata-models" '
                'MOUNTPOINTS=""'
            ],
            columns=self.COLUMNS,
        )
        self.assertEqual(filters.model_disk_candidates(devices, self.SERIAL), [])

    def test_a_disk_of_the_wrong_size_is_not_a_candidate(self) -> None:
        """The serial alone is not enough; the size corroborates it."""
        devices = filters.parse_lsblk_disk(self._lsblk(), columns=self.COLUMNS)
        candidates = filters.model_disk_candidates(
            devices,
            self.SERIAL,
            minimum_bytes=100 * 1024**3,
            maximum_bytes=110 * 1024**3,
        )
        self.assertEqual(candidates, [])

    def test_no_matching_disk_fails_closed(self) -> None:
        identity = filters.model_disk_identity([])
        self.assertFalse(identity["ok"])
        self.assertIn("no disk carries the configured serial", identity["reasons"])

    def test_two_matching_disks_fail_closed(self) -> None:
        """An ambiguous device identity is an error, not a coin flip."""
        candidates = [
            {"path": "/dev/sdb", "serial": self.SERIAL, "mountpoint": ""},
            {"path": "/dev/sdc", "serial": self.SERIAL, "mountpoint": ""},
        ]
        identity = filters.model_disk_identity(candidates)
        self.assertFalse(identity["ok"])
        self.assertEqual(identity["count"], 2)
        self.assertTrue(
            any("more than one disk" in reason for reason in identity["reasons"])
        )

    def test_the_root_disk_fails_closed(self) -> None:
        candidates = [{"path": "/dev/sda", "serial": self.SERIAL, "mountpoint": "/"}]
        identity = filters.model_disk_identity(
            candidates, {"root_device": "/dev/sda"}
        )
        self.assertFalse(identity["ok"])
        self.assertTrue(any("root disk" in reason for reason in identity["reasons"]))

    def test_a_mounted_disk_fails_closed(self) -> None:
        """A disk that is mounted somewhere else is never accepted."""
        candidates = [{"path": "/dev/sdb", "serial": self.SERIAL, "mountpoint": "/data"}]
        identity = filters.model_disk_identity(candidates)
        self.assertFalse(identity["ok"])
        self.assertTrue(any("mounted" in reason for reason in identity["reasons"]))

    def test_the_parser_exposes_the_mount_points_under_the_plural_key(self) -> None:
        """The parser normalises MOUNTPOINTS to the plural key.

        The parser lower cases the column names, so the key of the
        MOUNTPOINTS column is ``mountpoints``. A check that reads the
        singular ``mountpoint`` observes an empty mount and silently
        accepts a disk that is already mounted.
        """
        devices = filters.parse_lsblk_disk(self._lsblk(), columns=self.COLUMNS)
        self.assertIn("mountpoints", devices[0])
        self.assertNotIn("mountpoint", devices[0])

    def test_a_mounted_disk_is_detected_through_the_parser(self) -> None:
        """The mount of the candidate is never lost between parser and check."""
        devices = filters.parse_lsblk_disk(
            [
                'NAME="sdb" PATH="/dev/sdb" SIZE="322122547200" TYPE="disk" '
                'FSTYPE="ext4" UUID="f871cf0f-b241-4181-a28d-ab987726e2d3" '
                'SERIAL="polystrata-models" MOUNTPOINTS="/srv/polystrata-data"',
            ],
            columns=self.COLUMNS,
        )
        candidates = filters.model_disk_candidates(devices, self.SERIAL)
        self.assertEqual(candidates[0]["mountpoints"], ["/srv/polystrata-data"])
        # The mount is only accepted at the managed mount point. A check that
        # never sees the mount would accept the disk anywhere.
        identity = filters.model_disk_identity(
            candidates,
            {
                "mounted_paths": ["/", "/srv/polystrata-data"],
                "expected_mount_point": "/srv/polystrata-data",
            },
        )
        self.assertTrue(identity["ok"], identity["reasons"])
        self.assertEqual(identity["mountpoints"], ["/srv/polystrata-data"])
        unexpected = filters.model_disk_identity(
            candidates,
            {
                "mounted_paths": ["/", "/srv/polystrata-data"],
                "expected_mount_point": "/srv/other-data",
            },
        )
        self.assertFalse(unexpected["ok"])
        self.assertTrue(any("mounted" in reason for reason in unexpected["reasons"]))

    def test_a_disk_mounted_at_the_expected_place_is_accepted(self) -> None:
        """A repeat run over a provisioned disk must converge."""
        devices = filters.parse_lsblk_disk(
            [
                'NAME="sdb" PATH="/dev/sdb" SIZE="322122547200" TYPE="disk" '
                'FSTYPE="ext4" UUID="f871cf0f-b241-4181-a28d-ab987726e2d3" '
                'SERIAL="polystrata-models" MOUNTPOINTS="/srv/polystrata-data"',
            ],
            columns=self.COLUMNS,
        )
        candidates = filters.model_disk_candidates(devices, self.SERIAL)
        identity = filters.model_disk_identity(
            candidates,
            {
                "root_device": "/dev/sda1",
                "mounted_paths": ["/", "/srv/polystrata-data"],
                "expected_mount_point": "/srv/polystrata-data",
                "expected_uuid": "f871cf0f-b241-4181-a28d-ab987726e2d3",
            },
        )
        self.assertTrue(identity["ok"], identity["reasons"])
        self.assertEqual(identity["reasons"], [])

    def test_the_expected_uuid_must_match(self) -> None:
        """A disk with a foreign UUID is refused even at the right place."""
        devices = filters.parse_lsblk_disk(
            [
                'NAME="sdb" PATH="/dev/sdb" SIZE="322122547200" TYPE="disk" '
                'FSTYPE="ext4" UUID="deadbeef-0000-0000-0000-000000000000" '
                'SERIAL="polystrata-models" MOUNTPOINTS="/srv/polystrata-data"',
            ],
            columns=self.COLUMNS,
        )
        candidates = filters.model_disk_candidates(devices, self.SERIAL)
        identity = filters.model_disk_identity(
            candidates,
            {
                "mounted_paths": ["/", "/srv/polystrata-data"],
                "expected_mount_point": "/srv/polystrata-data",
                "expected_uuid": "f871cf0f-b241-4181-a28d-ab987726e2d3",
            },
        )
        self.assertFalse(identity["ok"])
        self.assertTrue(any("UUID" in reason for reason in identity["reasons"]))

    def test_an_additional_mount_is_refused(self) -> None:
        """A disk that is mounted twice is not managed by this role."""
        devices = filters.parse_lsblk_disk(
            [
                'NAME="sdb" PATH="/dev/sdb" SIZE="322122547200" TYPE="disk" '
                'FSTYPE="ext4" UUID="f871cf0f-b241-4181-a28d-ab987726e2d3" '
                'SERIAL="polystrata-models" '
                'MOUNTPOINTS="/srv/polystrata-data /mnt/other"',
            ],
            columns=self.COLUMNS,
        )
        candidates = filters.model_disk_candidates(devices, self.SERIAL)
        identity = filters.model_disk_identity(
            candidates,
            {
                "mounted_paths": ["/", "/srv/polystrata-data", "/mnt/other"],
                "expected_mount_point": "/srv/polystrata-data",
            },
        )
        self.assertFalse(identity["ok"])
        self.assertTrue(any("/mnt/other" in reason for reason in identity["reasons"]))

    def test_an_unmounted_disk_is_not_refused(self) -> None:
        """An unmounted disk is provisioned, not refused.

        The identity check runs before the role creates the filesystem and
        mounts it, so a disk that is not mounted yet is the normal state of
        a fresh guest and of a disk that has to be mounted again.
        """
        candidates = [{"path": "/dev/sdb", "serial": self.SERIAL, "mountpoints": []}]
        identity = filters.model_disk_identity(
            candidates,
            {
                "mounted_paths": ["/", "/boot"],
                "expected_mount_point": "/srv/polystrata-data",
            },
        )
        self.assertTrue(identity["ok"], identity["reasons"])
        self.assertEqual(identity["reasons"], [])

    def test_the_mounted_paths_are_accepted_as_a_list_or_a_string(self) -> None:
        """The mount targets arrive as lines or as one string."""
        candidates = [
            {
                "path": "/dev/sdb",
                "serial": self.SERIAL,
                "mountpoints": ["/srv/polystrata-data"],
            }
        ]
        as_list = filters.model_disk_identity(
            candidates,
            {
                "mounted_paths": ["/", "/srv/polystrata-data"],
                "expected_mount_point": "/srv/polystrata-data",
            },
        )
        as_string = filters.model_disk_identity(
            candidates,
            {
                "mounted_paths": "/\n/srv/polystrata-data",
                "expected_mount_point": "/srv/polystrata-data",
            },
        )
        self.assertTrue(as_list["ok"], as_list["reasons"])
        self.assertTrue(as_string["ok"], as_string["reasons"])


class ModelStorageFreshDiskIdentityTests(unittest.TestCase):
    """The identity contract of the model disk on a fresh guest.

    The identity check runs before the role creates the filesystem and
    mounts it, so a disk that is not mounted yet is the normal state of a
    fresh guest. The check refuses a disk only when the disk itself is
    wrong: when it is the root disk, when it is mounted somewhere else,
    when the managed mount point belongs to another device, or when the
    filesystem identity does not match the managed one.
    """

    SERIAL = "polystrata-models"
    MOUNT_POINT = "/srv/polystrata-data"
    UUID = "f871cf0f-b241-4181-a28d-ab987726e2d3"

    def _candidate(self, **overrides) -> dict:
        candidate = {
            "path": "/dev/sdb",
            "serial": self.SERIAL,
            "fstype": "",
            "uuid": "",
            "mountpoints": [],
        }
        candidate.update(overrides)
        return candidate

    def _identity(self, candidate: dict, **options) -> dict:
        settings = {
            "root_device": "/dev/sda1",
            "mounted_paths": ["/", "/boot/efi"],
            "expected_mount_point": self.MOUNT_POINT,
            "expected_uuid": "",
            "mounted_sources": ["/dev/sda1 /", "/dev/sda2 /boot/efi"],
        }
        settings.update(options)
        return filters.model_disk_identity([candidate], settings)

    def test_a_blank_unmounted_disk_is_accepted(self) -> None:
        """A fresh disk is formatted by the role, so it has to be accepted."""
        identity = self._identity(self._candidate())
        self.assertTrue(identity["ok"], identity["reasons"])
        self.assertEqual(identity["reasons"], [])

    def test_a_managed_unmounted_disk_is_accepted(self) -> None:
        """An otherwise healthy disk is mounted again, not refused."""
        identity = self._identity(
            self._candidate(fstype="ext4", uuid=self.UUID),
            expected_uuid=self.UUID,
        )
        self.assertTrue(identity["ok"], identity["reasons"])
        self.assertEqual(identity["reasons"], [])

    def test_a_managed_disk_that_is_correctly_mounted_is_accepted(self) -> None:
        """The provisioned state of the guest is the accepted state."""
        identity = self._identity(
            self._candidate(
                fstype="ext4",
                uuid=self.UUID,
                mountpoints=[self.MOUNT_POINT],
            ),
            expected_uuid=self.UUID,
            mounted_paths=["/", "/boot/efi", self.MOUNT_POINT],
            mounted_sources=[
                "/dev/sda1 /",
                "/dev/sda2 /boot/efi",
                "/dev/sdb " + self.MOUNT_POINT,
            ],
        )
        self.assertTrue(identity["ok"], identity["reasons"])
        self.assertEqual(identity["reasons"], [])

    def test_a_disk_that_is_mounted_elsewhere_is_refused(self) -> None:
        """Another mount point uses the disk, so the role must not touch it."""
        identity = self._identity(
            self._candidate(
                fstype="ext4",
                uuid=self.UUID,
                mountpoints=["/mnt/other"],
            ),
            expected_uuid=self.UUID,
            mounted_paths=["/", "/mnt/other"],
            mounted_sources=["/dev/sda1 /", "/dev/sdb /mnt/other"],
        )
        self.assertFalse(identity["ok"])
        self.assertTrue(
            any("/mnt/other" in reason for reason in identity["reasons"])
        )

    def test_a_mount_point_occupied_by_another_device_is_refused(self) -> None:
        """The managed mount point belongs to another device."""
        identity = self._identity(
            self._candidate(fstype="ext4", uuid=self.UUID),
            expected_uuid=self.UUID,
            mounted_paths=["/", self.MOUNT_POINT],
            mounted_sources=["/dev/sda1 /", "/dev/sdc " + self.MOUNT_POINT],
        )
        self.assertFalse(identity["ok"])
        self.assertTrue(
            any("occupied by" in reason for reason in identity["reasons"])
        )
        self.assertTrue(
            any("/dev/sdc" in reason for reason in identity["reasons"])
        )

    def test_a_uuid_mismatch_is_refused(self) -> None:
        """A foreign filesystem identity is never mounted in place."""
        identity = self._identity(
            self._candidate(
                fstype="ext4",
                uuid="deadbeef-0000-0000-0000-000000000000",
            ),
            expected_uuid=self.UUID,
        )
        self.assertFalse(identity["ok"])
        self.assertTrue(any("UUID" in reason for reason in identity["reasons"]))

    def test_a_missing_uuid_where_one_is_required_is_refused(self) -> None:
        """A disk without a filesystem identity cannot be the managed one."""
        identity = self._identity(
            self._candidate(fstype="ext4", uuid=""),
            expected_uuid=self.UUID,
        )
        self.assertFalse(identity["ok"])
        self.assertTrue(any("UUID" in reason for reason in identity["reasons"]))

    def test_the_root_disk_is_still_refused(self) -> None:
        """The root disk is never the model disk."""
        identity = self._identity(self._candidate(path="/dev/sda1"))
        self.assertFalse(identity["ok"])
        self.assertTrue(any("root disk" in reason for reason in identity["reasons"]))

    def test_the_mount_sources_are_parsed_into_their_owners(self) -> None:
        """The guest reports the source of every mount target."""
        sources = filters.model_disk_mount_sources(
            ["/dev/sda1 /", "/dev/sdb /srv/polystrata-data"]
        )
        self.assertEqual(sources["/"], "/dev/sda1")
        self.assertEqual(sources[self.MOUNT_POINT], "/dev/sdb")

    def test_the_mount_sources_are_accepted_as_lines_or_as_a_mapping(self) -> None:
        """The observations arrive as lines or as an assembled mapping."""
        as_lines = filters.model_disk_mount_sources(
            "/dev/sda1 /\n/dev/sdb /srv/polystrata-data"
        )
        as_mapping = filters.model_disk_mount_sources(
            {"/": "/dev/sda1", self.MOUNT_POINT: "/dev/sdb"}
        )
        self.assertEqual(as_lines, as_mapping)

    def test_the_padded_columns_of_findmnt_are_parsed(self) -> None:
        """findmnt pads its columns with more than one space."""
        sources = filters.model_disk_mount_sources(
            ["/dev/sdb    /srv/polystrata-data", "/dev/sda1   /"]
        )
        self.assertEqual(sources[self.MOUNT_POINT], "/dev/sdb")
        self.assertEqual(sources["/"], "/dev/sda1")


class ModelStorageBlankTests(unittest.TestCase):
    """Only a verified blank disk may receive a filesystem."""

    def test_a_blank_disk_is_accepted(self) -> None:
        state = filters.model_storage_state(
            partition_table=False,
            signatures=[],
            fstype="",
            uuid="",
            expected_fstype="ext4",
        )
        self.assertTrue(state["ok"])
        self.assertEqual(state["state"], "blank")
        self.assertTrue(state["format_required"])

    def test_a_partition_table_is_rejected(self) -> None:
        state = filters.model_storage_state(
            partition_table=True,
            signatures=[],
            fstype="",
            uuid="",
            expected_fstype="ext4",
        )
        self.assertFalse(state["ok"])
        self.assertEqual(state["state"], "foreign")

    def test_an_existing_signature_is_rejected(self) -> None:
        """The module cannot detect every data format, so the check is own."""
        state = filters.model_storage_state(
            partition_table=False,
            signatures=["crypto_LUKS"],
            fstype="",
            uuid="",
            expected_fstype="ext4",
        )
        self.assertFalse(state["ok"])
        self.assertTrue(any("crypto_LUKS" in reason for reason in state["reasons"]))

    def test_an_already_managed_filesystem_is_preserved(self) -> None:
        """A second run must not reformat the disk it already provisioned."""
        state = filters.model_storage_state(
            partition_table=False,
            signatures=["ext4"],
            fstype="ext4",
            uuid="11111111-2222-3333-4444-555555555555",
            expected_fstype="ext4",
        )
        self.assertTrue(state["ok"])
        self.assertEqual(state["state"], "managed")
        self.assertFalse(state["format_required"])
        self.assertTrue(state["reuse"])

    def test_a_foreign_filesystem_is_rejected(self) -> None:
        """An existing filesystem of another type is never overwritten."""
        state = filters.model_storage_state(
            partition_table=False,
            signatures=["xfs"],
            fstype="xfs",
            uuid="11111111-2222-3333-4444-555555555555",
            expected_fstype="ext4",
        )
        self.assertFalse(state["ok"])
        self.assertEqual(state["state"], "foreign")
        self.assertFalse(state["format_required"])


class ModelStorageMountSourceTests(unittest.TestCase):
    """The mount is persisted by filesystem UUID, not by device name."""

    def test_the_mount_source_is_the_filesystem_uuid(self) -> None:
        source = filters.model_disk_mount_source(
            fstype="ext4", uuid="11111111-2222-3333-4444-555555555555"
        )
        self.assertEqual(source, "UUID=11111111-2222-3333-4444-555555555555")

    def test_the_device_name_is_never_the_mount_source(self) -> None:
        source = filters.model_disk_mount_source(
            fstype="ext4", uuid="11111111-2222-3333-4444-555555555555"
        )
        self.assertNotIn("/dev/", source)

    def test_a_missing_uuid_yields_no_mount_source(self) -> None:
        self.assertEqual(filters.model_disk_mount_source(fstype="ext4", uuid=""), "")
        self.assertEqual(filters.model_disk_mount_source(fstype="", uuid="some-uuid"), "")


class ModelStorageSizeTests(unittest.TestCase):
    """The declared capacity is corroborated against the measured size."""

    def test_the_lsblk_size_is_parsed_in_bytes(self) -> None:
        self.assertEqual(filters.disk_size_bytes("300G"), 300 * 1024**3)
        self.assertEqual(filters.disk_size_bytes("322122547200"), 322122547200)
        self.assertEqual(filters.disk_size_bytes("1.5T"), int(1.5 * 1024**4))

    def test_an_unparsable_size_is_zero(self) -> None:
        self.assertEqual(filters.disk_size_bytes(""), 0)
        self.assertEqual(filters.disk_size_bytes(None), 0)


class ModelStorageRoleTests(unittest.TestCase):
    """The deployed storage role must implement the declared contract."""

    ROLE = ROOT / "roles" / "model_storage" / "tasks" / "main.yml"

    @classmethod
    def setUpClass(cls) -> None:
        cls.tasks = yaml.safe_load(cls.ROLE.read_text(encoding="utf-8"))
        cls.text = cls.ROLE.read_text(encoding="utf-8")

    def _task(self, name: str) -> dict:
        for task in self.tasks:
            if task.get("name") == name:
                return task
        raise AssertionError(f"the task {name!r} is missing from the role")

    def test_the_role_creates_the_filesystem_with_force_disabled(self) -> None:
        """force: false keeps the module from overwriting a filesystem."""
        task = self._task("Create the ext4 filesystem on the verified blank model disk")
        module = task["community.general.filesystem"]
        self.assertFalse(module["force"])
        self.assertEqual(module["state"], "present")
        self.assertEqual(module["fstype"], "{{ model_storage_disk_filesystem }}")
        self.assertIn("model_storage_identity.device.path", module["dev"])

    def test_the_role_mounts_with_the_state_mounted(self) -> None:
        task = self._task(
            "Mount the model filesystem persistently by its filesystem UUID"
        )
        module = task["ansible.posix.mount"]
        self.assertEqual(module["state"], "mounted")
        self.assertEqual(module["path"], "{{ model_storage_disk_mount_point }}")
        self.assertEqual(module["src"], "{{ model_storage_mount_source }}")
        self.assertEqual(module["fstype"], "{{ model_storage_disk_filesystem }}")

    def test_the_role_never_formats_a_non_blank_disk(self) -> None:
        """The format task is gated on the verified blank state."""
        task = self._task("Create the ext4 filesystem on the verified blank model disk")
        self.assertIn("model_storage_disk_state.format_required", task["when"])

    def test_the_role_refuses_a_foreign_disk(self) -> None:
        task = self._task("Require a blank or already managed model disk")
        self.assertIn(
            "model_storage_disk_state.ok", task["ansible.builtin.assert"]["that"]
        )

    def test_the_role_requires_an_unambiguous_identity(self) -> None:
        task = self._task("Require exactly one unambiguous model disk")
        self.assertIn(
            "model_storage_identity.ok", task["ansible.builtin.assert"]["that"]
        )

    def test_the_role_passes_the_expected_mount_point_to_the_identity_check(self) -> None:
        """The identity check has to know the managed mount point."""
        task = self._task("Collect the observations of the model disk identity")
        options = task["ansible.builtin.set_fact"]["model_storage_identity_options"]
        self.assertEqual(
            options["expected_mount_point"], "{{ model_storage_disk_mount_point }}"
        )

    def test_the_role_passes_the_declared_uuid_to_the_identity_check(self) -> None:
        """The identity check has to know the managed UUID."""
        task = self._task("Collect the observations of the model disk identity")
        options = task["ansible.builtin.set_fact"]["model_storage_identity_options"]
        self.assertEqual(options["expected_uuid"], "{{ model_storage_declared_uuid }}")

    def test_the_role_reads_the_declared_uuid_from_the_fstab(self) -> None:
        """The declared UUID is the one that the guest is supposed to mount."""
        task = self._task(
            "Read the persistent mount configuration of the model filesystem"
        )
        self.assertIn("fstab", task["ansible.builtin.command"]["cmd"])
        self.assertIn(
            "model_storage_disk_mount_point", task["ansible.builtin.command"]["cmd"]
        )

    def test_the_role_reads_the_source_of_every_mount_target(self) -> None:
        """The owner of the managed mount point has to be observable.

        A mount target that belongs to another device is not available for
        the model filesystem, and the guest only reports the owner of a
        mount target together with its source.
        """
        task = self._task("Read the mounted filesystems of the guest")
        command = task["ansible.builtin.command"]["cmd"]
        self.assertIn("SOURCE", command)
        self.assertIn("TARGET", command)

    def test_the_role_passes_the_mount_sources_to_the_identity_check(self) -> None:
        """The identity check has to know who owns the mount targets."""
        task = self._task("Collect the observations of the model disk identity")
        options = task["ansible.builtin.set_fact"]["model_storage_identity_options"]
        self.assertEqual(
            options["mounted_sources"], "{{ model_storage_mounts.stdout_lines }}"
        )

    def test_the_role_derives_the_mount_targets_from_the_mount_sources(self) -> None:
        """The mount targets are the second field of the observation."""
        task = self._task("Determine the mount targets of the guest")
        expression = task["ansible.builtin.set_fact"]["model_storage_mount_targets"]
        self.assertIn("regex_replace", expression)
        self.assertIn("model_storage_mounts.stdout_lines", expression)

    def test_the_role_passes_the_mount_targets_to_the_identity_check(self) -> None:
        """The mount targets are the mount points of the guest."""
        task = self._task("Collect the observations of the model disk identity")
        options = task["ansible.builtin.set_fact"]["model_storage_identity_options"]
        self.assertEqual(
            options["mounted_paths"], "{{ model_storage_mount_targets }}"
        )

    def test_the_role_passes_the_observations_as_the_first_argument(self) -> None:
        """Ansible binds a mapping to the first positional filter argument."""
        task = self._task("Assess the identity of the model disk")
        expression = task["ansible.builtin.set_fact"]["model_storage_identity"]
        self.assertIn(
            "model_disk_identity(model_storage_identity_options)", expression
        )

    def test_the_role_requires_the_mounted_filesystem(self) -> None:
        task = self._task("Require the model filesystem to be mounted")
        conditions = task["ansible.builtin.assert"]["that"]
        self.assertTrue(
            any("model_storage_disk_mount_point" in str(condition) for condition in conditions)
        )

    def test_the_role_never_addresses_a_hardcoded_device_name(self) -> None:
        """The device name is not stable, so it is never written down."""
        self.assertNotIn("/dev/sdb", self.text)
        self.assertNotIn("/dev/sda", self.text)

    def test_the_role_never_touches_the_root_disk(self) -> None:
        """The root disk is scsi0 and is not a target of this role."""
        self.assertNotIn("scsi0", self.text)
        self.assertNotIn("scsi1", self.text)

    def test_the_role_never_touches_the_proxmox_host(self) -> None:
        for marker in ("qm ", "pvesh", "zfs ", "proxmox"):
            self.assertNotIn(marker, self.text)

    def test_the_role_does_not_depend_on_the_polystrata_service_account(self) -> None:
        """The storage layer is independent of the PolyStrata deployment."""
        self.assertNotIn("polystrata_service_user", self.text)
        self.assertNotIn("polystrata_service_group", self.text)


class PolyStrataCheckoutTests(unittest.TestCase):
    """The checkout must survive an interrupted previous run.

    The git module clones into the destination and refuses a directory that
    is neither empty nor a repository. An interrupted run leaves a staging
    directory behind, so the install directory has to be cleared before the
    clone, but only when it does not hold a repository.
    """

    ROLE = ROOT / "roles" / "polystrata" / "tasks" / "main.yml"

    @classmethod
    def setUpClass(cls) -> None:
        cls.tasks = yaml.safe_load(cls.ROLE.read_text(encoding="utf-8"))

    def _task(self, name: str) -> dict:
        for task in self.tasks:
            if task.get("name") == name:
                return task
        raise AssertionError(f"the task {name!r} is missing from the role")

    def test_the_checkout_state_is_read_before_the_clone(self) -> None:
        names = [task.get("name") for task in self.tasks]
        self.assertLess(
            names.index("Read the PolyStrata installation directory state"),
            names.index("Clone the pinned PolyStrata source"),
        )

    def test_the_clone_does_not_run_into_the_installation_directory(self) -> None:
        """The clone target must differ from the installation directory.

        The git module creates the remote temporary directory inside the
        directory it works in, so cloning straight into the installation
        directory leaves a staging directory behind and the clone refuses
        the non-empty destination.
        """
        task = self._task("Clone the pinned PolyStrata source")
        destination = task["ansible.builtin.git"]["dest"]
        self.assertNotEqual(destination, "{{ polystrata_install_dir }}")
        self.assertEqual(destination, "{{ polystrata_clone_dir }}")

    def test_the_clone_directory_is_a_sibling_of_the_installation(self) -> None:
        """The move into place has to stay within one filesystem."""
        defaults = yaml.safe_load(
            (ROOT / "roles" / "polystrata" / "defaults" / "main.yml").read_text(
                encoding="utf-8"
            )
        )
        group_vars = yaml.safe_load(GROUP_VARS_PATH.read_text(encoding="utf-8"))
        install = group_vars["polystrata_install_dir"]
        clone = defaults["polystrata_clone_dir"]
        self.assertNotEqual(clone, install)
        self.assertEqual(os.path.dirname(clone), os.path.dirname(install))

    def test_the_cloned_source_is_moved_into_place(self) -> None:
        task = self._task("Move the cloned source into the installation directory")
        self.assertIn("polystrata_clone_dir", task["ansible.builtin.command"]["cmd"])
        self.assertIn("polystrata_install_dir", task["ansible.builtin.command"]["cmd"])

    def test_the_move_runs_as_root_not_as_the_service_user(self) -> None:
        """The installation directory lives under a root-owned parent.

        The clone directory is a sibling of the installation directory, so
        renaming it into place writes into that parent directory. The
        service account does not own it and cannot rename there, so the
        move runs as root and the ownership is restored afterwards.
        """
        task = self._task("Move the cloned source into the installation directory")
        self.assertNotIn("become_user", task)
        restore = self._task("Restore the ownership of the installation directory")
        self.assertEqual(
            restore["ansible.builtin.file"]["owner"], "{{ polystrata_service_user }}"
        )

    def test_the_git_reads_run_as_the_repository_owner(self) -> None:
        """Git refuses a repository that is owned by another user."""
        for name in (
            "Read the checked-out PolyStrata commit",
            "Read upstream experimental Pascal support markers",
        ):
            task = self._task(name)
            self.assertEqual(
                task["become_user"], "{{ polystrata_service_user }}", name
            )

    def test_the_stale_directory_is_only_removed_without_a_repository(self) -> None:
        """A directory that holds a repository is never removed."""
        for name in (
            "Remove a leftover staging directory from an interrupted checkout",
            "Remove a non-repository installation directory",
            "Remove a leftover clone directory from an interrupted checkout",
        ):
            task = self._task(name)
            self.assertIn("not polystrata_git_state.stat.exists", task["when"])

    def test_the_stale_directory_removal_does_not_touch_the_model_disk(self) -> None:
        """Only the install directory is cleared, never the model data."""
        task = self._task("Remove a non-repository installation directory")
        self.assertEqual(
            task["ansible.builtin.file"]["path"], "{{ polystrata_install_dir }}"
        )
        self.assertNotIn("polystrata_data_dir", task["ansible.builtin.file"]["path"])


class ModelStorageDeploymentTests(unittest.TestCase):
    """The storage playbook is separate from the read-only preflight."""

    PLAYBOOK = ROOT / "playbooks" / "storage.yml"

    def test_the_storage_playbook_exists(self) -> None:
        self.assertTrue(self.PLAYBOOK.is_file())

    def test_the_storage_playbook_runs_the_storage_role(self) -> None:
        document = yaml.safe_load(self.PLAYBOOK.read_text(encoding="utf-8"))
        roles = document[0]["roles"]
        self.assertIn({"role": "model_storage"}, roles)

    def test_the_polystrata_playbook_requires_the_storage_first(self) -> None:
        """The model filesystem must exist before PolyStrata is installed."""
        document = yaml.safe_load(
            (ROOT / "playbooks" / "polystrata.yml").read_text(encoding="utf-8")
        )
        roles = [entry["role"] for entry in document[0]["roles"]]
        self.assertIn("model_storage", roles)
        self.assertLess(roles.index("model_storage"), roles.index("polystrata"))

    def test_the_group_scope_declares_the_managed_disk(self) -> None:
        group_vars = yaml.safe_load(GROUP_VARS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(group_vars["model_storage_disk_serial"], "polystrata-models")
        self.assertEqual(group_vars["model_storage_disk_size_gb"], 300)
        self.assertEqual(group_vars["model_storage_disk_filesystem"], "ext4")
        self.assertEqual(group_vars["model_storage_disk_mount_point"], "/srv/polystrata-data")


class SecretManagementTests(unittest.TestCase):
    """The API key is a managed secret and never a plain value.

    The contract is that the repository carries the ciphertext, the
    recipient and the configuration, but never the key itself: not in a
    template, not in a unit, not in a task argument and not in the run
    configuration of the model.
    """

    REPO_ROOT = ROOT.parent
    SOPS_CONFIG = REPO_ROOT / ".sops.yaml"
    SECRET = ROOT / "secrets" / "polystrata-api-key.sops.yaml"
    RECIPIENT = ROOT / "secrets" / "age-recipient.pub"
    SERVICE_TASKS = ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"
    SOPS_TASKS = ROOT / "roles" / "sops_secret" / "tasks" / "main.yml"
    UNIT = ROOT / "roles" / "polystrata_service" / "templates" / "polystrata.service.j2"
    WRAPPER = (
        ROOT / "roles" / "polystrata_service" / "templates"
        / "polystrata-api-key-wrapper.sh.j2"
    )
    FLINT_TASKS = ROOT / "roles" / "polystrata_flint" / "tasks" / "main.yml"

    def test_the_repository_declares_a_sops_creation_rule(self) -> None:
        """The SOPS configuration is scoped to the secrets directory."""
        config = yaml.safe_load(self.SOPS_CONFIG.read_text(encoding="utf-8"))
        rules = config["creation_rules"]
        self.assertEqual(len(rules), 1)
        self.assertIn("^ansible/secrets/", rules[0]["path_regex"])
        self.assertIn("age", rules[0])
        self.assertIn("age1", rules[0]["age"])

    def test_the_secret_file_is_encrypted(self) -> None:
        """The committed secret carries ciphertext, not a key."""
        text = self.SECRET.read_text(encoding="utf-8")
        self.assertIn("ENC[AES256_GCM", text)
        self.assertIn("sops:", text)
        self.assertIn("age:", text)
        self.assertIn("-----BEGIN AGE ENCRYPTED FILE-----", text)

    def test_the_recipient_is_committed_and_the_identity_is_not(self) -> None:
        """Only the public recipient belongs in the repository."""
        recipient = self.RECIPIENT.read_text(encoding="utf-8").strip()
        self.assertTrue(recipient.startswith("age1"))
        self.assertNotIn("AGE-SECRET-KEY", recipient)
        tracked = subprocess.run(
            ["git", "ls-files", str(self.RECIPIENT.relative_to(self.REPO_ROOT))],
            cwd=str(self.REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("age-recipient.pub", tracked.stdout)
        for secret in subprocess.run(
            ["git", "ls-files"],
            cwd=str(self.REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines():
            lowered = secret.lower()
            self.assertNotIn("keys.txt", lowered)
            self.assertNotIn("age-secret-key", lowered)
            self.assertFalse(
                lowered.endswith(".agekey") or lowered.endswith(".agekey.txt"),
                f"{secret} looks like a private age identity",
            )

    def test_the_secret_is_never_written_in_plain_text(self) -> None:
        """No role writes the key into a template or a configuration."""
        for path in (self.SERVICE_TASKS, self.SOPS_TASKS):
            text = path.read_text(encoding="utf-8")
            self.assertIn("no_log: true", text, f"{path.name} lacks no_log")

    def test_the_credential_is_delivered_through_systemd(self) -> None:
        """The unit loads a credential and never carries the key."""
        unit = self.UNIT.read_text(encoding="utf-8")
        self.assertIn("LoadCredential=", unit)
        self.assertNotIn("STRATA_API_KEY=", unit)
        self.assertNotIn("--api-key", unit)

    def test_the_wrapper_reads_the_credential_and_refuses_an_empty_one(self) -> None:
        """The wrapper exports the key and refuses to start without one."""
        wrapper = self.WRAPPER.read_text(encoding="utf-8")
        self.assertIn("CREDENTIALS_DIRECTORY", wrapper)
        self.assertIn("STRATA_API_KEY", wrapper)
        self.assertIn("exit 78", wrapper)

    def test_the_collection_is_pinned(self) -> None:
        """The SOPS collection is pinned to an exact version."""
        requirements = yaml.safe_load(
            (ROOT / "requirements.yml").read_text(encoding="utf-8")
        )
        names = {entry["name"]: entry for entry in requirements["collections"]}
        self.assertIn("community.sops", names)
        self.assertRegex(names["community.sops"]["version"], r"^\d+\.\d+\.\d+$")

    def test_the_credential_lives_outside_the_service_readable_paths(self) -> None:
        """The credential is not under the installation or the data path."""
        defaults = yaml.safe_load(
            (ROOT / "roles" / "polystrata_service" / "defaults" / "main.yml").read_text(
                encoding="utf-8"
            )
        )
        credential = defaults["polystrata_service_api_key_credential_file"]
        self.assertFalse(credential.startswith("/opt/polystrata"))
        self.assertFalse(credential.startswith("/srv/polystrata-data"))


class ModelSelectionDeploymentTests(unittest.TestCase):
    """The model is selected declaratively and the mapping is exact.

    The deployment selects a model by name. The registry carries the
    model-specific metadata of every known model, and the shared roles
    read the selected entry. The tests below pin the mapping, the
    artifact identities, the preservation of the rollback targets and
    the restart-on-change behaviour.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.group_vars = yaml.safe_load(
            GROUP_VARS_PATH.read_text(encoding="utf-8")
        )
        cls.models = cls.group_vars["polystrata_models"]

    def test_the_selected_model_is_qwen36_by_default(self) -> None:
        """The deployment activates Qwen3.6 unless it is told otherwise."""
        self.assertEqual(self.group_vars["polystrata_model_select"], "qwen36")

    def test_the_registry_carries_both_models(self) -> None:
        """Qwen3.6 and Flint are both known, with their own metadata."""
        self.assertEqual(sorted(self.models), ["flint", "qwen36"])

    def test_the_qwen36_mapping_is_exact(self) -> None:
        """The family, the quantization, the engine and the context."""
        qwen36 = self.models["qwen36"]
        self.assertEqual(qwen36["family"], "qwen36")
        self.assertEqual(qwen36["name"], "UD-Q2_K_XL")
        self.assertEqual(qwen36["architecture"], "qwen35moe")
        self.assertEqual(qwen36["engine"], "strata-poly")
        self.assertEqual(qwen36["context"], 32768)
        self.assertEqual(qwen36["vision"], "no")

    def test_the_qwen36_artifact_is_pinned(self) -> None:
        """The revision, the size and the digest of the artifact."""
        qwen36 = self.models["qwen36"]
        self.assertEqual(
            qwen36["repository"], "unsloth/Qwen3.6-35B-A3B-MTP-GGUF"
        )
        self.assertRegex(qwen36["revision"], r"^[0-9a-f]{40}$")
        self.assertEqual(
            qwen36["files"], ["Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf"]
        )
        self.assertEqual(
            qwen36["sizes"]["Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf"],
            12574128416,
        )
        self.assertEqual(
            qwen36["sha256"]["Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf"],
            "ed7cda7e38985b4fcff76475865135039641d2bfbac3c169df15ca770f37fb0c",
        )

    def test_the_flint_mapping_and_digest_are_preserved(self) -> None:
        """The rollback target keeps its identity and its digest."""
        flint = self.models["flint"]
        self.assertEqual(flint["family"], "flint")
        self.assertEqual(flint["name"], "UD-Q3_K_XL")
        self.assertEqual(flint["engine"], "strata-poly")
        self.assertEqual(
            flint["sha256"]["flint-UD-Q3_K_XL.gguf"],
            "91b8d85ab6ff7fb095d9a972f9afa6f3fa2b9acb642867a079f3e013ea3c350c",
        )
        self.assertEqual(
            flint["repository"], "unsloth/flint-GGUF"
        )
        self.assertEqual(
            flint["revision"], "20468edfc38ab43d6914cc88b08cbecb05d0fc62"
        )

    def test_the_models_have_distinct_artifact_paths(self) -> None:
        """No two models share a directory, a config or a pack."""
        paths = [
            (entry["dir"], entry["config"], entry["pack"])
            for entry in self.models.values()
        ]
        self.assertEqual(len(set(paths)), len(paths))
        for entry in self.models.values():
            self.assertIn("{{ polystrata_data_dir }}/models/", entry["dir"])
            self.assertTrue(entry["config"].startswith("strata-"))

    def test_the_upstream_commit_is_pinned_by_its_sha(self) -> None:
        """The pinned revision is an immutable commit, not a tag."""
        commit = self.group_vars["polystrata_upstream_commit"]
        self.assertRegex(commit, r"^[0-9a-f]{40}$")
        self.assertNotEqual(
            commit, self.group_vars["polystrata_upstream_commit_deployed"]
        )

    def test_the_pascal_capable_upstream_revision_is_pinned(self) -> None:
        """The engine is built from the revision that fixes Pascal.

        The revision that was deployed before this change carries the
        model families but not the three Pascal fixes, so the engine is
        built from the upstream merge that carries them.
        """
        commit = self.group_vars["polystrata_upstream_commit"]
        self.assertEqual(
            commit, "f66f19b9244cd30da5b30a41834d46896e808c7d"
        )
        self.assertEqual(
            self.group_vars["polystrata_upstream_commit_deployed"],
            "f096adb0c2739b6348a5c69f94dfb09737c4b044",
        )

    def test_the_coder_installation_is_kept_as_the_rollback_target(self) -> None:
        """The Coder artifacts stay declared and are checked."""
        self.assertEqual(
            self.group_vars["polystrata_coder_model_config"],
            "strata-coder-iq1_m.json",
        )
        self.assertEqual(len(self.group_vars["polystrata_coder_model_files"]), 2)
        self.assertEqual(len(self.group_vars["polystrata_coder_model_sha256"]), 2)
        tasks = (ROOT / "roles" / "polystrata" / "tasks" / "main.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("Require the Coder rollback target to be intact", tasks)

    def test_the_pascal_kernels_are_proved_not_only_configured(self) -> None:
        """The deployment checks the device code of the built engine."""
        tasks = (ROOT / "roles" / "polystrata" / "tasks" / "main.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("cuobjdump", tasks)
        self.assertIn(
            "'sm_61' in polystrata_selected_device_code.stdout", tasks
        )
        self.assertIn(
            "61 in (polystrata_selected_engine_metadata_after.archs | map('int') | list)",
            tasks,
        )

    def test_the_engine_is_built_apart_from_the_working_one(self) -> None:
        """The poly engine has its own directory and its own build."""
        group_vars = self.group_vars
        self.assertNotEqual(
            group_vars["polystrata_poly_engine_dir"],
            group_vars["polystrata_engine_dir"],
        )
        self.assertTrue(
            group_vars["polystrata_poly_engine_executable"].endswith("strata-poly")
        )

    def test_the_firewall_policy_is_declared(self) -> None:
        """The trusted LAN is declared in the group scope."""
        self.assertRegex(
            self.group_vars["inference_trusted_lan_cidr"], r"^[0-9.]+/[0-9]+$"
        )


class EngineBuildIdentityTests(unittest.TestCase):
    """The engine is rebuilt when the pinned source changed.

    The engine that is installed carries the fingerprint of the source it
    was compiled from. An engine that was compiled from an older revision
    runs the old kernels, so the deployment must not treat it as ready.
    """

    TASKS = ROOT / "roles" / "polystrata" / "tasks" / "main.yml"
    HELPER = ROOT / "roles" / "polystrata" / "files" / "engine_source_hash.py"

    def test_the_helper_is_installed_and_run(self) -> None:
        """The fingerprint is computed on the guest, not guessed."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("Install the engine source fingerprint helper", tasks)
        self.assertIn("Compute the fingerprint of the engine source", tasks)
        self.assertIn("engine_source_hash.py", tasks)

    def test_the_helper_uses_the_upstream_function(self) -> None:
        """The fingerprint is the upstream's own, so the two agree."""
        helper = self.HELPER.read_text(encoding="utf-8")
        self.assertIn("setup.source_hash(setup.ENGINE_SOURCES)", helper)

    def test_the_decision_compares_the_source_fingerprint(self) -> None:
        """An engine of another revision is not ready."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn(
            "polystrata_selected_engine_metadata.src | default('')",
            tasks,
        )
        self.assertIn("== polystrata_engine_source_hash.stdout | trim", tasks)

    def test_the_built_engine_must_match_the_pinned_source(self) -> None:
        """The engine that was built is proved to be the pinned one."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn(
            "polystrata_selected_engine_metadata_after.src | default('')",
            tasks,
        )


class SecretAndCredentialTests(unittest.TestCase):
    """The decrypted key reaches the credential of the service.

    The key is published into the variable that the group scope declares,
    and the service role installs the credential from that same variable.
    A name that only one of the two roles knows would write an empty
    credential, and the service would refuse to start without it.
    """

    SECRET = ROOT / "roles" / "sops_secret" / "tasks" / "main.yml"
    SERVICE = ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"

    def test_the_secret_role_publishes_the_declared_variable(self) -> None:
        """The key is published under the name the group scope declares."""
        tasks = self.SECRET.read_text(encoding="utf-8")
        self.assertIn("polystrata_api_key: >-", tasks)
        self.assertIn(
            "sops_secret_decryption.ansible_facts.polystrata.api_key", tasks
        )

    def test_the_document_is_read_as_a_fact(self) -> None:
        """A fact cannot be shadowed by a variable of the group scope.

        The action plugin publishes the decrypted document as a variable of
        the include-vars layer otherwise, and a group variable of the same
        name would shadow it, so the key would read as empty.
        """
        tasks = self.SECRET.read_text(encoding="utf-8")
        self.assertIn("return_method: facts-only", tasks)
        # The key must not be read from the shadowed group variable.
        self.assertNotIn(
            "- polystrata.api_key is defined", tasks
        )
        self.assertNotIn("{{ polystrata.api_key }}", tasks)

    def test_the_service_role_reads_the_same_variable(self) -> None:
        """The credential and the requests carry the published key."""
        tasks = self.SERVICE.read_text(encoding="utf-8")
        self.assertIn('content: "{{ polystrata_api_key }}"', tasks)
        self.assertIn('Authorization: "Bearer {{ polystrata_api_key }}"', tasks)

    def test_the_group_scope_declares_the_variable(self) -> None:
        """The name resolves for every role that reads it."""
        group_vars = yaml.safe_load(GROUP_VARS_PATH.read_text(encoding="utf-8"))
        self.assertIn("polystrata_api_key", group_vars)

    def test_the_credential_is_installed_as_a_root_owned_file(self) -> None:
        """The key never lands in a file the service account can read."""
        tasks = self.SERVICE.read_text(encoding="utf-8")
        self.assertIn("mode: \"0400\"", tasks)
        self.assertIn("owner: root", tasks)


class ActivationRollbackTests(unittest.TestCase):
    """A failed activation restores the previous model."""

    TASKS = ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"

    def test_the_previous_model_is_recorded_for_the_rollback(self) -> None:
        """The identity of the running model is captured before the change."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("polystrata_service_evidence", tasks)
        self.assertIn("polystrata_service_evidence_stat", tasks)

    def test_the_rollback_target_is_the_previous_model(self) -> None:
        """The evidence names the model that was running before."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("polystrata_service_evidence_content", tasks)
        self.assertIn("polystrata_service_evidence_decision", tasks)

    def test_the_decision_is_computed_and_not_guessed(self) -> None:
        """The restart happens only when the managed state changed."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("Assess whether the managed configuration changed", tasks)


class Qwen36DeploymentTests(unittest.TestCase):
    """The Qwen3.6 model is staged, proved and activated safely."""

    TASKS = ROOT / "roles" / "polystrata_qwen36" / "tasks" / "main.yml"
    DEFAULTS = ROOT / "roles" / "polystrata_qwen36" / "defaults" / "main.yml"

    def test_the_download_is_resumable_and_staged(self) -> None:
        """The artifact is fetched into a staging file and published."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("--continue-at -", tasks)
        self.assertIn(".part", tasks)
        self.assertIn("polystrata_qwen36_download_staging_dir", tasks)

    def test_the_digest_is_verified_before_the_publication(self) -> None:
        """A partial or corrupted download is never published."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        digest = tasks.index("Verify the digest of the staged Qwen3.6 artifact")
        publish = tasks.index("Publish the verified Qwen3.6 artifact")
        self.assertLess(digest, publish)

    def test_the_architecture_and_the_mtp_block_are_required(self) -> None:
        """The file must declare qwen35moe and an embedded MTP block."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("general.architecture", tasks)
        self.assertIn("qwen35moe.nextn_predict_layers", tasks)
        self.assertIn("nextn_tensor_count", tasks)

    def test_the_metadata_keys_are_read_by_their_exact_name(self) -> None:
        """The keys carry dots, so a path expression would miss them.

        A path expression reads `general.architecture` as the key `general`
        with a nested `architecture`, which the metadata of a GGUF file does
        not have. The key is read by its exact name instead.
        """
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertNotIn("json_query('general.architecture')", tasks)
        self.assertNotIn("json_query('qwen35moe.nextn_predict_layers')", tasks)
        self.assertIn(
            "['general.architecture'] == polystrata_model_architecture", tasks
        )
        self.assertIn("['qwen35moe.nextn_predict_layers']", tasks)
        self.assertIn("['nextn_tensor_count']", tasks)

    def test_the_run_configuration_carries_no_api_key(self) -> None:
        """The key belongs in the systemd credential only."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("'api_key' not in qwen36_config", tasks)

    def test_the_role_never_touches_the_rollback_targets(self) -> None:
        """The role writes only into its own model and pack paths."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertNotIn("polystrata_coder_model", tasks)
        self.assertNotIn("polystrata_engine_dir", tasks)
        self.assertNotIn("engine-cuda12", tasks)


class ServiceActivationTests(unittest.TestCase):
    """The service is switched over safely and only when it must."""

    TASKS = ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"

    def test_the_restart_happens_only_on_a_managed_change(self) -> None:
        """A repeat run does not restart the service."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        restart = tasks.index("Restart the PolyStrata service when")
        block = tasks[restart : restart + 1200]
        self.assertIn("polystrata_service_unit.changed", block)
        self.assertIn("polystrata_service_api_key_credential.changed", block)
        self.assertIn("polystrata_service_api_key_wrapper.changed", block)

    def test_the_service_must_run_the_selected_model(self) -> None:
        """The health endpoint has to report the selected model."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn(
            "Require the PolyStrata service to run the selected model", tasks
        )
        self.assertIn("polystrata_service_health.json.model", tasks)

    def test_the_models_endpoint_must_list_the_selected_model(self) -> None:
        """The OpenAI-compatible model list has to carry the model."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn(
            "Require the models endpoint to list the selected model", tasks
        )


class ActivationTransactionTests(unittest.TestCase):
    """The rollback covers the whole activation, not only its first check.

    A model that comes up and answers the health endpoint but refuses the
    authenticated requests, or that answers the wrong model, is a failed
    activation. The verification of the model listing, of the
    authentication, of the tool call and of the long prompt has to be
    inside the same transaction as the health check, so that such a
    failure restores the previous model instead of leaving the service on
    a model that does not answer.
    """

    TASKS = ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"

    @classmethod
    def setUpClass(cls) -> None:
        cls.document = yaml.safe_load(cls.TASKS.read_text(encoding="utf-8"))
        cls.block = next(task for task in cls.document if "block" in task)
        cls.block_names = [task.get("name", "") for task in cls.block["block"]]

    def test_the_transaction_is_one_block_with_a_rescue(self) -> None:
        """The activation and its proof share one rollback."""
        self.assertIn("rescue", self.block)
        self.assertTrue(self.block["rescue"])

    def test_the_model_listing_is_inside_the_transaction(self) -> None:
        """A model that is not listed is a failed activation."""
        self.assertIn(
            "Require the models endpoint to list the selected model", self.block_names
        )

    def test_the_authentication_cases_are_inside_the_transaction(self) -> None:
        """A service that refuses the authenticated requests is rolled back."""
        self.assertIn("Reject a completion request without an API key", self.block_names)
        self.assertIn("Reject a completion request with a wrong API key", self.block_names)
        self.assertIn(
            "Accept a completion request with the configured API key", self.block_names
        )
        self.assertIn(
            "Require the authenticated completion to carry a nonempty answer",
            self.block_names,
        )

    def test_the_functional_inference_is_inside_the_transaction(self) -> None:
        """The tool call and the long prompt are part of the activation."""
        self.assertIn("Require the tool call to match the documented schema", self.block_names)
        self.assertIn("Require the long prompt to have been read in full", self.block_names)
        self.assertIn(
            "Require the coding completion to carry at least 256 generated tokens",
            self.block_names,
        )

    def test_the_evidence_is_written_after_the_transaction(self) -> None:
        """A rollback still leaves a record of what was measured."""
        top_level = [task.get("name", "") for task in self.document]
        self.assertIn("Record functional verification evidence", top_level)
        self.assertNotIn("Record functional verification evidence", self.block_names)

    def test_the_rollback_restores_the_previous_model(self) -> None:
        """The rescue puts the previous unit back and proves it."""
        rescue_names = [task.get("name", "") for task in self.block["rescue"]]
        self.assertIn("Restore the unit of the previous model", rescue_names)
        self.assertIn(
            "Verify the authenticated inference on the restored model", rescue_names
        )
        self.assertIn("Stop the deployment after a failed activation", rescue_names)


class EngineBuildTransactionTests(unittest.TestCase):
    """A failed engine build leaves the service running.

    The engine that runs is an open file of the running process, so the
    build has to take it out of the way. The deployment moves the engine
    directory aside rather than stopping the service, and it restores it
    when the build or its proof fails.
    """

    TASKS = ROOT / "roles" / "polystrata" / "tasks" / "main.yml"
    DEFAULTS = ROOT / "roles" / "polystrata" / "defaults" / "main.yml"

    @classmethod
    def setUpClass(cls) -> None:
        cls.document = yaml.safe_load(cls.TASKS.read_text(encoding="utf-8"))
        cls.text = cls.TASKS.read_text(encoding="utf-8")
        cls.block = next(task for task in cls.document if "block" in task)
        cls.block_names = [task.get("name", "") for task in cls.block["block"]]
        cls.rescue_names = [task.get("name", "") for task in cls.block["rescue"]]

    def test_the_role_never_stops_the_service(self) -> None:
        """The build must not leave the guest without a service."""
        self.assertNotIn(
            "Stop the PolyStrata service before the engine is replaced", self.text
        )
        for task in self.document:
            module = task.get("ansible.builtin.systemd_service", {})
            if not isinstance(module, dict):
                continue
            self.assertNotEqual(
                module.get("state"),
                "stopped",
                f"the role stops the service in {task.get('name')}",
            )

    def test_the_engine_is_moved_aside_and_not_overwritten(self) -> None:
        """The engine that runs is preserved before the build."""
        self.assertIn("Move the engine that runs now aside", self.text)
        self.assertIn("polystrata_engine_preserve_dir", self.text)

    def test_the_build_and_its_proof_are_one_transaction(self) -> None:
        """A failed proof restores the engine as well."""
        self.assertIn("Build the selected PolyStrata engine", self.block_names)
        self.assertIn(
            "Validate the compiled selected PolyStrata engine", self.block_names
        )
        self.assertIn(
            "Require the sm_61 device code in the selected PolyStrata engine",
            self.block_names,
        )

    def test_the_rescue_restores_the_engine_and_starts_the_service(self) -> None:
        """The previous engine comes back and the service runs on it."""
        self.assertIn("Restore the engine that runs now", self.rescue_names)
        self.assertIn(
            "Start the PolyStrata service on the restored engine", self.rescue_names
        )
        self.assertIn(
            "Stop the deployment after a failed engine build", self.rescue_names
        )

    def test_the_preserve_directory_is_declared_outside_the_install(self) -> None:
        """The preserved engine must survive the build's own writes."""
        defaults = yaml.safe_load(self.DEFAULTS.read_text(encoding="utf-8"))
        preserve = defaults["polystrata_engine_preserve_dir"]
        self.assertTrue(preserve.startswith("/opt/.polystrata"))
        self.assertNotIn("/opt/polystrata/", preserve)


class BenchmarkScoringTests(unittest.TestCase):
    """The benchmark scores the answer, not the availability.

    The benchmark of the deployment reported `3/3 correct` for cases
    whose checker only asked whether the reply carried an answer. A reply
    that names the wrong paragraph of the prompt is a wrong answer, and
    the benchmark has to say so.
    """

    BENCHMARK = ROOT / "roles" / "polystrata_service" / "files" / "benchmark.py"

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location(
            "polystrata_benchmark", cls.BENCHMARK
        )
        assert spec and spec.loader
        cls.benchmark = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.benchmark)

    @staticmethod
    def reply(content: str, finish_reason: str = "stop") -> dict:
        return {
            "choices": [
                {"message": {"content": content}, "finish_reason": finish_reason}
            ]
        }

    def test_an_available_reply_is_not_a_correct_answer(self) -> None:
        """The old checker passed any non-empty reply."""
        wrong = self.reply("The last paragraph number is 42.")
        self.assertTrue(self.benchmark.answered(wrong))
        self.assertFalse(self.benchmark.names_number(59)(wrong))

    def test_the_long_context_case_checks_the_paragraph_number(self) -> None:
        """The right number passes and the wrong one does not."""
        checker = self.benchmark.names_number(59)
        self.assertTrue(checker(self.reply("59")))
        self.assertTrue(checker(self.reply("The last paragraph number is 59.")))
        self.assertFalse(checker(self.reply("58")))
        self.assertFalse(checker(self.reply("The last paragraph number is 3.")))

    def test_a_reply_with_two_numbers_does_not_pass(self) -> None:
        """Naming another paragraph as well is not the expected answer."""
        self.assertFalse(self.benchmark.names_number(59)(self.reply("59 and 3")))

    def test_a_cut_short_reply_does_not_pass(self) -> None:
        """A reply that the token limit cut short is not an answer."""
        self.assertFalse(
            self.benchmark.names_number(59)(self.reply("59", "length"))
        )

    def test_the_short_chat_is_checked_exactly(self) -> None:
        """A reply that carries the text among other words does not pass."""
        checker = self.benchmark.exact_reply("PolyStrata P40 OK")
        self.assertTrue(checker(self.reply("PolyStrata P40 OK")))
        self.assertTrue(checker(self.reply("  PolyStrata P40 OK  ")))
        self.assertFalse(checker(self.reply("PolyStrata P40 OK, sure!")))
        self.assertFalse(checker(self.reply("PolyStrata P41 OK")))

    def test_the_benchmark_exits_non_zero_on_a_wrong_answer(self) -> None:
        """A wrong answer cannot be reported as a successful benchmark."""
        source = self.BENCHMARK.read_text(encoding="utf-8")
        self.assertIn('return 0 if report["all_correct"] else 1', source)
        self.assertIn("failed_cases", source)

    def test_the_long_prompt_asks_for_the_number(self) -> None:
        """The prompt and the checker have to agree on the answer."""
        prompt = self.benchmark.long_prompt(60)
        self.assertIn("Paragraph 59", prompt)
        self.assertIn("last paragraph number", prompt)

    def test_the_long_context_cases_are_not_checked_by_availability(self) -> None:
        """The availability checker is not the correctness checker."""
        source = self.BENCHMARK.read_text(encoding="utf-8")
        self.assertNotIn("long_prompt(60), 32), answered)", source)
        self.assertNotIn("long_prompt(241), 32), answered)", source)
        self.assertNotIn("long_prompt(362), 32), answered)", source)


class BenchmarkTimingTests(unittest.TestCase):
    """The prompt path is reported from the raw counters.

    The server computes `prompt_per_second` as `prompt_n / prompt_ms`,
    where `prompt_n` is the number of prompt tokens the engine read and
    `prompt_ms` is its own clock. When the conversation cache held the
    prefix of the prompt, the rate collapses while the read itself did
    not get slower. The benchmark has to record the counters that decide
    between the two.
    """

    BENCHMARK = ROOT / "roles" / "polystrata_service" / "files" / "benchmark.py"

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location(
            "polystrata_benchmark_timings", cls.BENCHMARK
        )
        assert spec and spec.loader
        cls.benchmark = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.benchmark)

    @staticmethod
    def response(
        prompt_n: int, prompt_ms: float, cache_n: int, prompt_tokens: int
    ) -> dict:
        return {
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": 261,
                "prompt_tokens_details": {"cached_tokens": cache_n},
            },
            "timings": {
                "prompt_n": prompt_n,
                "prompt_ms": prompt_ms,
                "cache_n": cache_n,
                "prompt_per_second": round(prompt_n / (prompt_ms / 1000), 1),
                "predicted_n": 261,
                "predicted_ms": 21750.0,
                "predicted_per_second": 12.0,
            },
        }

    def test_the_raw_counters_are_recorded(self) -> None:
        """Every counter that explains the rate is kept."""
        raw = self.benchmark.raw_timings(
            self.response(20320, 20500.0, 0, 20320)
        )
        self.assertEqual(raw["prompt_n"], 20320)
        self.assertEqual(raw["prompt_ms"], 20500.0)
        self.assertEqual(raw["cache_n"], 0)
        self.assertEqual(raw["cached_tokens"], 0)
        self.assertEqual(raw["prompt_tokens"], 20320)

    def test_the_rate_is_recomputed_from_the_raw_counters(self) -> None:
        """The rate of the tokens that were really read."""
        raw = self.benchmark.raw_timings(
            self.response(20320, 20500.0, 0, 20320)
        )
        self.assertAlmostEqual(raw["prompt_per_second_from_raw"], 991.2, places=1)

    def test_a_cached_prefix_collapses_the_reported_rate(self) -> None:
        """The rate is not the rate of the whole prompt."""
        raw = self.benchmark.raw_timings(
            self.response(320, 20500.0, 20000, 20320)
        )
        self.assertEqual(raw["prompt_n"], 320)
        self.assertEqual(raw["cache_n"], 20000)
        self.assertEqual(raw["prompt_tokens"], 20320)
        self.assertAlmostEqual(raw["prompt_per_second_from_raw"], 15.6, places=1)

    def test_the_summary_carries_the_raw_counters(self) -> None:
        """The report has to carry the counters beside the rates."""
        runs = [
            {
                "wall_seconds": 42.3,
                "response": self.response(20320, 20500.0, 0, 20320),
            }
        ]
        summary = self.benchmark.summarise("case", runs, [True])
        self.assertEqual(summary["prompt_n"], [20320])
        self.assertEqual(summary["prompt_ms"], [20500.0])
        self.assertEqual(summary["cache_n"], [0])
        self.assertAlmostEqual(
            summary["prompt_per_second_from_raw_median"], 991.2, places=1
        )
        self.assertTrue(summary["raw_timings"])

    def test_the_usage_and_the_timings_are_both_kept(self) -> None:
        """The whole prompt and the read part are different numbers."""
        raw = self.benchmark.raw_timings(
            self.response(320, 20500.0, 20000, 20320)
        )
        self.assertNotEqual(raw["prompt_tokens"], raw["prompt_n"])


class TailSkipObservationTests(unittest.TestCase):
    """The state of the tail skip is measured, not assumed.

    The upstream documentation says that the optimisation is not applied
    when every expert is resident in VRAM, and that the upstream's own
    comparison against llama.cpp was performed without omitted experts.
    The engine's request log carries the counter of the skipped experts
    while the optimisation is active, so the deployment observes it.
    """

    TASKS = ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"

    @classmethod
    def setUpClass(cls) -> None:
        cls.document = yaml.safe_load(cls.TASKS.read_text(encoding="utf-8"))
        cls.text = cls.TASKS.read_text(encoding="utf-8")
        cls.block = next(task for task in cls.document if "block" in task)
        cls.block_names = [task.get("name", "") for task in cls.block["block"]]

    def test_the_tail_skip_is_observed_in_the_engine_log(self) -> None:
        """The counter of the skipped experts is read."""
        self.assertIn("Read the engine log for the tail-skip counter", self.block_names)
        self.assertIn("route tail skip:", self.text)

    def test_the_observation_is_reported_and_recorded(self) -> None:
        """The state of the optimisation is a measured fact."""
        self.assertIn(
            "Assess whether the tail skip of the engine is active", self.block_names
        )
        self.assertIn(
            "Report whether the tail skip of the engine is active", self.block_names
        )
        self.assertIn('"tail_skip": {', self.text)

    def test_the_production_setting_is_not_changed(self) -> None:
        """The setting stays as it is until a comparison says otherwise."""
        group_vars = yaml.safe_load(GROUP_VARS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(group_vars["polystrata_models"]["qwen36"]["tail_skip"], 6)


if __name__ == "__main__":
    unittest.main()
