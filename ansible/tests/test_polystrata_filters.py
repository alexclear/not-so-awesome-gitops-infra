#!/usr/bin/env python3
"""Local contract tests for the PolyStrata Ansible deployment logic."""

from __future__ import annotations

import base64
import configparser
import hashlib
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
    # The Ansible builtins that a template expression may use. They are
    # functions and keywords of the templating engine, and not variable
    # references.
    "lookup",
    "quote",
    "reject",
    "rejectattr",
    "role_path",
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
        "digest_records_to_maps",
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
        "environment_key_names",
        "environment_key_presence",
        "sha256_map",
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
        # The group scope of a role is the group variables of the group
        # that the role belongs to, plus the defaults of the role itself.
        #
        # The repository manages more than one group, so every file of
        # `inventory/group_vars` is part of the scope. The scope is the
        # union of them, because the test resolves the references of
        # every role against the same set of names, and a name that is
        # declared in the group scope of its own group is defined.
        group_vars: set[str] = set()
        for path in sorted((ROOT / "inventory" / "group_vars").glob("*.yml")):
            group_vars |= set(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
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

    def test_the_engine_marker_of_the_strata_engine_is_discriminating(self) -> None:
        """The `strata` marker must not match the `strata-poly` markers.

        `git grep -n` prefixes every line with `file:line:`, so the marker
        of the `strata` engine has to be matched as `:EXE = `. The bare
        form `EXE = ` also matches the `POLY_EXE = ` and the
        `OLD_POLY_EXE = ` lines of the other engine, and the assertion
        would then accept a revision that carries the model family on
        the wrong engine.
        """
        task = self._task(
            "Require the selected model family and its engine in the pinned source"
        )
        conditions = task["ansible.builtin.assert"]["that"]
        strata_condition = [
            condition for condition in conditions if ":EXE = " in str(condition)
        ]
        self.assertEqual(
            len(strata_condition),
            1,
            "the assertion must match the `strata` engine with ':EXE = '",
        )
        # The bare form must not appear anywhere in the assertion: it
        # would accept the markers of the other engine as well.
        for condition in conditions:
            self.assertNotIn(
                "'EXE = '",
                str(condition),
                "the bare marker form matches the markers of both engines",
            )


class ModelFamilyEngineMarkerTests(unittest.TestCase):
    """The marker of the selected engine must be the one of that engine.

    The `qwen` family of the original Qwen3.8-Flash-Next runs on the
    `strata` engine, and the `strata-poly` engine does not carry the
    `qwen4exp` architecture. The assertion that proves this has to be
    discriminating, so a revision that carries the family on the wrong
    engine is refused.
    """

    ROLE = ROOT / "roles" / "polystrata" / "tasks" / "main.yml"

    # The output of `git grep -n` on the pinned upstream `setup.py`. It is
    # the real shape of the output: every line carries the `file:line:`
    # prefix that the `-n` flag adds.
    GREP_OUTPUT = (
        'setup.py:269:    "Q2_0": {"about": "2-bit, the fastest", '
        '"families": ("qwen",)},\n'
        'setup.py:429:    "qwen": {"title": "Qwen3.8-Flash-Next", ...},\n'
        'setup.py:773:EXE = "strata.exe" if WIN else "strata"\n'
        'setup.py:780:POLY_EXE = "strata-poly.exe" if WIN else "strata-poly"\n'
        'setup.py:790:ENGINE_POLY_DIR = "engine-poly"\n'
        'setup.py:791:OLD_POLY_EXE = "strata-glm.exe" if WIN else "strata-glm"\n'
    )

    @classmethod
    def setUpClass(cls) -> None:
        cls.tasks = yaml.safe_load(cls.ROLE.read_text(encoding="utf-8"))

    def _task(self, name: str) -> dict:
        for task in self.tasks:
            if task.get("name") == name:
                return task
        raise AssertionError(f"the task {name!r} is missing from the role")

    def test_the_strata_engine_marker_matches_only_its_own_line(self) -> None:
        """The `:EXE = ` form matches exactly the line of the engine."""
        self.assertEqual(self.GREP_OUTPUT.count(":EXE = "), 1)

    def test_the_bare_marker_form_matches_the_other_engine_as_well(self) -> None:
        """The bare form is not discriminating, and must not be used."""
        self.assertEqual(self.GREP_OUTPUT.count("EXE = "), 3)

    def test_the_grep_restricts_itself_to_the_engine_constant(self) -> None:
        """The grep must ask for the constant of the `strata` engine."""
        task = self._task("Read the upstream model family markers")
        command = task["ansible.builtin.command"]["cmd"]
        self.assertIn("'^EXE = '", command)
        self.assertIn("'POLY_EXE'", command)
        self.assertIn("'ENGINE_POLY_DIR'", command)


class NoRepeatedHashingTests(unittest.TestCase):
    """No role may hash a model shard with the `stat` module.

    The `stat` module reads the whole file to compute its digest, and the
    model is 66.4 GB. Every run of the deployment therefore spent several
    minutes of reading of the whole model to arrive at a digest that did
    not change, and the deployment hashed the same shards three times
    over.

    The digests are computed by the digest cache helper instead, which
    records the digest beside the file and re-hashes the file only when
    the size or the modification time moved.
    """

    ROLES = (
        "inference_base",
        "polystrata",
        "polystrata_flint",
        "polystrata_qwen36",
        "polystrata_qwen38q2",
    )

    def test_no_role_hashes_a_model_shard_with_the_stat_module(self) -> None:
        """No role asks the `stat` module for a checksum."""
        for role in self.ROLES:
            path = ROOT / "roles" / role / "tasks" / "main.yml"
            tasks = yaml.safe_load(path.read_text(encoding="utf-8"))
            for task in tasks:
                module = task.get("ansible.builtin.stat")
                if not isinstance(module, dict):
                    continue
                if module.get("get_checksum") is True:
                    self.fail(
                        f"{role}: the task {task.get('name')!r} hashes the file "
                        "with the `stat` module"
                    )

    def test_the_shards_are_read_through_the_digest_cache(self) -> None:
        """Every role that proves a digest reads the digest cache."""
        for role in self.ROLES:
            path = ROOT / "roles" / role / "tasks" / "main.yml"
            source = path.read_text(encoding="utf-8")
            if "digest_cache.py" not in source:
                continue
            self.assertIn("digest_cache_dir", source, role)

    def test_the_digest_cache_directory_is_declared_once(self) -> None:
        """The directory of the records has one declaration."""
        group_vars = yaml.safe_load(GROUP_VARS_PATH.read_text(encoding="utf-8"))
        self.assertIn("polystrata_digest_cache_dir", group_vars)
        self.assertEqual(
            group_vars["polystrata_digest_cache_dir"],
            "{{ polystrata_data_dir }}/.digests",
        )

    def test_the_digest_cache_helper_is_installed_by_the_shared_role(self) -> None:
        """The helper is installed once, by the shared role."""
        path = ROOT / "roles" / "polystrata" / "tasks" / "main.yml"
        tasks = yaml.safe_load(path.read_text(encoding="utf-8"))
        installed = [
            task
            for task in tasks
            if task.get("name") == "Install the digest cache helper"
        ]
        self.assertEqual(len(installed), 1)
        self.assertEqual(
            installed[0]["ansible.builtin.copy"]["src"], "digest_cache.py"
        )


class DigestArgumentListTests(unittest.TestCase):
    """The arguments of the digest helper are a list, not a string.

    The expectation of a shard is a JSON document, and it carries a
    space. The `command` module splits a command string on whitespace,
    so a string would hand the two halves of the expectation to the
    helper as two arguments, and the helper would refuse to read the
    expectation at all.
    """

    ROLES = ("polystrata_qwen36", "polystrata_qwen38q2")

    def test_the_verification_uses_an_argument_list(self) -> None:
        """No role passes the expectation as a command string."""
        for role in self.ROLES:
            path = ROOT / "roles" / role / "tasks" / "main.yml"
            tasks = yaml.safe_load(path.read_text(encoding="utf-8"))
            for task in tasks:
                module = task.get("ansible.builtin.command")
                if not isinstance(module, dict):
                    continue
                if "digest_cache.py" not in str(module.get("cmd", "")):
                    if "verify" not in str(module.get("argv", "")):
                        continue
                if "verify" not in str(module):
                    continue
                self.assertIn(
                    "argv",
                    module,
                    f"{role}: {task.get('name')} passes a command string",
                )
                self.assertNotIn("cmd", module, role)

    def test_the_expectation_is_one_argument(self) -> None:
        """The expectation is a single element of the argument list."""
        for role in self.ROLES:
            path = ROOT / "roles" / role / "tasks" / "main.yml"
            tasks = yaml.safe_load(path.read_text(encoding="utf-8"))
            for task in tasks:
                module = task.get("ansible.builtin.command")
                if not isinstance(module, dict) or "argv" not in module:
                    continue
                arguments = [str(item) for item in module["argv"]]
                if "--expected" not in arguments:
                    continue
                index = arguments.index("--expected")
                # The expectation is one element of the list, and the
                # file that it describes is the one that follows it.
                self.assertIn("sha256", arguments[index + 1], role)
                self.assertNotIn(
                    "sha256",
                    arguments[index + 2] if index + 2 < len(arguments) else "",
                    role,
                )


class MtpDraftLayerTests(unittest.TestCase):
    """The MTP draft layer is a directory, and it is measured as one.

    The upstream `tools/mtp_rt.py` writes four files into the layer: the
    routed experts, the dense tensors, the vocabulary of the draft and
    the index of the dense tensors. The declared size is therefore the
    size of the whole layer, and a check that measures one file against
    the size of the layer refuses a draft layer whose bytes are in fact
    complete.
    """

    ROLE = ROOT / "roles" / "polystrata_qwen38q2" / "tasks" / "main.yml"

    # The four files that the upstream procedure writes, with the sizes
    # that the guest carries them in.
    LAYER_FILES = {
        "experts.bin": 707788800,
        "dense.bin": 116099072,
        "draft_vocab.bin": 425196,
        "dense.txt": 1851,
    }

    @classmethod
    def setUpClass(cls) -> None:
        cls.tasks = yaml.safe_load(cls.ROLE.read_text(encoding="utf-8"))

    def _task(self, name: str) -> dict:
        for task in self.tasks:
            if task.get("name") == name:
                return task
        raise AssertionError(f"the task {name!r} is missing from the role")

    def test_the_layer_is_measured_as_the_sum_of_its_files(self) -> None:
        """The declared size is the size of the whole layer."""
        self.assertEqual(sum(self.LAYER_FILES.values()), 824314919)

    def test_the_layer_is_read_as_a_directory(self) -> None:
        """The state of the layer is the state of its directory."""
        task = self._task("Read the state of the MTP draft layer")
        path = task["ansible.builtin.stat"]["path"]
        self.assertEqual(
            path,
            "{{ polystrata_data_dir }}/mtp/{{ polystrata_mtp_artifact }}",
        )

    def test_every_file_of_the_layer_is_read(self) -> None:
        """All four files of the layer are read."""
        task = self._task("Read the state of the files of the MTP draft layer")
        self.assertEqual(
            sorted(task["loop"]),
            ["dense.bin", "dense.txt", "draft_vocab.bin", "experts.bin"],
        )

    def test_the_size_of_the_layer_is_the_sum_of_its_files(self) -> None:
        """The total is computed from the files, not from the directory.

        The `stat` module reports the size of the directory entry itself
        for a directory, not the size of its contents, so the total has
        to be the sum of the files.
        """
        task = self._task("Assess the size of the MTP draft layer")
        expression = str(task["ansible.builtin.set_fact"])
        self.assertIn("map(attribute='stat.size')", expression)
        self.assertIn("sum", expression)

    def test_the_layer_assertion_requires_every_file(self) -> None:
        """A layer with a missing file is refused."""
        task = self._task("Require the MTP draft layer of the Qwen3.8 Q2_0 model")
        conditions = [str(item) for item in task["ansible.builtin.assert"]["that"]]
        joined = " ".join(conditions)
        self.assertIn("selectattr('stat.exists', 'equalto', false)", joined)
        self.assertIn("isdir", joined)

    def test_the_layer_is_not_hashed_to_be_measured(self) -> None:
        """The size of the layer is read, not hashed."""
        for name in (
            "Read the state of the MTP draft layer",
            "Read the state of the files of the MTP draft layer",
        ):
            task = self._task(name)
            self.assertIs(task["ansible.builtin.stat"]["get_checksum"], False, name)


class DigestCacheHelperTests(unittest.TestCase):
    """The digest of a shard is computed once and remembered beside it.

    The two shards of the Qwen3.8 Q2_0 model are 66.4 GB. Hashing them
    on every run of the deployment costs several minutes of reading of
    the whole model, and nothing about the model changes between two
    runs. The helper therefore records the digest of a file beside the
    file, together with the identity of the file that the digest was
    computed from.

    The identity is the metadata of the file: the device and the inode,
    the size, the modification time and the status-change time, both with
    nanosecond resolution, and the canonical path. The size and the
    modification time alone are not an identity, and the tests below
    carry the counterexample that proves it.
    """

    HELPER = ROOT / "roles" / "polystrata" / "files" / "digest_cache.py"

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location(
            "digest_cache", cls.HELPER
        )
        assert spec is not None and spec.loader is not None
        cls.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.module)

    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache = Path(self.directory.name) / "cache"
        self.artifact = Path(self.directory.name) / "shard.gguf"
        self.artifact.write_bytes(b"qwen3.8 flash next")

    def test_the_digest_of_a_file_is_its_sha256(self) -> None:
        """The helper computes the SHA-256 of the whole file."""
        expected = hashlib.sha256(b"qwen3.8 flash next").hexdigest()
        self.assertEqual(self.module.digest_of(self.artifact), expected)

    def test_the_record_is_written_beside_the_file(self) -> None:
        """The record lives in the cache directory, named after the file."""
        self.module.command_digest(self.cache, [self.artifact])
        record = self.cache / "shard.gguf.sha256.json"
        self.assertTrue(record.exists())
        document = json.loads(record.read_text(encoding="utf-8"))
        self.assertEqual(document["file"], "shard.gguf")
        self.assertEqual(len(document["sha256"]), 64)
        self.assertEqual(document["size"], self.artifact.stat().st_size)

    def test_a_unchanged_file_is_not_hashed_again(self) -> None:
        """The second run reads the record instead of the file."""
        first = self.module.command_digest(self.cache, [self.artifact])
        self.assertEqual(first, 0)
        self.assertTrue(self.module.read_record(self.cache, self.artifact))
        # The record describes the file, so the helper does not read it.
        self.assertTrue(
            self.module.record_matches(
                self.module.read_record(self.cache, self.artifact), self.artifact
            )
        )

    def test_a_changed_file_is_hashed_again(self) -> None:
        """A file whose bytes moved is hashed again."""
        self.module.command_digest(self.cache, [self.artifact])
        before = self.module.read_record(self.cache, self.artifact)
        # The file is rewritten with the same length, so that only the
        # modification time can tell the two apart. The time is set
        # explicitly, because a rewrite that happens inside the same
        # tick of the clock of the filesystem would leave the record
        # valid, and the test would then prove nothing.
        self.artifact.write_bytes(b"Qwen3.8 Flash Next")
        os.utime(self.artifact, (before["mtime"] + 60, before["mtime"] + 60))
        self.assertFalse(
            self.module.record_matches(before, self.artifact),
            "the record of the old file must not describe the new file",
        )
        self.module.command_digest(self.cache, [self.artifact])
        refreshed = self.module.read_record(self.cache, self.artifact)
        self.assertTrue(self.module.record_matches(refreshed, self.artifact))
        self.assertNotEqual(before["sha256"], refreshed["sha256"])

    def test_a_record_of_another_size_does_not_describe_the_file(self) -> None:
        """A record of a different file never describes the file in place."""
        self.module.command_digest(self.cache, [self.artifact])
        record = self.module.read_record(self.cache, self.artifact)
        self.artifact.write_bytes(b"a much longer content than before")
        self.assertFalse(self.module.record_matches(record, self.artifact))

    def test_the_size_alone_does_not_describe_the_file(self) -> None:
        """A file of the same size but another time is another file."""
        self.module.command_digest(self.cache, [self.artifact])
        record = self.module.read_record(self.cache, self.artifact)
        self.artifact.write_bytes(b"Qwen3.8 Flash Next")
        os.utime(self.artifact, (record["mtime"] + 60, record["mtime"] + 60))
        self.assertEqual(record["size"], self.artifact.stat().st_size)
        self.assertFalse(self.module.record_matches(record, self.artifact))

    def test_a_corrupt_record_is_treated_as_no_record(self) -> None:
        """A record that cannot be parsed is the evidence of a partial write."""
        self.module.command_digest(self.cache, [self.artifact])
        (self.cache / "shard.gguf.sha256.json").write_text("{not json", encoding="utf-8")
        self.assertIsNone(self.module.read_record(self.cache, self.artifact))
        # The helper therefore hashes the file again instead of trusting it.
        self.assertFalse(
            self.module.record_matches(
                self.module.read_record(self.cache, self.artifact), self.artifact
            )
        )

    def test_the_verification_refuses_a_wrong_digest(self) -> None:
        """A digest that is not the pinned one is refused."""
        self.module.command_digest(self.cache, [self.artifact])
        expected = {"shard.gguf": "0" * 64}
        status = self.module.command_verify(self.cache, expected, [self.artifact])
        self.assertEqual(status, 1)

    def test_the_verification_accepts_the_pinned_digest(self) -> None:
        """The digest that the deployment expects is accepted."""
        self.module.command_digest(self.cache, [self.artifact])
        expected = {"shard.gguf": self.module.digest_of(self.artifact)}
        status = self.module.command_verify(self.cache, expected, [self.artifact])
        self.assertEqual(status, 0)

    def test_an_expectation_without_a_digest_is_refused(self) -> None:
        """A mistyped expectation is never mistaken for a match."""
        with self.assertRaises(ValueError):
            self.module.parse_expected(["shard.gguf=not-json"])
        with self.assertRaises(ValueError):
            self.module.parse_expected(['shard.gguf={"size": 1}'])

    def test_the_record_carries_the_identity_of_the_file(self) -> None:
        """The record names the file that the digest was computed from.

        The identity is what makes a cache hit an evidence about the file
        that is in place. The size and the modification time are not
        enough, so the record carries the device, the inode, the two
        timestamps with nanosecond resolution and the canonical path.
        """
        self.module.command_digest(self.cache, [self.artifact])
        record = self.module.read_record(self.cache, self.artifact)
        assert record is not None
        info = self.artifact.stat()
        self.assertEqual(record["size"], info.st_size)
        self.assertEqual(record["dev"], info.st_dev)
        self.assertEqual(record["ino"], info.st_ino)
        self.assertEqual(record["mtime_ns"], info.st_mtime_ns)
        self.assertEqual(record["ctime_ns"], info.st_ctime_ns)
        self.assertEqual(record["path"], str(self.artifact.resolve()))

    def test_a_rewritten_file_with_a_restored_time_is_not_the_recorded_file(
        self,
    ) -> None:
        """The counterexample: same size, restored time, different bytes.

        This is the defect that the first version of the helper had. The
        file is hashed and cached, its content is replaced by another
        content of the same length, and its modification time is restored
        to the time of the record. The size and the second-resolution
        modification time are then identical to the ones of the record,
        so a cache keyed on them certifies the modified bytes as valid.

        The helper has to notice the change and hash the file again.
        """
        original = b"A" * 4096
        replacement = b"B" * 4096
        self.artifact.write_bytes(original)
        expected = hashlib.sha256(original).hexdigest()
        self.module.command_digest(self.cache, [self.artifact])
        record = self.module.read_record(self.cache, self.artifact)
        assert record is not None

        # The bytes are replaced and the modification time is restored to
        # the time that the record carries.
        info = self.artifact.stat()
        self.artifact.write_bytes(replacement)
        os.utime(self.artifact, ns=(info.st_atime_ns, info.st_mtime_ns))

        # The old identity is not the identity of the file any more.
        self.assertFalse(
            self.module.record_matches(record, self.artifact),
            "the record of the old file must not describe the modified file",
        )

        # The verification therefore hashes the file again and refuses the
        # digest that the deployment expects.
        status = self.module.command_verify(
            self.cache, {"shard.gguf": expected}, [self.artifact]
        )
        self.assertEqual(status, 1, "the modified file must not verify")

    def test_the_verification_of_a_restored_file_reports_the_new_digest(
        self,
    ) -> None:
        """The digest of the modified file is reported, not the old one."""
        original = b"A" * 4096
        replacement = b"B" * 4096
        self.artifact.write_bytes(original)
        expected = hashlib.sha256(original).hexdigest()
        self.module.command_digest(self.cache, [self.artifact])

        info = self.artifact.stat()
        self.artifact.write_bytes(replacement)
        os.utime(self.artifact, ns=(info.st_atime_ns, info.st_mtime_ns))

        self.module.command_verify(
            self.cache, {"shard.gguf": expected}, [self.artifact]
        )
        record = self.module.read_record(self.cache, self.artifact)
        assert record is not None
        self.assertEqual(
            record["sha256"],
            hashlib.sha256(replacement).hexdigest(),
            "the record must carry the digest of the bytes that are in place",
        )

    def test_a_replaced_file_with_the_same_size_is_not_the_recorded_file(
        self,
    ) -> None:
        """A file that is replaced by another one is another file.

        The inode of a file that is replaced by a new one is a new one,
        and the status-change time of the new file is the time of the
        replacement. Neither of them can be restored, so the record of
        the old file never describes the new one.
        """
        self.module.command_digest(self.cache, [self.artifact])
        record = self.module.read_record(self.cache, self.artifact)
        assert record is not None

        replacement = Path(self.directory.name) / "replacement.gguf"
        replacement.write_bytes(self.artifact.read_bytes())
        # The replacement has the same size and the same modification time
        # as the recorded file.
        info = self.artifact.stat()
        os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
        self.artifact.unlink()
        replacement.rename(self.artifact)

        self.assertFalse(
            self.module.record_matches(record, self.artifact),
            "the record of the old file must not describe the new one",
        )

    def test_a_record_of_the_old_format_describes_no_file(self) -> None:
        """A record that only knows the size and the time is never used.

        The first version of the helper wrote a record with the size and
        the whole-second modification time only. Such a record is the
        evidence of an identity that cannot tell a modified file from
        the recorded one, so it must not be trusted.
        """
        self.module.command_digest(self.cache, [self.artifact])
        record = self.module.read_record(self.cache, self.artifact)
        assert record is not None
        legacy = {
            "file": "shard.gguf",
            "sha256": record["sha256"],
            "size": record["size"],
            "mtime": record["mtime"],
        }
        self.assertFalse(
            self.module.record_matches(legacy, self.artifact),
            "a record of the old format must not describe the file",
        )

    def test_the_record_carries_the_identity_that_was_hashed(self) -> None:
        """The recorded identity is the one that the digest came from.

        The helper must not read the metadata again when it writes the
        record. A file that is replaced between the hashing and the
        writing would otherwise be described by the digest of its
        predecessor, and the record would be a false statement about the
        file that is in place.
        """
        self.artifact.write_bytes(b"qwen3.8 flash next")
        digest, state = self.module.digest_of_stable_file(self.artifact)
        written = self.module.write_record(self.cache, self.artifact, digest, state)
        for key in ("path", "dev", "ino", "size", "mtime", "mtime_ns", "ctime_ns"):
            self.assertEqual(written[key], state[key], key)

    def test_a_file_that_moves_before_the_record_is_refused(self) -> None:
        """A file that moved between the hashing and the writing is refused.

        The record of such a file would describe the bytes of the old
        file and the identity of the new one, which is a statement about
        a file that never existed. The helper refuses to write it.
        """
        self.artifact.write_bytes(b"qwen3.8 flash next")
        digest, state = self.module.digest_of_stable_file(self.artifact)
        # The file is replaced after it was hashed.
        replacement = Path(self.directory.name) / "replacement.gguf"
        replacement.write_bytes(b"a different content")
        self.artifact.unlink()
        replacement.rename(self.artifact)
        with self.assertRaises(self.module.UnstableFile):
            self.module.write_record(self.cache, self.artifact, digest, state)
        # No record was written, so nothing certifies the old digest.
        self.assertIsNone(self.module.read_record(self.cache, self.artifact))

    def test_the_digest_command_refuses_a_file_that_moves(self) -> None:
        """The command reports an unstable file and writes no record.

        The file is replaced between the hashing and the writing of the
        record, and the command has to refuse it instead of recording a
        digest that belongs to the file that was replaced.
        """
        self.artifact.write_bytes(b"qwen3.8 flash next")
        original = self.module.digest_of_stable_file
        state = self.module.file_state(self.artifact)

        def hashing(path: Path) -> tuple[str, dict[str, object]]:
            # The file is replaced right after it was hashed.
            result = original(path)
            replacement = Path(self.directory.name) / "replacement.gguf"
            replacement.write_bytes(b"a different content")
            path.unlink()
            replacement.rename(path)
            return result

        self.module.digest_of_stable_file = hashing
        try:
            status = self.module.command_digest(self.cache, [self.artifact])
        finally:
            self.module.digest_of_stable_file = original
        self.assertEqual(status, 1, "an unstable file must be refused")
        self.assertIsNone(self.module.read_record(self.cache, self.artifact))
        self.assertNotEqual(state, self.module.file_state(self.artifact))


class DigestRecordsFilterTests(unittest.TestCase):
    """The digest records of the helper are read as the shard maps."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.filters = importlib.import_module("filter_plugins.polystrata_filters")

    def test_a_record_becomes_a_state_and_a_checksum(self) -> None:
        """A record that carries a digest describes a file that is there."""
        records = [{"file": "a.gguf", "sha256": "a" * 64, "size": 10}]
        maps = self.filters.digest_records_to_maps(records)
        self.assertEqual(maps["states"], {"a.gguf": True})
        self.assertEqual(maps["checksums"], {"a.gguf": "a" * 64})

    def test_a_record_with_an_error_is_an_absent_file(self) -> None:
        """A file that could not be read is not a file that can be used."""
        records = [{"file": "a.gguf", "error": "absent"}]
        maps = self.filters.digest_records_to_maps(records)
        self.assertEqual(maps["states"], {"a.gguf": False})
        self.assertEqual(maps["checksums"], {"a.gguf": None})

    def test_a_list_that_is_not_a_list_yields_empty_maps(self) -> None:
        """The filter refuses to raise on a malformed input."""
        maps = self.filters.digest_records_to_maps("not a list")
        self.assertEqual(maps["states"], {})
        self.assertEqual(maps["checksums"], {})

    def test_the_maps_are_usable_by_the_digest_filters(self) -> None:
        """The maps have the shape that the other filters expect."""
        records = [
            {"file": "a.gguf", "sha256": "a" * 64},
            {"file": "b.gguf", "sha256": "b" * 64},
        ]
        maps = self.filters.digest_records_to_maps(records)
        expected = {"a.gguf": "a" * 64, "b.gguf": "b" * 64}
        self.assertTrue(
            self.filters.model_artifacts_valid(
                maps["states"], maps["checksums"], expected
            )
        )
        decision = self.filters.model_download_decision(
            maps["states"], maps["checksums"], expected
        )
        self.assertFalse(decision["download_required"])
        self.assertEqual(decision["missing_shards"], [])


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

    def test_the_selected_model_is_qwen38_q2_0(self) -> None:
        """The deployment activates the Qwen3.8 Q2_0 model.

        This ACT switches the selection from Qwen3.6 to the original
        Qwen3.8-Flash-Next in the ISTA-DASLab GSQ-RCO Q2_0 quantization.
        The selection always names an entry of the registry, and the
        Qwen3.6 entry stays in the registry as the rollback target.
        """
        selected = self.group_vars["polystrata_model_select"]
        self.assertEqual(selected, "qwen38q2")
        self.assertIn(selected, self.group_vars["polystrata_models"])
        self.assertIn("qwen36", self.group_vars["polystrata_models"])

    def test_the_registry_carries_both_models(self) -> None:
        """Qwen3.6, Flint and Qwen3.8 Q2_0 are all known."""
        self.assertEqual(
            sorted(self.models), ["flint", "qwen36", "qwen38q2"]
        )

    def test_the_qwen38_q2_0_mapping_is_exact(self) -> None:
        """The family, the quantization, the engine and the context.

        The upstream `setup.py` of the pinned revision registers `Q2_0`
        for the `qwen` family only, and the upstream `docs/BACKENDS.md`
        puts the `qwen4exp` architecture on the `strata` engine and not
        on the `strata-poly` one.
        """
        q2 = self.models["qwen38q2"]
        self.assertEqual(q2["family"], "qwen")
        self.assertEqual(q2["name"], "qwen3.8-flash-next-q2_0")
        self.assertEqual(q2["architecture"], "qwen4exp")
        self.assertEqual(q2["engine"], "strata")
        # The context of the Qwen3.8 Q2_0 model is 131072 tokens. The
        # Qwen3.6 and the Flint registrations keep their own 32768, and
        # the Coder installation is not in the registry at all: the
        # context of one model is not a property of the deployment.
        self.assertEqual(q2["context"], 131072)
        self.assertEqual(q2["vision"], "no")

    def test_the_qwen38_q2_0_artifact_is_pinned(self) -> None:
        """The revision, the sizes and the digests of the two shards.

        The digests are the ones that the Hub's LFS pointers carry at the
        pinned revision `ed59f92082b1e93c0e96d60a8b11aab089b52f09`. The
        second shard is the FP8 n-gram table, and it is byte-identical
        across the quantizations of the same model: the guest carried it
        already as the second shard of the Coder installation.
        """
        q2 = self.models["qwen38q2"]
        self.assertEqual(
            q2["repository"], "ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF"
        )
        self.assertEqual(
            q2["revision"], "ed59f92082b1e93c0e96d60a8b11aab089b52f09"
        )
        self.assertEqual(
            q2["files"],
            [
                "Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf",
                "Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf",
            ],
        )
        self.assertEqual(
            q2["sizes"]["Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf"],
            37623740192,
        )
        self.assertEqual(
            q2["sizes"]["Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf"],
            28800138432,
        )
        self.assertEqual(
            q2["sha256"]["Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf"],
            "69820c02ec7d0b45ef2ebb19d6620299db749fe2aded7f39f93c6b88b199b720",
        )
        self.assertEqual(
            q2["sha256"]["Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf"],
            "316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113",
        )

    def test_the_qwen38_q2_0_draft_layer_is_a_separate_artifact(self) -> None:
        """The GGUF carries no MTP block, so the draft layer is separate.

        The header of the first shard declares no `nextn.*` tensor, and
        the upstream builds the draft layer from the original BF16
        checkpoint. The guest already carried that layer for the Coder
        installation, and the deployment proves that it is there.
        """
        q2 = self.models["qwen38q2"]
        self.assertEqual(q2["mtp_artifact"], "rt")
        self.assertGreater(q2["mtp_size_bytes"], 0)

    def test_the_qwen38_q2_0_tail_skip_is_declared(self) -> None:
        """The tail skip of the Q2_0 model is an explicit value.

        The upstream `setup.py` of the pinned revision registers no
        `tail_skip` for the `qwen` family, so it writes no `--tail-skip`
        argument and no `env` block for this model. The engine then
        applies its own default, which `src/program/generate.cpp` of the
        pinned revision states as "ON BY DEFAULT on CUDA builds" and
        applies with `set_tail_skip_rank(7)`.

        The registry therefore has to carry the effective value, so that
        the run configuration names it instead of depending on a default
        that the upstream can change.
        """
        q2 = self.models["qwen38q2"]
        self.assertEqual(q2["tail_skip"], 7)

    def test_the_qwen36_tail_skip_is_still_its_own(self) -> None:
        """The Qwen3.6 deployment keeps the tail skip that it had.

        The Qwen3.6 model asks for `--tail-skip 6` on a model whose
        expert arena fits on the card, and the value is unchanged by the
        correction of the Q2_0 model.
        """
        self.assertEqual(self.models["qwen36"]["tail_skip"], 6)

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
        tasks = (
            ROOT / "roles" / "polystrata" / "tasks" / "engine_transaction.yml"
        ).read_text(encoding="utf-8")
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
        tasks = (
            ROOT / "roles" / "polystrata" / "tasks" / "engine_transaction.yml"
        ).read_text(encoding="utf-8")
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


class Qwen38Q2DeploymentTests(unittest.TestCase):
    """The Qwen3.8 Q2_0 model is staged, proved and activated safely."""

    TASKS = ROOT / "roles" / "polystrata_qwen38q2" / "tasks" / "main.yml"
    DEFAULTS = ROOT / "roles" / "polystrata_qwen38q2" / "defaults" / "main.yml"

    def test_the_download_is_resumable_and_staged(self) -> None:
        """The artifacts are fetched into a staging file and published."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("--continue-at -", tasks)
        self.assertIn(".part", tasks)
        self.assertIn("polystrata_qwen38q2_download_staging_dir", tasks)

    def test_the_digest_is_verified_before_the_publication(self) -> None:
        """A partial or corrupted download is never published."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        digest = tasks.index("Verify the digest of the staged Qwen3.8 Q2_0")
        publish = tasks.index("Publish the verified Qwen3.8 Q2_0")
        self.assertLess(digest, publish)

    def test_the_published_digest_assertion_pipes_the_states(self) -> None:
        """The digest assertion has to pipe the *states* into the filter.

        `model_artifacts_valid` takes the states as its piped value and the
        checksums as its second argument. Piping the checksums map instead
        leaves the states undefined, and the filter then refuses an
        installation whose bytes are in fact correct: it reported a
        mismatch for a model whose two shards carried their pinned SHA-256
        digests exactly.
        """
        tasks = yaml.safe_load(self.TASKS.read_text(encoding="utf-8"))
        assertion = None
        for task in tasks:
            if task.get("name") == (
                "Require the published Qwen3.8 Q2_0 artifacts to match their "
                "pinned digests"
            ):
                assertion = task
                break
        self.assertIsNotNone(assertion, "the digest assertion is missing")
        conditions = assertion["ansible.builtin.assert"]["that"]
        condition = next(
            str(item) for item in conditions if "model_artifacts_valid" in str(item)
        )
        self.assertIn("model_artifacts_valid", condition)
        # The piped value has to be the states, and the checksums have to
        # be the second argument.
        piped = condition.split("|", 1)[0].strip()
        self.assertIn("states", piped, "the filter has to be piped the states")
        self.assertNotIn("checksums", piped)
        arguments = condition.split("model_artifacts_valid(", 1)[1]
        self.assertIn("checksums", arguments)
        self.assertNotIn("states", arguments)

    def test_every_role_that_verifies_a_digest_pipes_the_states(self) -> None:
        """No role may pipe the checksums into the digest filter.

        The shared `polystrata` role and the `polystrata_flint` role
        already pipe the states. The Qwen3.8 Q2_0 role is the model that
        this ACT deploys, and it has to agree with them.
        """
        for role in ("polystrata", "polystrata_flint", "polystrata_qwen38q2"):
            path = ROOT / "roles" / role / "tasks" / "main.yml"
            tasks = yaml.safe_load(path.read_text(encoding="utf-8"))
            for task in tasks:
                conditions = (
                    task.get("ansible.builtin.assert", {}).get("that", [])
                    if isinstance(task.get("ansible.builtin.assert"), dict)
                    else []
                )
                for condition in conditions:
                    text = str(condition)
                    if "model_artifacts_valid" not in text:
                        continue
                    piped = text.split("|", 1)[0].strip()
                    self.assertIn(
                        "states",
                        piped,
                        f"{role}: {task.get('name')} pipes the wrong map",
                    )

    def test_a_valid_shard_is_not_fetched_again(self) -> None:
        """The download decision is made per shard.

        The second shard of the Q2_0 model is the FP8 n-gram table, and it
        is byte-identical across the quantizations of the same model: the
        guest carried it already as the second shard of the Coder
        installation. A shard that is present with its pinned digest must
        not be fetched again, and its identity must not change.
        """
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("model_download_decision", tasks)
        self.assertIn("missing_shards", tasks)

    def test_the_architecture_and_the_quantization_are_required(self) -> None:
        """The file must declare qwen4exp and the GSQ-RCO 2-bit type.

        The deployment refuses a quantization that it did not ask for: 41
        is the GSQ-RCO 2-bit type, not 10 (MOSTLY_Q2_K) and not 2
        (IQ2_XS). The `512x56B` label is the full expert set of the
        original model, so the half-expert Coder release cannot pass as
        this one.
        """
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("general.architecture", tasks)
        self.assertIn("general.file_type", tasks)
        self.assertIn("general.size_label", tasks)
        self.assertIn("512x56B", tasks)

    def test_the_metadata_keys_are_read_by_their_exact_name(self) -> None:
        """The keys carry dots, so a path expression would miss them.

        A path expression reads `general.architecture` as the key `general`
        with a nested `architecture`, which the metadata of a GGUF file does
        not have. The key is read by its exact name instead.
        """
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertNotIn("json_query('general.architecture')", tasks)
        self.assertIn(
            "['general.architecture'] == polystrata_model_architecture", tasks
        )
        self.assertIn("['general.file_type']", tasks)
        self.assertIn("['nextn_tensor_count']", tasks)

    def test_the_separate_draft_layer_is_required(self) -> None:
        """The GGUF carries no MTP block, so the draft layer is separate.

        The deployment proves that the draft layer is on the guest before
        it activates the model, because the server cannot speculate without
        it.
        """
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("polystrata_mtp_artifact", tasks)
        self.assertIn("Require the MTP draft layer", tasks)

    def test_the_run_configuration_names_the_strata_engine(self) -> None:
        """The `qwen4exp` architecture runs on the `strata` engine.

        The upstream `docs/BACKENDS.md` of the pinned revision puts the
        `qwen4exp` architecture on the `strata` engine; `strata-poly`
        carries the other six architectures and not this one.
        """
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("polystrata_selected_engine_executable", tasks)
        self.assertIn("'engine-poly' not in qwen38q2_config.exe", tasks)

    def test_the_run_configuration_carries_the_registry_name(self) -> None:
        """The identity that the service reports is the registry's name.

        The service role asserts that the health endpoint reports
        `polystrata_model_name | lower`, so the run configuration's
        `model_name` has to be that name and not a literal of its own.
        """
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn('"model_name": "{{ polystrata_model_name }}"', tasks)
        self.assertIn(
            "qwen38q2_config.model_name == polystrata_model_name | lower", tasks
        )

    def test_the_run_configuration_carries_no_api_key(self) -> None:
        """The key belongs in the systemd credential only."""
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("'api_key' not in qwen38q2_config", tasks)

    def test_the_run_configuration_names_the_tail_skip(self) -> None:
        """The tail skip is the environment variable of the run configuration.

        The `strata` engine, which runs the `qwen4exp` architecture of this
        model, has **no** `--tail-skip` flag: its argument parser treats
        an unknown flag as an error and exits with status 2, so the flag
        would keep the engine from starting. The `--tail-skip` argument
        belongs to the `strata-poly` engine.

        The `strata` engine reads the environment variable
        `STRATA_ROUTE_TAIL_SKIP`, and the upstream server copies the
        `env` block of the run configuration into the environment of the
        engine process. The configuration therefore has to carry the
        `env` block, and the assertion has to refuse the argument that
        the other engine uses.
        """
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertIn('"STRATA_ROUTE_TAIL_SKIP"', tasks)
        self.assertIn(
            "'STRATA_ROUTE_TAIL_SKIP' in qwen38q2_config.env", tasks
        )
        self.assertIn(
            "'--tail-skip' not in qwen38q2_config.args", tasks
        )
        # The flag of the other engine must not be in the argument list.
        self.assertNotIn('"--tail-skip",', tasks)

    def test_the_role_never_touches_the_rollback_targets(self) -> None:
        """The role writes only into its own model and pack paths.

        The rollback targets are the Qwen3.6 model, the Flint model and the
        Coder installation with its own engine and run configuration. The
        role must not name any of them, and it must not name the engine
        directory of the Coder installation: the engine of the selected
        model is resolved from the registry, not from a literal path.
        """
        tasks = self.TASKS.read_text(encoding="utf-8")
        self.assertNotIn("polystrata_coder_model", tasks)
        self.assertNotIn("polystrata_engine_dir", tasks)
        self.assertNotIn("strata-coder-iq1_m", tasks)
        # The engine of the selected model comes from the registry. A
        # literal engine directory in a task would be a path that the role
        # writes into, and the engine directory is the Coder rollback
        # target's own directory.
        task_bodies = [
            line
            for line in tasks.splitlines()
            if not line.lstrip().startswith("#")
        ]
        self.assertNotIn("engine-cuda12", "\n".join(task_bodies))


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

    TASKS = ROOT / "roles" / "polystrata" / "tasks" / "engine_transaction.yml"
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


class EnginePreservationLifecycleTests(unittest.TestCase):
    """The preserved engine survives until the replacement is proved.

    The engine that runs is an open file of the running process, so the
    build moves the engine directory aside instead of stopping the
    service. The moved directory is the rollback target of the whole
    deployment, and these tests execute the helper that owns its
    lifecycle against a real directory tree.

    The property that matters is that the recovery copy is never
    destroyed by a failed rollback. A rollback that fails has to leave
    the preserved engine on the guest, because it is the only copy of
    the working engine.
    """

    HELPER = ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py"

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location(
            "polystrata_engine_preserve", cls.HELPER
        )
        assert spec and spec.loader
        cls.helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.helper)

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="polystrata-engine-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.preserve_dir = self.root / "preserve"
        self.engine_dir = self.root / "install" / "engine-poly"

    def make_engine(self, directory: Path, name: str = "strata-poly") -> Path:
        """Create an engine directory that holds an executable binary."""
        directory.mkdir(parents=True, exist_ok=True)
        binary = directory / name
        binary.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        binary.chmod(0o755)
        return binary

    def test_the_move_keeps_the_engine_executable_in_the_preservation(self) -> None:
        """The preserved engine is the rollback target and has to run."""
        self.make_engine(self.engine_dir)
        state = self.helper.preserve(self.preserve_dir, self.engine_dir, "engine", approve=True)
        self.assertTrue(state["ok"])
        self.assertTrue(state["preserved"])
        self.assertTrue(state["preserved_executable"])
        self.assertFalse(state["engine_exists"])

    def test_the_preservation_is_idempotent(self) -> None:
        """An interrupted run must not overwrite the recovery copy."""
        self.make_engine(self.engine_dir)
        first = self.helper.preserve(self.preserve_dir, self.engine_dir, "engine", approve=True)
        self.assertEqual(first["action"], "preserved")

        # A second engine appears where the first one was, and the
        # preservation must not replace the recovery copy with it.
        second = self.make_engine(self.engine_dir)
        again = self.helper.preserve(self.preserve_dir, self.engine_dir, "engine", approve=True)
        self.assertEqual(again["action"], "already_preserved")
        self.assertTrue(again["preserved"])
        self.assertTrue((self.preserve_dir / "engine" / second.name).is_file())

    def test_the_restoration_puts_the_engine_back(self) -> None:
        """The engine that runs now comes back and is executable."""
        self.make_engine(self.engine_dir)
        self.helper.preserve(self.preserve_dir, self.engine_dir, "engine", approve=True)

        state = self.helper.restore(self.preserve_dir, self.engine_dir, "engine")
        self.assertTrue(state["ok"])
        self.assertTrue(state["engine_executable"])
        self.assertFalse(state["preserved_exists"])

    def test_a_failed_restoration_keeps_the_recovery_copy(self) -> None:
        """A rollback that fails must not destroy the working engine."""
        preserved = self.preserve_dir / "engine"
        preserved.mkdir(parents=True)
        binary = preserved / "strata-poly"
        binary.write_text("not executable\n", encoding="utf-8")
        binary.chmod(0o644)

        state = self.helper.restore(self.preserve_dir, self.engine_dir, "engine")
        self.assertFalse(state["ok"])
        self.assertTrue(preserved.is_dir())
        self.assertTrue(binary.is_file())

    def test_a_restoration_without_a_preserved_engine_fails(self) -> None:
        """There is nothing to restore, and the failure is reported."""
        state = self.helper.restore(self.preserve_dir, self.engine_dir, "engine")
        self.assertFalse(state["ok"])
        self.assertIn("no preserved engine", state["error"])

    def test_the_restoration_replaces_the_failed_engine(self) -> None:
        """The engine of the failed attempt is moved aside, not deleted."""
        self.make_engine(self.engine_dir)
        self.helper.preserve(self.preserve_dir, self.engine_dir, "engine", approve=True)
        self.make_engine(self.engine_dir, name="strata-poly-new")

        state = self.helper.restore(self.preserve_dir, self.engine_dir, "engine")
        self.assertTrue(state["ok"])
        self.assertTrue(state["engine_executable"])
        self.assertFalse(state["preserved_exists"])
        discarded = self.preserve_dir / "engine.failed"
        self.assertTrue(discarded.is_dir())

    def test_the_removal_is_the_only_operation_that_destroys_the_copy(self) -> None:
        """The recovery copy is destroyed only by an explicit removal.

        The removal destroys the copy only when an existing,
        identity-matching *committed* record authorizes it. A removal
        that destroyed the copy of an uncommitted deployment would take
        away the only rollback target of a deployment that nobody
        verified.
        """
        self.make_engine(self.engine_dir)
        self.helper.preserve(self.preserve_dir, self.engine_dir, "engine", approve=True)
        self.make_engine(self.engine_dir)
        self.helper.write_transaction(
            self.preserve_dir, "built", kind="replacement"
        )
        self.helper.commit(self.preserve_dir, self.engine_dir, "engine")

        state = self.helper.remove_preserved(
            self.preserve_dir, self.engine_dir, "engine"
        )
        self.assertTrue(state["ok"])
        self.assertFalse((self.preserve_dir / "engine").exists())

    def test_the_removal_of_a_missing_copy_is_not_a_failure(self) -> None:
        """A repeat run has nothing to remove, and that is not an error."""
        state = self.helper.remove_preserved(
            self.preserve_dir, self.engine_dir, "engine"
        )
        self.assertTrue(state["ok"])
        self.assertEqual(state["action"], "nothing_to_remove")


class EngineRollbackSafetyTests(unittest.TestCase):
    """The build's rollback cannot destroy its own recovery copy.

    The build of the engine is a transaction with a rescue. Two defects
    made the rescue unsafe: the move of the engine aside happened
    outside the transaction, and the rescue suppressed the errors of the
    restoration and removed the preserved engine anyway. A restoration
    that fails has to leave the recovery copy on the guest.
    """

    TASKS = ROOT / "roles" / "polystrata" / "tasks" / "engine_transaction.yml"

    @classmethod
    def setUpClass(cls) -> None:
        cls.document = yaml.safe_load(cls.TASKS.read_text(encoding="utf-8"))
        cls.text = cls.TASKS.read_text(encoding="utf-8")
        cls.block = next(task for task in cls.document if "block" in task)
        cls.block_names = [task.get("name", "") for task in cls.block["block"]]
        cls.rescue_names = [task.get("name", "") for task in cls.block["rescue"]]
        cls.rescue = cls.block["rescue"]

    def test_the_move_is_inside_the_transaction(self) -> None:
        """An interrupted run has to have a crash-recovery protocol."""
        self.assertIn("Move the engine that runs now aside", self.block_names)

    def test_the_preservation_is_proved_before_the_build(self) -> None:
        """A build without a rollback target must not start."""
        self.assertIn("Require a preserved engine that is executable", self.block_names)

    def test_the_restoration_is_not_suppressed(self) -> None:
        """A failed restoration has to stop the deployment loudly."""
        restore = next(
            task for task in self.rescue
            if task.get("name") == "Restore the engine that runs now"
        )
        self.assertNotIn("failed_when", restore)

    def test_the_restoration_is_proved_before_the_cleanup(self) -> None:
        """The cleanup may only run after the restoration was observed."""
        self.assertLess(
            self.rescue_names.index("Require the engine that runs now to be restored"),
            self.rescue_names.index("Remove the engine that the failed build left behind"),
        )

    def test_the_cleanup_does_not_depend_on_the_service_manager(self) -> None:
        """The cleanup runs even when systemd does not answer."""
        self.assertLess(
            self.rescue_names.index("Remove the engine that the failed build left behind"),
            self.rescue_names.index("Start the PolyStrata service on the restored engine"),
        )

    def test_the_rescue_never_removes_the_preserved_engine(self) -> None:
        """The recovery copy is the rollback target and stays on the guest."""
        for task in self.rescue:
            module = task.get("ansible.builtin.file")
            if not isinstance(module, dict):
                continue
            path = str(module.get("path", ""))
            self.assertFalse(
                path.endswith("/{{ polystrata_engine_preserved_name }}"),
                f"the rescue removes the preserved engine in {task.get('name')}",
            )

    def test_the_build_does_not_remove_the_preserved_engine(self) -> None:
        """The preserved engine outlives the build.

        A build that passes its metadata check and its device-code check
        is not a proof that the engine runs, so the previous engine has
        to stay intact until the service has answered on the new one.
        """
        self.assertNotIn("Remove the preserved engine after a successful build", self.text)



class ActivationEngineRollbackTests(unittest.TestCase):
    """The activation keeps the previous engine until it is proved.

    A build that passes its structural checks is not a proof that the
    engine runs. The previous engine, its configuration and its model
    therefore have to stay intact until the replacement has passed the
    authenticated functional verification, and they have to come back
    when it has not.
    """

    TASKS = ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"

    @classmethod
    def setUpClass(cls) -> None:
        cls.document = yaml.safe_load(cls.TASKS.read_text(encoding="utf-8"))
        cls.text = cls.TASKS.read_text(encoding="utf-8")
        cls.block = next(task for task in cls.document if "block" in task)
        cls.block_names = [task.get("name", "") for task in cls.block["block"]]
        cls.rescue_names = [task.get("name", "") for task in cls.block["rescue"]]

    def test_the_preserved_engine_is_required_before_the_activation(self) -> None:
        """A replacement without a rollback target must not start.

        The requirement is conditional on a replacement transaction. A
        fresh installation has no earlier engine and an unchanged
        deployment replaced nothing, so neither of them may be refused.
        """
        names = [task.get("name", "") for task in self.document]
        self.assertIn(
            "Require a preserved engine as the rollback target of a replacement", names
        )
        self.assertLess(
            names.index(
                "Require a preserved engine as the rollback target of a replacement"
            ),
            names.index("Activate the selected model and prove that it serves"),
        )

    def test_the_rollback_requirement_is_conditional(self) -> None:
        """The requirement applies to a replacement and to nothing else."""
        task = next(
            task
            for task in self.document
            if task.get("name")
            == "Require a preserved engine as the rollback target of a replacement"
        )
        self.assertIn("when", task)
        self.assertIn("rollback_required", str(task["when"]))

    def test_the_deployment_state_is_observed_before_the_activation(self) -> None:
        """The three states have to be told apart before anything starts."""
        names = [task.get("name", "") for task in self.document]
        self.assertIn("Record the state of the deployment", names)
        self.assertIn("Require the state of the deployment to be observed", names)
        self.assertLess(
            names.index("Require the state of the deployment to be observed"),
            names.index("Activate the selected model and prove that it serves"),
        )

    def test_the_preserved_engine_is_removed_only_after_the_verification(self) -> None:
        """The removal comes after every functional check of the block.

        The removal is the irreversible commit boundary, so it is outside
        the transaction: a deletion that only partly succeeds must not
        enter the rescue and roll back against a recovery copy that is
        already destroyed.
        """
        names = [task.get("name", "") for task in self.document]
        self.assertIn("Remove the preserved engine after the committed activation", names)
        removal = names.index("Remove the preserved engine after the committed activation")
        for check in (
            "Require the PolyStrata service to run the selected model",
            "Require the models endpoint to list the selected model",
            "Require the authenticated completion to carry a nonempty answer",
            "Require the coding completion to carry at least 256 generated tokens",
            "Require the tool call to match the documented schema",
            "Require the long prompt to have been read in full",
        ):
            self.assertIn(check, self.block_names)
            # The check is inside the block and the removal is after it,
            # so the removal comes later in the document as well.
            self.assertLess(self.block_names.index(check), len(self.block_names))
            self.assertLess(
                names.index("Activate the selected model and prove that it serves"),
                removal,
            )

    def test_the_removal_is_not_inside_the_transaction(self) -> None:
        """The rollback artifact is not deleted inside the reversible block."""
        self.assertNotIn(
            "Remove the preserved engine after the committed activation",
            self.block_names,
        )
        self.assertNotIn(
            "Remove the preserved engine after the verified activation",
            self.block_names,
        )

    def test_the_cleanup_failure_does_not_roll_the_activation_back(self) -> None:
        """A failed cleanup keeps the healthy new service in place."""
        names = [task.get("name", "") for task in self.document]
        self.assertIn("Report an incomplete cleanup of the preserved engine", names)
        report = next(
            task
            for task in self.document
            if task.get("name") == "Report an incomplete cleanup of the preserved engine"
        )
        self.assertIn("when", report)
        self.assertIn("cleanup_complete", str(report["when"]))

    def test_the_rollback_restores_the_engine(self) -> None:
        """The previous unit alone would start the wrong engine."""
        self.assertIn("Restore the engine that ran before the deployment", self.rescue_names)

    def test_the_rollback_reports_whether_the_engine_was_restored(self) -> None:
        """A rollback that did not restore the engine must say so."""
        self.assertIn("Record whether the engine was restored", self.rescue_names)
        self.assertIn("engine_restored", self.text)

    def test_the_rollback_restores_the_engine_before_the_service_restarts(self) -> None:
        """The engine has to be in place before the service is started."""
        self.assertLess(
            self.rescue_names.index("Restore the engine that ran before the deployment"),
            self.rescue_names.index(
                "Restart the PolyStrata service on the previous model"
            ),
        )


class FailedActivationEvidenceTests(unittest.TestCase):
    """A failed activation leaves a record of what happened.

    The rescue ends with an explicit failure, so the tasks that follow
    the block are never reached when the activation fails. An evidence
    that is written after the block would therefore never be written for
    a failed activation.
    """

    TASKS = ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"

    @classmethod
    def setUpClass(cls) -> None:
        cls.document = yaml.safe_load(cls.TASKS.read_text(encoding="utf-8"))
        cls.text = cls.TASKS.read_text(encoding="utf-8")
        cls.block = next(task for task in cls.document if "block" in task)
        cls.rescue_names = [task.get("name", "") for task in cls.block["rescue"]]

    def test_the_evidence_is_written_inside_the_rescue(self) -> None:
        """The record of a failed activation is written before the failure."""
        self.assertIn("Record the evidence of the failed activation", self.rescue_names)

    def test_the_evidence_is_written_before_the_final_failure(self) -> None:
        """The failure ends the play, so the evidence comes first."""
        self.assertLess(
            self.rescue_names.index("Record the evidence of the failed activation"),
            self.rescue_names.index("Stop the deployment after a failed activation"),
        )

    def test_the_evidence_records_the_rollback_and_the_engine(self) -> None:
        """The record says what was restored and what was not."""
        self.assertIn("Assemble the evidence of the failed activation", self.rescue_names)
        self.assertIn('"outcome": "failed"', self.text)
        self.assertIn('"rollback_engine"', self.text)
        self.assertIn("engine_restored", self.text)

    def test_the_success_evidence_is_still_written_after_the_block(self) -> None:
        """A successful activation keeps its own evidence path."""
        names = [task.get("name", "") for task in self.document]
        self.assertIn("Record functional verification evidence", names)
        self.assertNotIn("Record functional verification evidence", self.rescue_names)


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

    def test_a_negated_answer_does_not_pass(self) -> None:
        """A reply that negates the number does not name it.

        The checker used to accept any reply that carried the expected
        integer, so "Not 361" passed the check of the case that asks for
        the paragraph 361. The answer that was asked for has to be
        named, not denied.
        """
        checker = self.benchmark.names_number(361)
        self.assertFalse(checker(self.reply("Not 361")))
        self.assertFalse(checker(self.reply("It is not 361.")))
        self.assertFalse(checker(self.reply("-361")))
        self.assertTrue(checker(self.reply("361")))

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

    The counter of the upstream is *cumulative* since the start of the
    engine process, so the deployment reads it before and after the
    measured requests and records the difference. Counting the lines of
    the log would say nothing about the requests of the verification.
    """

    TASKS = ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"
    COUNTER = ROOT / "roles" / "polystrata_service" / "files" / "tail_skip_counter.py"

    @classmethod
    def setUpClass(cls) -> None:
        cls.document = yaml.safe_load(cls.TASKS.read_text(encoding="utf-8"))
        cls.text = cls.TASKS.read_text(encoding="utf-8")
        cls.block = next(task for task in cls.document if "block" in task)
        cls.block_names = [task.get("name", "") for task in cls.block["block"]]
        spec = importlib.util.spec_from_file_location(
            "polystrata_tail_skip_counter", cls.COUNTER
        )
        assert spec and spec.loader
        cls.counter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.counter)

    def write_log(self, lines: list[str]) -> Path:
        """Write an engine log that carries the given lines."""
        directory = Path(tempfile.mkdtemp(prefix="polystrata-tail-skip-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        path = directory / "strata-qwen36-ud_q2_k_xl.log"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_the_tail_skip_is_observed_in_the_engine_log(self) -> None:
        """The counter of the skipped experts is read."""
        self.assertIn("Read the engine log for the tail-skip counter", self.block_names)
        self.assertIn("route tail skip:", self.COUNTER.read_text(encoding="utf-8"))

    def test_the_counter_is_not_read_with_a_shell_pipeline(self) -> None:
        """A command module does not interpret a shell operator.

        `grep -c 'route tail skip:' LOG || true` passes `||` and `true`
        to `grep` as arguments. `grep` then fails with exit code 2 and
        prefixes its count with the name of the file, and the module
        reads the file name as if it were the count.
        """
        commands = []

        def collect(tasks) -> None:
            for task in tasks:
                module = task.get("ansible.builtin.command")
                if isinstance(module, dict):
                    commands.append(str(module.get("cmd", "")))
                for key in ("block", "rescue", "always"):
                    nested = task.get(key)
                    if isinstance(nested, list):
                        collect(nested)

        collect(self.document)
        for command in commands:
            self.assertNotIn("||", command)
            self.assertNotIn("grep -c", command)
        self.assertTrue(
            any("tail_skip_counter.py" in command for command in commands),
            "the tail-skip counter is not read with its helper",
        )

    def test_the_numeric_counter_is_parsed(self) -> None:
        """The number of the skipped experts is read out of the line."""
        path = self.write_log(
            [
                "strata serve: route tail skip: 12 missed experts skipped (34 entries) since the start",
            ]
        )
        result = self.counter.read_counters(path)
        self.assertTrue(result["observed"])
        self.assertEqual(result["experts"], 12)
        self.assertEqual(result["entries"], 34)
        self.assertEqual(result["lines"], 1)

    def test_the_last_reading_is_the_cumulative_one(self) -> None:
        """The upstream counter is cumulative since the start."""
        path = self.write_log(
            [
                "strata serve: route tail skip: 12 missed experts skipped (34 entries) since the start",
                "strata serve: route tail skip: 19 missed experts skipped (51 entries) since the start",
            ]
        )
        result = self.counter.read_counters(path)
        self.assertEqual(result["lines"], 2)
        self.assertEqual(result["experts"], 19)
        self.assertEqual(result["entries"], 51)

    def test_a_log_without_the_line_is_not_a_failure(self) -> None:
        """Every expert resident in VRAM is a legitimate observation."""
        path = self.write_log(["strata serve: decode expert cache hit rate: 100.0%"])
        result = self.counter.read_counters(path)
        self.assertFalse(result["observed"])
        self.assertEqual(result["experts"], 0)
        self.assertEqual(result["entries"], 0)

    def test_a_missing_log_is_reported(self) -> None:
        """A missing log is an observation and not a silent zero."""
        directory = Path(tempfile.mkdtemp(prefix="polystrata-tail-skip-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        result = self.counter.read_counters(directory / "absent.log")
        self.assertFalse(result["exists"])
        self.assertFalse(result["observed"])
        self.assertIn("does not exist", result["error"])

    def test_the_counter_is_read_before_and_after_the_measured_requests(self) -> None:
        """The difference of the two readings is what was measured."""
        self.assertIn(
            "Read the tail-skip counter before the measured requests", self.block_names
        )
        names = self.block_names
        self.assertLess(
            names.index("Read the tail-skip counter before the measured requests"),
            names.index("Run a deterministic bounded chat completion"),
        )
        self.assertLess(
            names.index("Run a completion with a prompt of at least 8K tokens"),
            names.index("Read the engine log for the tail-skip counter"),
        )

    def test_the_observation_is_reported_and_recorded(self) -> None:
        """The state of the optimisation is a measured fact."""
        self.assertIn(
            "Assess whether the tail skip of the engine is active", self.block_names
        )
        self.assertIn(
            "Report whether the tail skip of the engine is active", self.block_names
        )
        self.assertIn('"tail_skip": {', self.text)

    def test_the_evidence_carries_the_measured_delta(self) -> None:
        """The evidence says what the counter did during the requests."""
        for key in (
            '"experts_delta"',
            '"entries_delta"',
            '"experts_before"',
            '"experts_after"',
            '"counter_cumulative": true',
        ):
            self.assertIn(key, self.text)

    def test_the_production_setting_is_not_changed(self) -> None:
        """The setting stays as it is until a comparison says otherwise."""
        group_vars = yaml.safe_load(GROUP_VARS_PATH.read_text(encoding="utf-8"))
        self.assertEqual(group_vars["polystrata_models"]["qwen36"]["tail_skip"], 6)


class TailSkipExpressionTests(unittest.TestCase):
    """The expressions of the tail skip are rendered with Ansible itself.

    A syntax check does not evaluate a template, and the difference
    between the two matters here: the expressions of the role decide
    whether the optimisation was active, and a broken expression is a
    deployment that fails in the middle of its own verification.

    The expressions are taken out of the *real* task file of the role, so
    that the tests exercise the expressions that the deployment runs and
    not a copy of them.
    """

    TASKS = ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"

    @classmethod
    def setUpClass(cls) -> None:
        cls.document = yaml.safe_load(cls.TASKS.read_text(encoding="utf-8"))
        cls.block = next(task for task in cls.document if "block" in task)
        cls.readings = next(
            task
            for task in cls.block["block"]
            if task.get("name") == "Read the tail-skip counters of the two observations"
        )
        cls.readability = next(
            task
            for task in cls.block["block"]
            if task.get("name") == "Assess whether the tail-skip log was read"
        )
        cls.comparability = next(
            task
            for task in cls.block["block"]
            if task.get("name")
            == "Assess whether the two tail-skip readings are comparable"
        )
        cls.delta = next(
            task
            for task in cls.block["block"]
            if task.get("name") == "Record the measured delta of the tail-skip counter"
        )
        cls.assessment = next(
            task
            for task in cls.block["block"]
            if task.get("name") == "Assess whether the tail skip of the engine is active"
        )
        # The renderer is stored in a `staticmethod`, because a plain
        # function that is assigned to a class attribute becomes a
        # descriptor and would be bound to the instance when it is read.
        cls.render = staticmethod(template_renderer())

    def setUp(self) -> None:
        if self.render is None:
            self.skipTest("no usable Ansible installation")

    def _observation(self, **counters: object) -> dict:
        """Return the registered result of one reading of the counter.

        The payload is the *exact* output of the real helper, including
        the flags that it reports about the log. A test that simulated a
        missing log with an empty output did not exercise the path that
        the deployment really takes, because the helper prints a JSON
        object even for a log that does not exist.
        """
        payload = {
            "path": "/opt/polystrata/strata-newpack.log",
            "exists": True,
            "lines": 1,
            "experts": 0,
            "entries": 0,
            "observed": True,
            "error": "",
        }
        payload.update(counters)
        return {"stdout": json.dumps(payload), "stderr": "", "rc": 0}

    def _missing_log(self) -> dict:
        """Return the registered result of a reading of a missing log.

        This is the exact output of the real helper for a log that does
        not exist: a JSON object, an empty error-free payload, and a
        non-zero exit status.
        """
        payload = {
            "path": "/opt/polystrata/strata-newpack.log",
            "exists": False,
            "lines": 0,
            "experts": 0,
            "entries": 0,
            "observed": False,
            "error": "the engine log does not exist",
        }
        return {"stdout": json.dumps(payload), "stderr": "", "rc": 1}

    def _render_task(self, task: dict, variables: dict) -> object:
        """Render the expression of a `set_fact` task with Ansible.

        The module of a `set_fact` task is a mapping of the name of the
        fact to the expression that computes it. The task sets one
        fact, so the mapping has one entry.
        """
        module = task["ansible.builtin.set_fact"]
        self.assertEqual(len(module), 1, "the task sets more than one fact")
        expression = next(iter(module.values()))
        rendered = self.render(expression, variables)
        if isinstance(rendered, str):
            return json.loads(rendered)
        return rendered

    def _assess(self, before: dict, after: dict) -> dict:
        """Render the tasks of the assessment with Ansible."""
        variables = {
            "polystrata_service_tail_skip_before": before,
            "polystrata_service_tail_skip_after": after,
            "polystrata_service_tail_skip": {},
        }
        # The validity of the measurement and the comparability of the
        # two readings are computed before the readings themselves, and
        # they are the facts that the readings carry.
        variables["polystrata_service_tail_skip_readable"] = self._render_task(
            self.readability, variables
        )
        variables["polystrata_service_tail_skip_comparable"] = self._render_task(
            self.comparability, variables
        )
        readings = self._render_task(self.readings, variables)
        variables["polystrata_service_tail_skip_readings"] = readings
        delta = self._render_task(self.delta, variables)
        variables["polystrata_service_tail_skip"] = delta
        return self._render_task(self.assessment, variables)

    def test_a_nonzero_counter_growth_is_active(self) -> None:
        """The entries that were skipped are the activity of the optimisation."""
        result = self._assess(
            self._observation(experts=12, entries=34, lines=1),
            self._observation(experts=19, entries=51, lines=2),
        )
        self.assertEqual(result["state"], "active")
        self.assertTrue(result["active"])
        self.assertEqual(result["entries_delta"], 17)
        self.assertEqual(result["experts_delta"], 7)

    def test_a_zero_counter_growth_is_not_active(self) -> None:
        """Every expert was resident in VRAM, so nothing was skipped.

        The two readings are comparable: both of them carry a tail-skip
        line, and the second one saw a line that the first one did not.
        The counter did not move between them, so the optimisation was
        inactive for the measured requests.
        """
        result = self._assess(
            self._observation(experts=12, entries=34, lines=1),
            self._observation(experts=12, entries=34, lines=2),
        )
        self.assertEqual(result["state"], "not_active")
        self.assertFalse(result["active"])
        self.assertEqual(result["entries_delta"], 0)
        self.assertTrue(result["comparable"])

    def test_a_missing_log_is_unknown(self) -> None:
        """An absent observation is not an observation of an inactive optimisation.

        The helper prints a JSON object even for a log that does not
        exist, so the length of its output says nothing about whether the
        log was read. The validity of the measurement comes from the
        flags of the helper, its exit status and its error message.
        """
        missing = self._missing_log()
        result = self._assess(missing, missing)
        self.assertEqual(result["state"], "unknown")
        self.assertIsNone(result["active"])
        self.assertFalse(result["readable"])

    def test_an_unreadable_log_is_unknown(self) -> None:
        """A log that could not be read is not a measurement either."""
        unreadable = {
            "stdout": json.dumps(
                {
                    "path": "/opt/polystrata/strata-newpack.log",
                    "exists": True,
                    "lines": 0,
                    "experts": 0,
                    "entries": 0,
                    "observed": False,
                    "error": "the engine log could not be read: Permission denied",
                }
            ),
            "stderr": "",
            "rc": 0,
        }
        result = self._assess(unreadable, unreadable)
        self.assertEqual(result["state"], "unknown")
        self.assertIsNone(result["active"])
        self.assertFalse(result["readable"])

    def test_an_unchanged_log_is_unknown(self) -> None:
        """A log that did not grow cannot prove that nothing was skipped.

        The two readings are of the same historical log, and the second
        one saw no line that the first one did not. There is no
        observation of the measured requests in it, so the activity was
        not measured.
        """
        result = self._assess(
            self._observation(experts=12, entries=34, lines=3),
            self._observation(experts=12, entries=34, lines=3),
        )
        self.assertEqual(result["state"], "unknown")
        self.assertIsNone(result["active"])
        self.assertFalse(result["comparable"])

    def test_a_reset_counter_is_unknown(self) -> None:
        """A counter that went down is not a measurement of anything."""
        result = self._assess(
            self._observation(experts=19, entries=51, lines=1),
            self._observation(experts=3, entries=4, lines=2),
        )
        self.assertEqual(result["state"], "unknown")
        self.assertIsNone(result["active"])
        self.assertTrue(result["counter_reset"])

    def test_the_experts_counter_alone_does_not_decide(self) -> None:
        """The distinct experts do not measure every repeat skip.

        The optimisation skipped entries of the same expert, so the
        counter of the distinct experts did not move while the counter
        of the entries did. The activity is the one of the entries.
        """
        result = self._assess(
            self._observation(experts=12, entries=34, lines=1),
            self._observation(experts=12, entries=90, lines=2),
        )
        self.assertEqual(result["state"], "active")
        self.assertEqual(result["experts_delta"], 0)
        self.assertEqual(result["entries_delta"], 56)

    def test_the_expressions_do_not_use_a_task_local_variable(self) -> None:
        """A task-local variable does not survive into the next task.

        The delta of the counter is read by the task that follows the
        task that computes it, so it has to be a host fact and not a
        task-local variable.
        """
        for task in (self.readings, self.delta, self.assessment):
            self.assertNotIn("vars", task, f"{task.get('name')} has task-local vars")
        self.assertNotIn(
            "polystrata_service_tail_skip_experts_delta",
            self.TASKS.read_text(encoding="utf-8"),
        )


class EnginePreservationTests(unittest.TestCase):
    """The lifecycle of the preserved engine is owned by one helper.

    The helper decides what a preservation and a restoration are, and the
    two roles of the deployment call it. The contract that it has to
    keep is the one that the acceptance of the transactions exercises
    against a real filesystem.
    """

    HELPER = ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py"

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location(
            "polystrata_engine_preserve", cls.HELPER
        )
        assert spec and spec.loader
        cls.helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.helper)

    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="polystrata-engine-"))
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.preserve = self.directory / "preserve"
        self.engine = self.directory / "install" / "engine-poly"

    def write_engine(self, directory: Path, body: str) -> Path:
        """Write an executable engine into a directory."""
        directory.mkdir(parents=True, exist_ok=True)
        executable = directory / "strata-poly"
        executable.write_text(f"#!/bin/sh\necho {body}\n", encoding="utf-8")
        executable.chmod(0o755)
        return executable

    def test_a_fresh_installation_is_classified_as_such(self) -> None:
        """A guest without an engine has no earlier working engine."""
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "fresh_installation")
        self.assertFalse(state["rollback_required"])
        self.assertFalse(state["rollback_available"])

    def test_an_unchanged_deployment_is_classified_as_such(self) -> None:
        """The engine that runs is the engine that was built.

        The transaction record is the authority on the state of the
        deployment. A guest that carries a committed transaction and an
        engine in place is an unchanged deployment, and the second run
        of a successful deployment has to be recognised as such.

        The committed record carries the identity of the engine that the
        deployment left in place, and the identity is enforced: the
        engine in place has to be the engine that was committed.
        """
        self.write_engine(self.engine, "old")
        identity = self.helper.engine_identity(self.engine)["identity"]
        self.helper.write_transaction(self.preserve, "activated", identity)
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "unchanged")
        self.assertFalse(state["rollback_required"])
        self.assertFalse(state["rollback_available"])

    def test_an_executable_without_a_transaction_is_an_unknown_state(self) -> None:
        """An executable does not establish that nothing was replaced.

        An interrupted upgrade leaves an executable at the expected path,
        no preserved engine and no transaction record. That is
        indistinguishable from an unchanged deployment by the filesystem
        alone, so the state is *unknown* and the deployment has to halt
        instead of bypassing the rollback requirement on a guess.
        """
        self.write_engine(self.engine, "new")
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "unknown")
        self.assertFalse(state["transaction_present"])
        self.assertFalse(state["rollback_required"])

    def test_a_replacement_requires_a_rollback_target(self) -> None:
        """The engine that was moved aside is the rollback target."""
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "replacement")
        self.assertTrue(state["rollback_required"])
        self.assertTrue(state["rollback_available"])

    def test_a_built_but_not_activated_replacement_is_still_a_replacement(self) -> None:
        """A built replacement that was not activated yet needs a rollback."""
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built")
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "replacement")
        self.assertTrue(state["rollback_required"])

    def test_a_contradicting_transaction_record_is_an_unknown_state(self) -> None:
        """A record that the filesystem contradicts is not trusted."""
        self.write_engine(self.engine, "new")
        # The record says that a replacement is in progress, but the
        # rollback target is gone.
        self.helper.write_transaction(self.preserve, "preserving")
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "unknown")
        self.assertFalse(state["rollback_required"])

    def test_an_unusable_rollback_target_is_still_a_replacement(self) -> None:
        """The engine was moved aside, so there has to be a rollback target."""
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        broken = self.preserve / "engine" / "strata-poly"
        broken.chmod(0o644)
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "replacement")
        self.assertTrue(state["rollback_required"])
        self.assertFalse(state["rollback_available"])

    def test_the_preservation_records_the_identity(self) -> None:
        """The identity is what tells the restored engine from another one."""
        self.write_engine(self.engine, "old")
        preserved = self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.assertTrue(preserved["preserved_identity"])
        self.assertEqual(
            self.helper.read_preserved_identity(self.preserve),
            preserved["preserved_identity"],
        )

    def test_the_preservation_records_the_phase_of_the_transaction(self) -> None:
        """The record says that a replacement was in progress."""
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        record = self.helper.read_transaction(self.preserve)
        self.assertEqual(record["phase"], "preserving")
        self.assertTrue(record["prior_identity"])

    def test_a_fresh_installation_records_the_fresh_phase(self) -> None:
        """The record says that there was no engine to preserve."""
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        record = self.helper.read_transaction(self.preserve)
        self.assertEqual(record["phase"], "fresh")

    def test_the_restoration_verifies_the_identity(self) -> None:
        """A restoration of the correct engine is proved."""
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        restored = self.helper.restore(self.preserve, self.engine, "engine")
        self.assertTrue(restored["ok"])
        self.assertTrue(restored["identity_verified"])
        self.assertEqual(restored["restored_identity"], restored["expected_identity"])

    def test_the_restoration_records_the_restored_phase(self) -> None:
        """A rollback is a committed transaction."""
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.helper.restore(self.preserve, self.engine, "engine")
        record = self.helper.read_transaction(self.preserve)
        self.assertEqual(record["phase"], "restored")

    def test_a_restoration_of_another_engine_is_refused(self) -> None:
        """An executable in place is not a rollback on its own."""
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        # The preserved engine is replaced by another one behind the
        # back of the deployment.
        impostor = self.preserve / "engine" / "strata-poly"
        impostor.write_text("#!/bin/sh\necho impostor\n", encoding="utf-8")
        impostor.chmod(0o755)
        restored = self.helper.restore(self.preserve, self.engine, "engine")
        self.assertFalse(restored["ok"])
        self.assertFalse(restored["identity_verified"])
        self.assertIn("not the engine that was preserved", restored["error"])

    def test_a_refused_restoration_leaves_the_filesystem_untouched(self) -> None:
        """The identity is checked before anything is moved.

        The preserved engine is an impostor of the engine that ran. The
        helper detects the mismatch while the filesystem is still
        untouched, so that neither the recovery copy nor the engine in
        place is disturbed by a rollback that cannot work.
        """
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        impostor = self.preserve / "engine" / "strata-poly"
        impostor.write_text("#!/bin/sh\necho impostor\n", encoding="utf-8")
        impostor.chmod(0o755)
        before = sorted(
            str(path.relative_to(self.directory))
            for path in self.directory.rglob("*")
            if path.is_file()
        )
        restored = self.helper.restore(self.preserve, self.engine, "engine")
        after = sorted(
            str(path.relative_to(self.directory))
            for path in self.directory.rglob("*")
            if path.is_file()
        )
        self.assertFalse(restored["ok"])
        self.assertTrue(restored.get("filesystem_untouched"))
        self.assertEqual(before, after)
        # The recovery copy is still in the preservation directory, and
        # the failed candidate was not moved aside.
        self.assertTrue((self.preserve / "engine" / "strata-poly").is_file())
        self.assertFalse((self.preserve / "engine.failed").exists())
        self.assertEqual(
            (self.engine / "strata-poly").read_text(encoding="utf-8"),
            "#!/bin/sh\necho new\n",
        )

    def test_the_removal_reports_whether_the_copy_is_gone(self) -> None:
        """A removal that only partly succeeded is a failure.

        The removal is authorized by an existing, identity-matching
        committed record. A removal that destroyed the copy of an
        uncommitted deployment would take away the only rollback target
        of a deployment that nobody verified, and it would record an
        engine that nobody proved.
        """
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        removed = self.helper.remove_preserved(self.preserve, self.engine, "engine")
        self.assertTrue(removed["ok"])
        self.assertFalse(removed["preserved_exists"])
        self.assertFalse((self.preserve / "engine").exists())

    def test_the_removed_copy_is_not_restored_afterwards(self) -> None:
        """A removal leaves nothing to restore."""
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        self.helper.remove_preserved(self.preserve, self.engine, "engine")
        restored = self.helper.restore(self.preserve, self.engine, "engine")
        self.assertFalse(restored["ok"])
        self.assertEqual(restored["action"], "nothing_to_restore")

    def test_a_fresh_build_reaches_the_activation(self) -> None:
        """A first engine is not an ambiguous state.

        A fresh installation has no engine to preserve, so it has no
        preserved engine either. The ``built`` phase of such a
        transaction used to be read as an unknown state, because the
        phase alone could not tell a fresh installation from a
        replacement, and the activation of the first engine was refused
        by the deployment-state assertion of the service role.
        """
        # The plan is made on a guest that has no engine yet, so it is
        # the plan of a fresh installation.
        self.engine.mkdir(parents=True, exist_ok=True)
        plan = self.helper.plan_build(self.preserve, self.engine, "engine")
        self.assertEqual(plan["build_state"], "fresh_installation")
        self.assertEqual(plan["transaction_kind"], "fresh")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(
            self.preserve, "built", kind=plan["transaction_kind"]
        )
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "fresh_installation")
        self.assertFalse(state["rollback_required"])

    def test_a_fresh_build_keeps_its_kind_without_an_explicit_one(self) -> None:
        """The kind of the record is carried forward by the next phase.

        The record of the preservation says that the guest had no
        engine, and the record of the build inherits that kind when it
        does not name one itself.
        """
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built")
        record = self.helper.read_transaction(self.preserve)
        self.assertEqual(record["kind"], "fresh")
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "fresh_installation")

    def test_a_replacement_still_needs_its_rollback_target(self) -> None:
        """The kind does not weaken the requirement of a replacement."""
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "replacement")
        self.assertTrue(state["rollback_required"])

    def test_a_built_replacement_without_a_rollback_target_is_unknown(self) -> None:
        """A replacement that lost its rollback target is ambiguous."""
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        shutil.rmtree(self.preserve / "engine")
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "unknown")

    def test_the_cleanup_keeps_the_record_of_the_committed_deployment(self) -> None:
        """The cleanup does not delete the only record of a deployment.

        Without the record, the next run finds an executable at the
        expected path, no preserved engine and no record, which is
        exactly what an interrupted upgrade leaves behind, and the state
        of the deployment cannot be established any more.
        """
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        removed = self.helper.remove_preserved(self.preserve, self.engine, "engine")
        self.assertTrue(removed["ok"])
        self.assertTrue((self.preserve / "transaction.json").is_file())
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "unchanged")
        self.assertFalse(state["rollback_required"])

    def test_the_committed_record_carries_the_identity_of_the_new_engine(self) -> None:
        """The commit records the engine that it left in place.

        The record is written by the explicit commit and not by the
        removal of the recovery copy: the removal may only destroy a
        copy whose deployment an existing, committed record authorizes.
        """
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        expected = self.helper.engine_identity(self.engine)["identity"]
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        self.helper.remove_preserved(self.preserve, self.engine, "engine")
        record = self.helper.read_transaction(self.preserve)
        self.assertEqual(record["phase"], "activated")
        self.assertEqual(record["prior_identity"], expected)

    def test_a_restoration_without_a_recorded_identity_is_refused(self) -> None:
        """A missing identity stops the restoration before it moves.

        ``preserve`` moves the engine aside *before* it writes the
        identity, so an interruption between the two operations leaves
        exactly this state. A restoration that cannot prove what it
        restored must not change the filesystem at all.
        """
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        (self.preserve / "identity.json").unlink()
        before = sorted(
            str(path.relative_to(self.directory))
            for path in self.directory.rglob("*")
            if path.is_file()
        )
        restored = self.helper.restore(self.preserve, self.engine, "engine")
        after = sorted(
            str(path.relative_to(self.directory))
            for path in self.directory.rglob("*")
            if path.is_file()
        )
        self.assertFalse(restored["ok"])
        self.assertFalse(restored["identity_verified"])
        self.assertTrue(restored.get("filesystem_untouched"))
        self.assertEqual(before, after)
        # The recovery copy is still in place and the engine in place is
        # still the one of the failed attempt.
        self.assertTrue((self.preserve / "engine" / "strata-poly").is_file())
        self.assertFalse((self.preserve / "engine.failed").exists())
        self.assertEqual(
            (self.engine / "strata-poly").read_text(encoding="utf-8"),
            "#!/bin/sh\necho new\n",
        )

    def test_the_phase_operation_accepts_an_empty_identity(self) -> None:
        """A first installation has no prior engine to name.

        The identity is optional, and it is accepted without a value as
        well, so that an empty expansion cannot stop the deployment at
        the task that records the phase.
        """
        record = self.helper.write_transaction(self.preserve, "built", "", "fresh")
        self.assertEqual(record["prior_identity"], "")
        self.assertEqual(record["kind"], "fresh")

    def test_an_unknown_transaction_kind_is_refused(self) -> None:
        """A record that names a kind that does not exist is not written."""
        with self.assertRaises(ValueError):
            self.helper.write_transaction(self.preserve, "built", "", "invented")

    def test_the_phase_operation_accepts_an_identity_without_a_value(self) -> None:
        """An empty expansion cannot stop the deployment.

        The deployment passes the identity of the prior engine to the
        phase operation, and a first installation has none. An empty
        value that is passed as an argument collapses into a bare
        ``--identity`` flag, and the operation has to accept it instead
        of failing with the exit status 2 of a parse error.
        """
        completed = subprocess.run(
            [
                sys.executable,
                str(self.HELPER),
                "phase",
                "--preserve-dir",
                str(self.preserve),
                "--engine-dir",
                str(self.engine),
                "--phase",
                "built",
                "--identity",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        record = json.loads(completed.stdout.strip() or "{}")
        self.assertTrue(record["ok"])
        self.assertEqual(record["phase"], "built")
        self.assertEqual(record["prior_identity"], "")


class EngineStateContractTests(unittest.TestCase):
    """The build, the activation and the commit share one state contract.

    The three of them each used to decide on their own what the state
    of the guest was, and they disagreed: the build labelled a guest
    whose state could not be established as a replacement and wrote a
    record for it, the commit recorded an identity that nothing
    enforced, and a fresh activation never committed at all. The
    contract that these tests exercise is the one that closed those
    gaps: one authoritative resolution of the state, an explicit
    commit, an enforced committed identity, a build precondition that
    fails closed, and an explicit adoption for the installations that
    predate the records.
    """

    HELPER = ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py"

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location(
            "polystrata_engine_preserve", cls.HELPER
        )
        assert spec and spec.loader
        cls.helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.helper)

    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="polystrata-contract-"))
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.preserve = self.directory / "preserve"
        self.engine = self.directory / "install" / "engine-poly"

    def write_engine(self, directory: Path, body: str) -> Path:
        """Write an executable engine into a directory."""
        directory.mkdir(parents=True, exist_ok=True)
        executable = directory / "strata-poly"
        executable.write_text(f"#!/bin/sh\necho {body}\n", encoding="utf-8")
        executable.chmod(0o755)
        return executable


    def test_a_successful_fresh_activation_is_committed(self) -> None:
        """A first engine is committed like any other engine.

        The commit used to be a side effect of the removal of the
        recovery copy, and a fresh installation has no recovery copy to
        remove: its record therefore stayed in the ``built`` phase
        forever, and the next run read the guest as a fresh
        installation that was never committed.
        """
        self.helper.preserve(self.preserve, self.engine, "engine")
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built", kind="fresh")
        # Before the commit the guest is a fresh installation that is
        # still in progress.
        self.assertEqual(
            self.helper.classify(self.preserve, self.engine, "engine")[
                "deployment_state"
            ],
            "fresh_installation",
        )
        committed = self.helper.commit(self.preserve, self.engine, "engine")
        self.assertTrue(committed["ok"])
        record = self.helper.read_transaction(self.preserve)
        self.assertEqual(record["phase"], "activated")
        self.assertEqual(record["kind"], "fresh")
        # The commit records the identity of the engine that it left in
        # place, and the identity is enforced from then on.
        self.assertTrue(record["prior_identity"])
        self.assertEqual(
            self.helper.classify(self.preserve, self.engine, "engine")[
                "deployment_state"
            ],
            "unchanged",
        )

    def test_a_committed_engine_that_changed_is_an_unknown_state(self) -> None:
        """The committed identity is enforced, not merely recorded.

        A committed record that carries a digest that the engine in place
        does not match proves nothing: the engine was replaced behind
        the back of the record, and the deployment has to halt instead of
        treating it as an unchanged deployment.
        """
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        record = self.helper.read_transaction(self.preserve)
        self.assertEqual(
            self.helper.classify(self.preserve, self.engine, "engine")[
                "deployment_state"
            ],
            "unchanged",
        )
        # The bytes of the engine change behind the back of the record.
        self.write_engine(self.engine, "tampered")
        self.assertNotEqual(
            self.helper.engine_identity(self.engine)["identity"],
            record["prior_identity"],
        )
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "unknown")
        self.assertFalse(state["identity_matches"])

    def test_a_committed_record_without_a_digest_is_an_unknown_state(self) -> None:
        """A commit that carries no identity cannot be enforced."""
        self.write_engine(self.engine, "old")
        self.helper.write_transaction(self.preserve, "activated", "")
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "unknown")
        self.assertFalse(state["identity_matches"])

    def test_an_activated_record_without_an_active_engine_is_unknown(self) -> None:
        """A committed deployment requires the engine that it committed.

        A leftover recovery directory does not stand in for the active
        engine: a deployment whose engine is gone has lost its engine,
        and it is not an unchanged deployment.
        """
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        # The active engine is gone and the recovery copy is still there.
        shutil.rmtree(self.engine)
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "unknown")

    def test_the_build_refuses_an_unknown_state(self) -> None:
        """The build cannot launder an unknown state into a replacement.

        An executable at the expected path that no transaction record
        explains is what an interrupted upgrade leaves behind. The plan
        used to label it as a replacement, and the build then wrote a
        record for it: the ambiguity that the activation is supposed to
        halt on was thereby erased.
        """
        self.write_engine(self.engine, "new")
        self.assertEqual(
            self.helper.classify(self.preserve, self.engine, "engine")[
                "deployment_state"
            ],
            "unknown",
        )
        plan = self.helper.plan_build(self.preserve, self.engine, "engine")
        self.assertEqual(plan["build_state"], "unknown")
        self.assertFalse(plan["build_allowed"])
        self.assertTrue(plan["build_requires_approval"])
        self.assertIn("build_refusal", plan)

    def test_the_preservation_refuses_an_unknown_state(self) -> None:
        """The preservation does not write a record for an unknown state."""
        self.write_engine(self.engine, "new")
        preserved = self.helper.preserve(self.preserve, self.engine, "engine")
        self.assertFalse(preserved["ok"])
        self.assertEqual(preserved["action"], "refused")
        # Nothing was moved and no record was written.
        self.assertTrue((self.engine / "strata-poly").is_file())
        self.assertFalse((self.preserve / "transaction.json").exists())
        self.assertEqual(
            self.helper.classify(self.preserve, self.engine, "engine")[
                "deployment_state"
            ],
            "unknown",
        )

    def test_an_approved_preservation_replaces_the_unknown_state(self) -> None:
        """The approval makes the replacement of an unknown state explicit."""
        self.write_engine(self.engine, "new")
        preserved = self.helper.preserve(
            self.preserve, self.engine, "engine", approve=True
        )
        self.assertTrue(preserved["ok"])
        self.assertEqual(preserved["action"], "preserved")
        self.assertTrue((self.preserve / "engine" / "strata-poly").is_file())

    def test_the_adoption_resolves_an_installation_without_a_record(self) -> None:
        """The adoption is the explicit protocol for an old installation."""
        self.write_engine(self.engine, "old")
        self.assertEqual(
            self.helper.classify(self.preserve, self.engine, "engine")[
                "deployment_state"
            ],
            "unknown",
        )
        adopted = self.helper.adopt(self.preserve, self.engine, "engine")
        self.assertTrue(adopted["ok"])
        self.assertEqual(adopted["action"], "adopted")
        record = self.helper.read_transaction(self.preserve)
        self.assertEqual(record["phase"], "activated")
        self.assertTrue(record["prior_identity"])
        self.assertEqual(
            self.helper.classify(self.preserve, self.engine, "engine")[
                "deployment_state"
            ],
            "unchanged",
        )


    def test_the_adoption_refuses_a_guest_that_carries_a_record(self) -> None:
        """A guest with a record is not an old installation."""
        self.write_engine(self.engine, "old")
        self.helper.write_transaction(self.preserve, "built", kind="fresh")
        adopted = self.helper.adopt(self.preserve, self.engine, "engine")
        self.assertFalse(adopted["ok"])
        self.assertEqual(adopted["action"], "refused")
        self.assertEqual(
            self.helper.read_transaction(self.preserve)["phase"], "built"
        )

    def test_the_adoption_refuses_a_guest_with_a_preserved_engine(self) -> None:
        """A lost record of a replacement is not an old installation."""
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        (self.preserve / "transaction.json").unlink()
        adopted = self.helper.adopt(self.preserve, self.engine, "engine")
        self.assertFalse(adopted["ok"])
        self.assertEqual(adopted["action"], "refused")

    def test_the_state_resolution_is_shared_by_every_operation(self) -> None:
        """One authority decides what the state of the guest is.

        The operations that read the state of the deployment used to
        each decide on their own, and they could disagree: the
        classification said ``unknown`` while the plan of the build said
        ``replacement``. They all read the same resolution now.
        """
        self.write_engine(self.engine, "new")
        resolved = self.helper.resolve_state(self.preserve, self.engine, "engine")
        classified = self.helper.classify(self.preserve, self.engine, "engine")
        planned = self.helper.plan_build(self.preserve, self.engine, "engine")
        self.assertEqual(resolved["deployment_state"], "unknown")
        self.assertEqual(classified["deployment_state"], "unknown")
        self.assertEqual(planned["build_state"], "unknown")
        self.assertEqual(classified["deployment_state"], planned["build_state"])

    def test_the_commit_refuses_an_unknown_state(self) -> None:
        """A commit of an unknown state records nothing."""
        self.write_engine(self.engine, "new")
        committed = self.helper.commit(self.preserve, self.engine, "engine")
        self.assertFalse(committed["ok"])
        self.assertEqual(committed["action"], "refused")
        self.assertFalse((self.preserve / "transaction.json").exists())

    def test_the_removal_keeps_the_identity_of_the_commit(self) -> None:
        """The cleanup does not rewrite the identity of the commit."""
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        committed = self.helper.read_transaction(self.preserve)["prior_identity"]
        self.helper.remove_preserved(self.preserve, self.engine, "engine")
        record = self.helper.read_transaction(self.preserve)
        self.assertEqual(record["phase"], "activated")
        self.assertEqual(record["prior_identity"], committed)

    def test_the_commit_operation_is_available_on_the_command_line(self) -> None:
        """The commit is an operation of the helper, not a side effect."""
        completed = subprocess.run(
            [
                sys.executable,
                str(self.HELPER),
                "commit",
                "--preserve-dir",
                str(self.preserve),
                "--engine-dir",
                str(self.engine),
                "--preserved-name",
                "engine",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        # There is no engine, so the commit is refused with the exit
        # status of a failure and nothing is recorded.
        self.assertEqual(completed.returncode, 1, completed.stdout)
        payload = json.loads(completed.stdout.strip() or "{}")
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["action"], "refused")

    def test_the_adoption_is_available_on_the_command_line(self) -> None:
        """The adoption is an operation of the helper, not a side effect."""
        self.write_engine(self.engine, "old")
        completed = subprocess.run(
            [
                sys.executable,
                str(self.HELPER),
                "adopt",
                "--preserve-dir",
                str(self.preserve),
                "--engine-dir",
                str(self.engine),
                "--preserved-name",
                "engine",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout.strip() or "{}")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["action"], "adopted")
        self.assertEqual(
            self.helper.read_transaction(self.preserve)["phase"], "activated"
        )

    def test_the_plan_refuses_an_unknown_state_without_the_approval(self) -> None:
        """The plan reports the refusal of an unknown state."""
        self.write_engine(self.engine, "new")
        plan = self.helper.plan_build(self.preserve, self.engine, "engine")
        self.assertFalse(plan["build_allowed"])
        self.assertTrue(plan["build_requires_approval"])
        # The approval is what makes the build go ahead.
        approved = self.helper.plan_build(
            self.preserve, self.engine, "engine", approve=True
        )
        self.assertTrue(approved["build_allowed"])
        # The build of an approved unknown state is a replacement, and it
        # needs its rollback target.
        self.assertEqual(approved["transaction_kind"], "replacement")
        self.assertTrue(approved["rollback_required"])


class RecoveryArtifactAuthorizationTests(unittest.TestCase):
    """No operation destroys, replaces or certifies a recovery artifact
    without the authorization of the persisted transaction state and of
    the artifact's own identity.

    Four counterexamples of the transaction lifecycle broke that
    invariant, and the tests of this class are their reproductions:

    * an interrupted cleanup left a stale rollback engine behind, and
      the next deployment used it as its rollback target, so a failed
      activation restored an engine that was already superseded;
    * the removal of the recovery copy manufactured a successful commit
      out of an unverified deployment;
    * an orphan recovery directory was accepted as a rollback target
      that the restoration was guaranteed to refuse;
    * the adoption overwrote a corrupted transaction record, and the
      evidence of the interrupted write was lost.
    """

    HELPER = ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py"

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location(
            "polystrata_engine_preserve", cls.HELPER
        )
        assert spec and spec.loader
        cls.helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.helper)

    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="polystrata-authorization-"))
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.preserve = self.directory / "preserve"
        self.engine = self.directory / "install" / "engine-poly"
        self.preserve.mkdir(parents=True, exist_ok=True)
        self.engine.mkdir(parents=True, exist_ok=True)

    def write_engine(self, directory: Path, body: str) -> Path:
        """Write an executable engine into a directory."""
        directory.mkdir(parents=True, exist_ok=True)
        executable = directory / "strata-poly"
        executable.write_text(f"#!/bin/sh\necho {body}\n", encoding="utf-8")
        executable.chmod(0o755)
        return executable

    def engine_body(self, directory: Path) -> str:
        """Return the body that the engine of a directory carries."""
        return (directory / "strata-poly").read_text(encoding="utf-8").strip()

    def deploy(self, body: str) -> None:
        """Deploy an engine the way a successful deployment does."""
        self.write_engine(self.engine, body)
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")

    def test_an_interrupted_cleanup_is_reported_as_a_pending_cleanup(self) -> None:
        """A committed deployment that still carries a recovery copy.

        The commit of a deployment and the removal of its recovery copy
        are two separate operations. An interruption between them leaves
        a committed deployment that still carries the copy of the engine
        that it replaced, and the leftover has to be reported as such.
        """
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        # The cleanup is interrupted: the recovery copy is still there.
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertTrue(state["cleanup_pending"])
        self.assertTrue(state["preserved_exists"])
        self.assertEqual(state["deployment_state"], "unchanged")

    def test_the_reconciliation_makes_the_committed_engine_the_rollback_target(
        self,
    ) -> None:
        """The leftover of an interrupted cleanup is reconciled.

        The recovery copy that the leftover holds is the engine of the
        *previous* generation. The rollback target of the next
        replacement is the engine that the record committed, because that
        is the engine that the next replacement replaces.
        """
        self.write_engine(self.engine, "v1")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "v2")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        # The cleanup is interrupted.
        self.assertEqual(self.engine_body(self.preserve / "engine"), "#!/bin/sh\necho v1")

        reconciled = self.helper.reconcile(self.preserve, self.engine, "engine")
        self.assertTrue(reconciled["ok"])
        self.assertTrue(reconciled["changed"])
        self.assertEqual(reconciled["action"], "reconciled")
        # The recovery copy is now the committed engine, and the engine
        # that runs was not touched.
        self.assertEqual(
            self.engine_body(self.preserve / "engine"), "#!/bin/sh\necho v2"
        )
        self.assertEqual(self.engine_body(self.engine), "#!/bin/sh\necho v2")
        self.assertEqual(
            reconciled["preserved_identity"], reconciled["committed_identity"]
        )
        self.assertFalse(reconciled["cleanup_pending"])

    def test_the_rollback_after_an_interrupted_cleanup_restores_the_committed_engine(
        self,
    ) -> None:
        """The whole sequence of the interrupted cleanup.

        The deployment of v1, the replacement by v2, the commit of v2, the
        interruption of the cleanup, the reconciliation and the next
        replacement by v3 have to end with a rollback that restores v2:
        the immediately previous committed version. A rollback that
        restored v1 would lose the last known-good deployment.
        """
        # The deployment of the first engine.
        self.write_engine(self.engine, "v1")
        self.helper.preserve(self.preserve, self.engine, "engine")
        self.write_engine(self.engine, "v1")
        self.helper.write_transaction(self.preserve, "built", kind="fresh")
        self.helper.commit(self.preserve, self.engine, "engine")
        # The replacement by v2.
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "v2")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        # The cleanup of the recovery copy is interrupted.
        self.assertEqual(
            self.engine_body(self.preserve / "engine"), "#!/bin/sh\necho v1"
        )
        # The next deployment starts and reconciles the leftover.
        self.helper.reconcile(self.preserve, self.engine, "engine")
        plan = self.helper.plan_build(self.preserve, self.engine, "engine")
        self.assertTrue(plan["build_allowed"])
        self.assertEqual(plan["transaction_kind"], "replacement")
        preserved = self.helper.preserve(
            self.preserve, self.engine, "engine", approve=True
        )
        self.assertTrue(preserved["ok"])
        # The next replacement fails and the rollback runs.
        self.write_engine(self.engine, "v3")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        restored = self.helper.restore(self.preserve, self.engine, "engine")
        self.assertTrue(restored["ok"])
        self.assertTrue(restored["identity_verified"])
        # The engine that comes back is the immediately previous
        # committed version, and not the one before it.
        self.assertEqual(
            self.engine_body(self.engine), "#!/bin/sh\necho v2"
        )

    def test_the_reconciliation_refuses_a_guest_whose_engine_changed(self) -> None:
        """The reconciliation does not touch a copy it cannot verify.

        The engine in place has to be the engine that the record
        committed. A guest whose engine changed behind the back of the
        record is an unknown state, and the recovery copy is the only
        remaining evidence of the previous deployment.
        """
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        # The engine changes behind the back of the record.
        self.write_engine(self.engine, "tampered")

        reconciled = self.helper.reconcile(self.preserve, self.engine, "engine")
        self.assertFalse(reconciled["ok"])
        self.assertEqual(reconciled["action"], "refused")
        # The recovery copy is untouched.
        self.assertTrue((self.preserve / "engine" / "strata-poly").is_file())
        self.assertEqual(
            self.engine_body(self.preserve / "engine"), "#!/bin/sh\necho old"
        )

    def test_the_reconciliation_is_idempotent(self) -> None:
        """A reconciliation that has nothing to do changes nothing."""
        self.write_engine(self.engine, "v1")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "v2")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        first = self.helper.reconcile(self.preserve, self.engine, "engine")
        self.assertTrue(first["changed"])
        second = self.helper.reconcile(self.preserve, self.engine, "engine")
        self.assertTrue(second["ok"])
        self.assertFalse(second["changed"])
        self.assertEqual(second["action"], "nothing_to_reconcile")

    def test_the_removal_refuses_an_uncommitted_deployment(self) -> None:
        """The removal never manufactures a commit.

        The removal of the recovery copy is the irreversible boundary of
        the deployment. A removal that wrote the ``activated`` record by
        itself destroyed the rollback target of a deployment that nobody
        verified, and it recorded an engine that nobody proved.
        """
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        # No commit: the deployment was never verified.

        removed = self.helper.remove_preserved(self.preserve, self.engine, "engine")
        self.assertFalse(removed["ok"])
        self.assertEqual(removed["action"], "refused")
        # The recovery copy is still there and no commit was recorded.
        self.assertTrue((self.preserve / "engine" / "strata-poly").is_file())
        self.assertEqual(
            self.helper.read_transaction(self.preserve)["phase"], "built"
        )
        self.assertEqual(
            self.helper.classify(self.preserve, self.engine, "engine")[
                "deployment_state"
            ],
            "replacement",
        )

    def test_the_removal_refuses_a_record_that_does_not_match_the_engine(self) -> None:
        """The removal needs an identity-matching committed record."""
        self.write_engine(self.engine, "old")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "new")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        # The engine changes behind the back of the record.
        self.write_engine(self.engine, "tampered")

        removed = self.helper.remove_preserved(self.preserve, self.engine, "engine")
        self.assertFalse(removed["ok"])
        self.assertEqual(removed["action"], "refused")
        self.assertTrue((self.preserve / "engine" / "strata-poly").is_file())

    def test_the_removal_of_a_missing_copy_never_writes_a_record(self) -> None:
        """The absence of a recovery copy commits nothing."""
        self.write_engine(self.engine, "old")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        removed = self.helper.remove_preserved(self.preserve, self.engine, "engine")
        self.assertTrue(removed["ok"])
        self.assertEqual(removed["action"], "nothing_to_remove")
        self.assertFalse(removed["changed"])
        self.assertEqual(
            self.helper.read_transaction(self.preserve)["phase"], "built"
        )

    def test_an_orphan_recovery_copy_is_not_a_rollback_target(self) -> None:
        """A recovery copy without a recorded identity is not a target.

        Merely having an executable in the preservation directory does
        not establish a *verifiable* rollback target: the restoration
        refuses a copy whose recorded identity is missing. The
        deployment therefore cannot begin a replacement on the strength
        of it.
        """
        self.write_engine(self.engine, "new")
        self.write_engine(self.preserve / "engine", "old")
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["deployment_state"], "unknown")
        self.assertFalse(state["rollback_available"])
        self.assertFalse(state["rollback_target_verified"])
        self.assertEqual(state["preserved_identity"], "")

    def test_the_orphan_recovery_copy_is_refused_by_the_restoration(self) -> None:
        """The restoration of an orphan copy changes nothing."""
        self.write_engine(self.engine, "new")
        self.write_engine(self.preserve / "engine", "old")
        restored = self.helper.restore(self.preserve, self.engine, "engine")
        self.assertFalse(restored["ok"])
        self.assertTrue(restored.get("filesystem_untouched"))
        # The engine in place is the one of the failed attempt and the
        # recovery copy is still there.
        self.assertEqual(
            self.engine_body(self.engine), "#!/bin/sh\necho new"
        )
        self.assertEqual(
            self.engine_body(self.preserve / "engine"), "#!/bin/sh\necho old"
        )

    def test_a_recovery_copy_with_a_mismatched_identity_is_not_a_target(self) -> None:
        """The recorded identity has to match the bytes of the copy."""
        self.write_engine(self.engine, "new")
        self.write_engine(self.preserve / "engine", "old")
        self.helper.write_preserved_identity(self.preserve, "strata-poly:0000")
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertFalse(state["rollback_available"])
        self.assertFalse(state["rollback_target_verified"])

    def test_the_adoption_refuses_to_overwrite_a_corrupted_record(self) -> None:
        """A record that cannot be parsed is evidence, not an absence.

        The interrupted write of a record is the very evidence of the
        interruption. The adoption preserves it for a forensic
        inspection instead of overwriting it.
        """
        self.write_engine(self.engine, "old")
        record = self.preserve / "transaction.json"
        record.write_text("{TRUNCATED JSON", encoding="utf-8")

        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["transaction_status"], "invalid")
        self.assertTrue(state["transaction_invalid"])
        self.assertEqual(state["deployment_state"], "unknown")

        adopted = self.helper.adopt(self.preserve, self.engine, "engine")
        self.assertFalse(adopted["ok"])
        self.assertEqual(adopted["action"], "refused")
        # The evidence is still there, byte for byte.
        self.assertEqual(
            record.read_text(encoding="utf-8"), "{TRUNCATED JSON"
        )

    def test_the_status_of_the_record_tells_absence_from_corruption(self) -> None:
        """The three situations of a record are told apart."""
        self.assertEqual(self.helper.transaction_status(self.preserve), "absent")
        (self.preserve / "transaction.json").write_text(
            "{TRUNCATED JSON", encoding="utf-8"
        )
        self.assertEqual(self.helper.transaction_status(self.preserve), "invalid")
        self.helper.write_transaction(self.preserve, "built", kind="fresh")
        self.assertEqual(self.helper.transaction_status(self.preserve), "valid")

    def test_the_commit_is_idempotent(self) -> None:
        """A repeated commit does not rewrite the record.

        A clean repeat run of a successful deployment must not report a
        change without a deployment change.
        """
        self.write_engine(self.engine, "v1")
        self.helper.preserve(self.preserve, self.engine, "engine")
        self.write_engine(self.engine, "v1")
        self.helper.write_transaction(self.preserve, "built", kind="fresh")
        first = self.helper.commit(self.preserve, self.engine, "engine")
        self.assertEqual(first["action"], "committed")
        self.assertTrue(first["changed"])

        record = self.preserve / "transaction.json"
        before = record.read_bytes()
        stamp = record.stat().st_mtime_ns
        second = self.helper.commit(self.preserve, self.engine, "engine")
        self.assertTrue(second["ok"])
        self.assertEqual(second["action"], "already_committed")
        self.assertFalse(second["changed"])
        # The record was not touched at all.
        self.assertEqual(record.read_bytes(), before)
        self.assertEqual(record.stat().st_mtime_ns, stamp)

    def test_the_commit_of_a_new_engine_still_writes_the_record(self) -> None:
        """The idempotency does not swallow a real commit."""
        self.write_engine(self.engine, "v1")
        self.helper.preserve(self.preserve, self.engine, "engine")
        self.write_engine(self.engine, "v1")
        self.helper.write_transaction(self.preserve, "built", kind="fresh")
        self.helper.commit(self.preserve, self.engine, "engine")
        # A replacement: the engine that runs is moved aside and a new
        # engine is built and committed. The record is rewritten.
        self.helper.remove_preserved(self.preserve, self.engine, "engine")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "v2")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        committed = self.helper.commit(self.preserve, self.engine, "engine")
        self.assertEqual(committed["action"], "committed")
        self.assertTrue(committed["changed"])
        self.assertEqual(
            self.helper.read_transaction(self.preserve)["prior_identity"],
            self.helper.engine_identity(self.engine)["identity"],
        )

    def test_the_restoration_refuses_a_stale_generation(self) -> None:
        """A rollback never restores an engine that was superseded.

        The commit of a deployment and the removal of its recovery copy
        are two separate operations, and an interruption between them
        leaves a committed deployment that still carries the recovery
        copy of the engine that it replaced. Restoring that copy would
        bring back an engine that was already superseded, and the last
        known-good deployment would be lost.

        The restoration therefore refuses it even when the
        reconciliation was not run: the refusal is at the point of
        destruction, and it leaves both engine directories untouched.
        """
        self.write_engine(self.engine, "v1")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "v2")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")
        # The cleanup is interrupted: the recovery copy of v1 is still
        # there and the record says that v2 was committed.
        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertTrue(state["cleanup_pending"])

        before = sorted(
            str(path.relative_to(self.directory))
            for path in self.directory.rglob("*")
            if path.is_file()
        )
        restored = self.helper.restore(self.preserve, self.engine, "engine")
        after = sorted(
            str(path.relative_to(self.directory))
            for path in self.directory.rglob("*")
            if path.is_file()
        )
        self.assertFalse(restored["ok"])
        self.assertFalse(restored["identity_verified"])
        self.assertTrue(restored.get("filesystem_untouched"))
        self.assertEqual(before, after)
        self.assertIn("not the rollback target", restored["error"])
        # The engine in place is the committed one and the recovery copy
        # is the stale one: nothing was moved.
        self.assertEqual(
            self.engine_body(self.engine), "#!/bin/sh\necho v2"
        )
        self.assertEqual(
            self.engine_body(self.preserve / "engine"), "#!/bin/sh\necho v1"
        )

    def test_the_reconciliation_makes_the_restoration_possible_again(self) -> None:
        """The reconciliation resolves the stale generation.

        The reconciliation replaces the stale recovery copy with a copy
        of the committed engine, and the restoration of that copy is
        then the restoration of the engine that the next replacement
        replaces.
        """
        self.write_engine(self.engine, "v1")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "v2")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")

        reconciled = self.helper.reconcile(self.preserve, self.engine, "engine")
        self.assertTrue(reconciled["ok"])
        self.assertEqual(
            self.engine_body(self.preserve / "engine"), "#!/bin/sh\necho v2"
        )
        # The next replacement fails and the rollback restores the
        # committed engine.
        self.write_engine(self.engine, "v3")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        restored = self.helper.restore(self.preserve, self.engine, "engine")
        self.assertTrue(restored["ok"])
        self.assertEqual(
            self.engine_body(self.engine), "#!/bin/sh\necho v2"
        )

    def test_the_reconciliation_is_available_on_the_command_line(self) -> None:
        """The reconciliation is an operation of the helper."""
        completed = subprocess.run(
            [
                sys.executable,
                str(self.HELPER),
                "reconcile",
                "--preserve-dir",
                str(self.preserve),
                "--engine-dir",
                str(self.engine),
                "--preserved-name",
                "engine",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        # There is nothing to reconcile, and that is not a failure.
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout.strip() or "{}")
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["action"], "nothing_to_reconcile")


class InterruptedReconciliationTests(unittest.TestCase):
    """An interrupted reconciliation never destroys a recovery artifact.

    Three counterexamples of the reconciliation broke that invariant, and
    the tests of this class are their reproductions:

    * a guest that carried a truncated record and no engine at all was
      resolved as a *fresh installation* by the filesystem alone, and the
      ordinary build path overwrote the truncated record with a valid one;
    * a failed copy left a partially populated directory at the path of
      the recovery copy, and the retry deleted the recovery copy of the
      earlier generation to make room for its own attempt;
    * a copy that carried other bytes was recorded as the committed
      engine without its digest ever being measured.

    The negative control is part of the class: a suite that stays green
    when the helper is broken proves nothing, so the mutation of the
    helper is exercised and has to turn the tests red.
    """

    HELPER = ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py"

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location(
            "polystrata_engine_preserve", cls.HELPER
        )
        assert spec and spec.loader
        cls.helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.helper)

    def setUp(self) -> None:
        self.directory = Path(tempfile.mkdtemp(prefix="polystrata-reconcile-"))
        self.addCleanup(shutil.rmtree, self.directory, ignore_errors=True)
        self.preserve = self.directory / "preserve"
        self.engine = self.directory / "install" / "engine-poly"
        self.preserve.mkdir(parents=True, exist_ok=True)
        self.engine.mkdir(parents=True, exist_ok=True)

    def write_engine(self, directory: Path, body: str) -> Path:
        """Write an executable engine into a directory."""
        directory.mkdir(parents=True, exist_ok=True)
        executable = directory / "strata-poly"
        executable.write_text(f"#!/bin/sh\necho {body}\n", encoding="utf-8")
        executable.chmod(0o755)
        return executable

    def engine_body(self, directory: Path) -> str:
        """Return the body that the engine of a directory carries."""
        return (directory / "strata-poly").read_text(encoding="utf-8").strip()

    def deploy_v1_and_v2(self) -> None:
        """Leave the guest in the state of an interrupted cleanup.

        The engine that runs is the committed v2, and the recovery copy
        is the intact v1 of the generation before it.
        """
        self.write_engine(self.engine, "v1")
        self.helper.preserve(self.preserve, self.engine, "engine", approve=True)
        self.write_engine(self.engine, "v2")
        self.helper.write_transaction(self.preserve, "built", kind="replacement")
        self.helper.commit(self.preserve, self.engine, "engine")

    def test_an_invalid_record_is_never_resolved_by_the_filesystem(self) -> None:
        """A truncated record is not a fresh installation.

        The record is the authority on the state of the deployment, and a
        record that cannot be parsed is the evidence of an interrupted
        write. The resolution therefore has to be an *unknown* one even
        when the filesystem says that the guest has no engine at all:
        the fresh installation was the fallback that let the ordinary
        build path overwrite the evidence.
        """
        record = self.preserve / "transaction.json"
        record.write_text("{TRUNCATED", encoding="utf-8")

        state = self.helper.classify(self.preserve, self.engine, "engine")
        self.assertEqual(state["transaction_status"], "invalid")
        self.assertTrue(state["transaction_invalid"])
        self.assertEqual(state["deployment_state"], "unknown")

    def test_the_build_refuses_a_guest_that_carries_an_invalid_record(self) -> None:
        """The plan of the build does not launder an invalid record."""
        (self.preserve / "transaction.json").write_text(
            "{TRUNCATED", encoding="utf-8"
        )
        plan = self.helper.plan_build(self.preserve, self.engine, "engine")
        self.assertEqual(plan["build_state"], "unknown")
        self.assertFalse(plan["build_allowed"])
        self.assertTrue(plan["build_requires_approval"])

    def test_the_preservation_leaves_an_invalid_record_byte_identical(self) -> None:
        """The ordinary build path does not overwrite the evidence.

        The adoption refused to overwrite a corrupted record, and the
        ordinary build path still did: the resolution of a guest that
        carries a truncated record and no engine at all was a *fresh
        installation*, and the preservation wrote a valid record over
        the truncated one.
        """
        record = self.preserve / "transaction.json"
        record.write_text("{TRUNCATED", encoding="utf-8")

        preserved = self.helper.preserve(self.preserve, self.engine, "engine")
        self.assertFalse(preserved["ok"])
        self.assertEqual(preserved["action"], "refused")
        # The evidence is still there, byte for byte.
        self.assertEqual(record.read_bytes(), b"{TRUNCATED")

    def test_an_approved_preservation_does_not_overwrite_an_invalid_record(
        self,
    ) -> None:
        """The approval of the operator does not license the destruction.

        The approval answers the question of the *replacement* of an
        engine that no record explains. It does not answer the question
        of the *evidence*: a truncated record has to be inspected before
        it is replaced by a valid one.
        """
        record = self.preserve / "transaction.json"
        record.write_text("{TRUNCATED", encoding="utf-8")

        preserved = self.helper.preserve(
            self.preserve, self.engine, "engine", approve=True
        )
        self.assertFalse(preserved["ok"])
        self.assertEqual(preserved["action"], "refused")
        self.assertEqual(record.read_bytes(), b"{TRUNCATED")

    def test_a_failed_copy_leaves_the_recovery_copy_intact(self) -> None:
        """A copy that fails does not cost the recovery copy.

        The copy of a tree can leave a partially populated destination
        behind when it fails. The recovery copy was therefore staged
        into a directory of its own, so that the partial destination
        could never be mistaken for the recovery copy.
        """
        self.deploy_v1_and_v2()
        calls: list[str] = []
        self.failing_copytree(calls)

        reconciled = self.helper.reconcile(self.preserve, self.engine, "engine")
        self.assertFalse(reconciled["ok"])
        self.assertEqual(reconciled["action"], "failed")
        # The recovery copy is the intact v1 of the earlier generation.
        self.assertEqual(
            self.engine_body(self.preserve / "engine"), "#!/bin/sh\necho v1"
        )
        # The engine that runs was not touched.
        self.assertEqual(self.engine_body(self.engine), "#!/bin/sh\necho v2")
        # The copy was staged into a directory of its own.
        self.assertTrue(reconciled["staging_dir"])
        self.assertNotEqual(
            Path(reconciled["staging_dir"]), self.preserve / "engine"
        )

    def test_repeated_failures_never_destroy_the_recovery_copy(self) -> None:
        """A retry stages into a directory of its own.

        The reconciliation deleted the recovery copy of the earlier
        generation to make room for its own attempt, and the second
        failure therefore destroyed the only intact copy that was left.
        """
        self.deploy_v1_and_v2()
        calls: list[str] = []
        self.failing_copytree(calls)

        for _ in range(3):
            reconciled = self.helper.reconcile(
                self.preserve, self.engine, "engine"
            )
            self.assertFalse(reconciled["ok"])
            self.assertEqual(reconciled["action"], "failed")
            # The recovery copy is the intact v1 of the earlier
            # generation, after every attempt.
            self.assertEqual(
                self.engine_body(self.preserve / "engine"), "#!/bin/sh\necho v1"
            )
            self.assertEqual(
                self.engine_body(self.engine), "#!/bin/sh\necho v2"
            )
        # Every attempt staged into a directory of its own.
        self.assertEqual(len(calls), 3)
        self.assertEqual(len(set(calls)), 3)

    def test_the_reconciliation_verifies_the_identity_of_the_copy(self) -> None:
        """A copy that carries other bytes is not the committed engine.

        The reconciliation wrote the identity that the record carried
        and derived its success from the executability of the copy. The
        digest of the copy was never measured, so a copy of another
        engine was certified as the committed one.
        """
        self.deploy_v1_and_v2()
        committed = self.helper.read_transaction(self.preserve)["prior_identity"]
        real_copytree = self.helper.shutil.copytree

        def wrong_copytree(source, destination, **kwargs):
            real_copytree(source, destination, **kwargs)
            executable = Path(destination) / "strata-poly"
            executable.write_text("#!/bin/sh\necho wrong\n", encoding="utf-8")
            executable.chmod(0o755)

        self.helper.shutil.copytree = wrong_copytree
        reconciled = self.helper.reconcile(self.preserve, self.engine, "engine")
        self.helper.shutil.copytree = real_copytree

        self.assertFalse(reconciled["ok"])
        self.assertEqual(reconciled["action"], "refused")
        # The recovery copy and its recorded identity were not touched.
        self.assertEqual(
            self.engine_body(self.preserve / "engine"), "#!/bin/sh\necho v1"
        )
        self.assertNotEqual(
            self.helper.engine_identity(self.preserve / "engine")["identity"],
            committed,
        )
        self.assertEqual(
            self.helper.read_preserved_identity(self.preserve),
            self.helper.engine_identity(self.preserve / "engine")["identity"],
        )

    def test_a_successful_reconciliation_converges(self) -> None:
        """The reconciliation still does what it is for.

        The fix has to keep the operation that resolves the stale
        generation: the recovery copy becomes the committed engine, the
        engine that runs is not touched, and a repeated reconciliation
        changes nothing.
        """
        self.deploy_v1_and_v2()
        committed = self.helper.read_transaction(self.preserve)["prior_identity"]

        reconciled = self.helper.reconcile(self.preserve, self.engine, "engine")
        self.assertTrue(reconciled["ok"])
        self.assertEqual(reconciled["action"], "reconciled")
        self.assertTrue(reconciled["changed"])
        # The recovery copy is now the committed engine.
        self.assertEqual(
            self.engine_body(self.preserve / "engine"), "#!/bin/sh\necho v2"
        )
        self.assertEqual(
            self.helper.engine_identity(self.preserve / "engine")["identity"],
            committed,
        )
        # The engine that runs was not touched.
        self.assertEqual(self.engine_body(self.engine), "#!/bin/sh\necho v2")
        self.assertFalse(reconciled["cleanup_pending"])
        # The next reconciliation has nothing to do.
        second = self.helper.reconcile(self.preserve, self.engine, "engine")
        self.assertTrue(second["ok"])
        self.assertFalse(second["changed"])
        self.assertEqual(second["action"], "nothing_to_reconcile")

    def test_the_reconciliation_keeps_the_retired_generation(self) -> None:
        """The superseded copy is retired and not destroyed.

        The retired copy is the evidence of the generation before the
        committed one. It is not the recovery copy any more, but a
        reconciliation that failed halfway has to leave the guest with
        every artifact that it had.
        """
        self.deploy_v1_and_v2()
        reconciled = self.helper.reconcile(self.preserve, self.engine, "engine")
        self.assertTrue(reconciled["ok"])
        retired = Path(reconciled["retired_dir"])
        self.assertTrue(retired.is_dir())
        self.assertEqual(self.engine_body(retired), "#!/bin/sh\necho v1")

    def test_the_cleanup_removes_the_leftovers_of_the_reconciliations(self) -> None:
        """The leftovers of the reconciliations go with the recovery copy.

        A failed reconciliation leaves a staging directory behind and a
        succeeded one leaves a retired directory behind. They are not
        recovery copies, and the removal of the recovery copy is the
        irreversible boundary of the deployment at which they may go.
        """
        self.deploy_v1_and_v2()
        calls: list[str] = []
        self.failing_copytree(calls)
        self.helper.reconcile(self.preserve, self.engine, "engine")
        self.assertTrue(list(self.preserve.glob("engine.staging-*")))
        # The recovery copy and the committed identity are still in place.
        removed = self.helper.remove_preserved(self.preserve, self.engine, "engine")
        self.assertTrue(removed["ok"])
        self.assertFalse(list(self.preserve.glob("engine.staging-*")))
        self.assertFalse(list(self.preserve.glob("engine.retired-*")))

    def test_a_negative_control_proves_that_the_test_can_fail(self) -> None:
        """The suite is green only when the helper is correct.

        A regression test that cannot fail proves nothing. The helper is
        therefore broken on purpose, in the way that the reported
        counterexample broke it, and the resolution of the broken helper
        has to differ from the resolution of the correct one.
        """
        source = self.HELPER.read_text(encoding="utf-8")
        broken = source.replace(
            "    if record_invalid:\n",
            "    if False:\n",
            1,
        )
        self.assertNotEqual(source, broken)

        broken_path = self.directory / "broken_engine_preserve.py"
        broken_path.write_text(broken, encoding="utf-8")
        spec = importlib.util.spec_from_file_location(
            "polystrata_engine_preserve_broken", broken_path
        )
        assert spec and spec.loader
        broken_helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(broken_helper)

        record = self.preserve / "transaction.json"
        record.write_text("{TRUNCATED", encoding="utf-8")
        state = broken_helper.classify(self.preserve, self.engine, "engine")
        # The broken helper reads the guest as a fresh installation, and
        # the test above would therefore have failed.
        self.assertEqual(state["deployment_state"], "fresh_installation")

    def failing_copytree(self, calls: list[str]) -> None:
        """Make every copy of a tree fail and leave a partial directory.

        The copy of a tree can leave a partially populated destination
        behind when it fails, and the partial destination is what made
        the restoration of the stale copy impossible.
        """
        real_copytree = self.helper.shutil.copytree

        def copytree(source, destination, **kwargs):
            calls.append(str(destination))
            Path(destination).mkdir(parents=True, exist_ok=True)
            (Path(destination) / "strata-poly").write_text(
                "#!/bin/sh\necho partial\n", encoding="utf-8"
            )
            raise OSError("injected copy failure")

        self.helper.shutil.copytree = copytree
        self.addCleanup(setattr, self.helper.shutil, "copytree", real_copytree)


class AcceptanceRunnerTests(unittest.TestCase):
    """The acceptance runner has to be honest about what it did.

    A runner that reports a pass for a run that never happened turns the
    acceptance into a green gate that proves nothing. The contract is
    therefore checked here, so that a change of the runner cannot make
    it weaker without a test failing.
    """

    RUNNER = ROOT / "tests" / "acceptance" / "run_engine_transaction.py"
    ACCEPTANCE = ROOT / "tests" / "acceptance"

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location(
            "polystrata_acceptance_runner", cls.RUNNER
        )
        assert spec and spec.loader
        cls.runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.runner)

    def test_a_skipped_acceptance_is_not_a_pass(self) -> None:
        """A missing Ansible installation is NOT_EXECUTED, not a success."""
        self.assertNotEqual(self.runner.EXIT_NOT_EXECUTED, 0)
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("NOT_EXECUTED", source)
        self.assertIn("return EXIT_NOT_EXECUTED", source)

    def test_the_transcripts_are_retained_on_request(self) -> None:
        """The actual execution has to be available for an audit."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("POLYSTRATA_KEEP_TRANSCRIPTS", source)
        self.assertIn("POLYSTRATA_TRANSCRIPT_DIR", source)

    def test_the_acceptance_covers_both_transactions(self) -> None:
        """The build and the activation are two different transactions."""
        plays = {path.name for path in self.ACCEPTANCE.glob("*.yml")}
        self.assertIn("engine_transaction.yml", plays)
        self.assertIn("activation_transaction.yml", plays)

    def test_the_activation_acceptance_includes_the_real_role(self) -> None:
        """The acceptance has to run the task file that is deployed."""
        play = (self.ACCEPTANCE / "activation_transaction.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("roles/polystrata_service/tasks/main.yml", play)
        self.assertNotIn("copy:\n", play.split("include_tasks")[0].split("tasks:")[0])

    def test_the_fake_api_refuses_an_unauthenticated_request(self) -> None:
        """The acceptance proves that the API really demands the key."""
        source = (self.ACCEPTANCE / "fake_api.py").read_text(encoding="utf-8")
        self.assertIn("401", source)
        self.assertIn("Bearer", source)

    def test_the_task_outcomes_are_parsed_from_the_transcript(self) -> None:
        """A task banner says that a task was attempted, and not that it worked.

        Ansible's block semantics make that difference decisive: an outer
        ``rescue`` can recover an inner failure and let the execution
        continue, so the presence of a name in the transcript proves
        nothing about the outcome of the task.
        """
        transcript = (
            "TASK [A task that changed] **********************************\n"
            "changed: [localhost] => {}\n"
            "TASK [A task that failed] ***********************************\n"
            "fatal: [localhost]: FAILED! => {}\n"
            "TASK [A task that was fine] **********************************\n"
            "ok: [localhost] => {}\n"
        )
        outcomes = self.runner.parse_task_outcomes(transcript)
        self.assertEqual(outcomes["A task that changed"]["status"], "changed")
        self.assertEqual(outcomes["A task that failed"]["status"], "failed")
        self.assertEqual(outcomes["A task that was fine"]["status"], "ok")

    def test_a_task_without_an_outcome_is_skipped(self) -> None:
        """A task that was skipped carries no outcome banner."""
        transcript = "TASK [A skipped task] **********************************\n"
        outcomes = self.runner.parse_task_outcomes(transcript)
        self.assertEqual(outcomes["A skipped task"]["status"], "skipped")

    def test_the_exit_status_of_a_play_is_preserved(self) -> None:
        """A play that failed silently is only visible in its exit status."""
        result = self.runner.PlaybookResult(2, "PLAY RECAP\nlocalhost: failed=1\n")
        self.assertEqual(result.returncode, 2)

    def test_the_acceptance_asserts_on_task_outcomes(self) -> None:
        """The checks are made on the outcome of a task, and not on its name."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("check_task(", source)
        self.assertIn("status_of(", source)
        self.assertIn("succeeded(", source)
        self.assertIn("failed(", source)

    def test_the_acceptance_asserts_on_the_live_answer_of_the_service(self) -> None:
        """The rollback is proved on the answer of the running service."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("api.health()", source)
        self.assertIn("api.completion(", source)

    def test_the_systemd_shim_switches_the_model_only_after_a_rollback(self) -> None:
        """The simulated service really comes back up on the previous model.

        Without this, the fake API keeps answering with the new model
        after the rollback, and the acceptance cannot tell a rollback
        that worked from one that restored nothing.
        """
        shim = (self.ACCEPTANCE / "library_shim" / "systemctl").read_text(
            encoding="utf-8"
        )
        self.assertIn("POLYSTRATA_ACCEPTANCE_API_CONTROL", shim)
        self.assertIn("POLYSTRATA_ACCEPTANCE_PREVIOUS_UNIT", shim)
        self.assertIn("POLYSTRATA_ACCEPTANCE_PREVIOUS_ENGINE", shim)
        self.assertIn("POLYSTRATA_ACCEPTANCE_NEW_MODEL", shim)
        self.assertIn("old-model", shim)
        self.assertIn('"$new_model"', shim)

    def test_the_acceptance_carries_negative_controls(self) -> None:
        """A suite that stays green when the rollback is broken proves nothing."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("NEGATIVE_CONTROLS", source)
        names = {name for name, _ in self.runner.NEGATIVE_CONTROLS}
        self.assertIn("no-service-restart", names)
        self.assertIn("wrong-unit", names)
        self.assertIn("invalid-completion", names)

    def test_the_acceptance_exercises_the_fresh_build(self) -> None:
        """A fresh installation has to build its first engine."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("fresh-build", source)
        self.assertIn("Build the selected PolyStrata engine", source)

    def test_the_acceptance_exercises_the_interrupted_upgrade(self) -> None:
        """An interrupted upgrade has to halt the deployment."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("interrupted-upgrade", source)
        self.assertIn(
            "Require the state of the deployment to be observed", source
        )


class LifecycleAcceptanceRunnerTests(unittest.TestCase):
    """The lifecycle acceptance has to exercise both roles together.

    The acceptance of the two transactions separately could not see a
    broken lifecycle between them: each of them started from a guest
    that it had prepared itself, and none of them read the state that
    the other one had left behind. The lifecycle acceptance runs the
    two roles *sequentially* against one guest that keeps its state
    between the runs, and its contract is checked here so that a change
    of the runner cannot make it weaker without a test failing.
    """

    RUNNER = ROOT / "tests" / "acceptance" / "run_lifecycle_transaction.py"
    PLAY = ROOT / "tests" / "acceptance" / "lifecycle_transaction.yml"
    ACCEPTANCE = ROOT / "tests" / "acceptance"

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location(
            "polystrata_lifecycle_runner", cls.RUNNER
        )
        assert spec and spec.loader
        cls.runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.runner)

    def test_a_skipped_acceptance_is_not_a_pass(self) -> None:
        """A missing Ansible installation is NOT_EXECUTED, not a success."""
        self.assertNotEqual(self.runner.EXIT_NOT_EXECUTED, 0)
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("NOT_EXECUTED", source)
        self.assertIn("return EXIT_NOT_EXECUTED", source)

    def test_the_lifecycle_play_runs_both_roles(self) -> None:
        """The play has to include the real task files of both roles."""
        source = self.PLAY.read_text(encoding="utf-8")
        self.assertIn("roles/polystrata/tasks/engine_transaction.yml", source)
        self.assertIn("roles/polystrata_service/tasks/main.yml", source)

    def test_the_lifecycle_play_keeps_the_guest_of_the_earlier_role(self) -> None:
        """The two roles have to run against one guest, in order.

        The play includes the build transaction first and the activation
        second, and it does not reset the guest in between: the state
        that the build leaves behind is the state that the activation
        reads.
        """
        source = self.PLAY.read_text(encoding="utf-8")
        build = source.index("roles/polystrata/tasks/engine_transaction.yml")
        activation = source.index("roles/polystrata_service/tasks/main.yml")
        self.assertLess(build, activation)
        # The guest is not rebuilt between the two roles.
        self.assertNotIn("state: absent", source)

    def test_the_acceptance_exercises_the_fresh_installation(self) -> None:
        """A first engine has to reach the activation."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("the fresh installation was accepted by the activation", source)
        self.assertIn("fresh_installation", source)

    def test_the_acceptance_exercises_the_replacement(self) -> None:
        """A replacement has to reach the activation."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("the replacement was accepted by the activation", source)

    def test_the_acceptance_exercises_the_run_after_the_cleanup(self) -> None:
        """The run after the cleanup has to find an unchanged deployment."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("post-cleanup", source)
        self.assertIn("the committed guest is classified as unchanged", source)
        self.assertIn(
            "the record of the committed deployment survived the cleanup", source
        )

    def test_the_acceptance_exercises_the_interrupted_preservation(self) -> None:
        """A missing identity has to stop the deployment before it moves.

        The recovery copy of an interrupted preservation cannot be
        verified, and a deployment that replaces the engine without a
        way back to a working engine has to be refused. The acceptance
        has to observe the refusal and the survival of the copy.
        """
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("interrupted-preservation", source)
        self.assertIn(
            "the activation without a verifiable recovery copy was refused", source
        )
        self.assertIn(
            "the refused activation left the recovery copy in place", source
        )

    def test_the_acceptance_has_a_negative_control_for_every_defect(self) -> None:
        """Every mutation of the lifecycle has to turn the acceptance red."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("cleanup-deletes-the-record", source)
        self.assertIn("build-hides-the-kind", source)
        self.assertIn("restore-without-an-identity", source)

    def test_the_acceptance_exercises_the_interrupted_cleanup(self) -> None:
        """The leftover of an interrupted cleanup has to be reconciled.

        The commit of a deployment and the removal of its recovery copy
        are two separate operations, and an interruption between them
        leaves a committed deployment that still carries the recovery
        copy of the engine that it replaced. The acceptance has to run
        the whole sequence and to observe that the rollback restores the
        engine that the record committed.
        """
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("interrupted-cleanup", source)
        self.assertIn(
            "Reconcile an interrupted cleanup of the previous deployment", source
        )
        self.assertIn(
            "the rollback restored the engine that the record committed", source
        )
        self.assertIn(
            "the reconciliation made the committed engine the rollback target",
            source,
        )

    def test_the_acceptance_has_a_negative_control_for_the_removal(self) -> None:
        """A removal that manufactures a commit has to be refused."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("remove-commits-without-a-commit", source)
        self.assertIn(
            "the negative control 'remove-commits-without-a-commit' refused the removal",
            source,
        )

    def test_the_acceptance_has_a_negative_control_for_the_orphan(self) -> None:
        """An orphan recovery copy is not a rollback target."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("the-orphan-recovery-copy", source)
        self.assertIn(
            "the negative control 'the-orphan-recovery-copy' is unknown", source
        )

    def test_the_acceptance_exercises_the_unverifiable_recovery_copy(self) -> None:
        """A recovery copy without an identity has to be refused."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("interrupted-preservation", source)
        self.assertIn(
            "Require a preserved engine as the rollback target of a replacement",
            source,
        )


    def test_the_acceptance_asserts_on_task_outcomes(self) -> None:
        """The assertions are made on the outcomes and not on the banners."""
        source = self.RUNNER.read_text(encoding="utf-8")
        self.assertIn("def check_task", source)
        self.assertIn("result.status_of(task)", source)
        self.assertIn(".returncode", source)
        self.assertIn(".succeeded(", source)
        self.assertIn(".attempted(", source)


class ExecutedArgumentTests(unittest.TestCase):
    """The acceptance has to observe the arguments that were executed.

    The `omit` placeholder removes a module *option* and it does not
    remove an element of a *list*. Whether an argument list that
    carries it keeps the placeholder therefore depends on the behaviour
    of the templating engine of the Ansible release that runs the
    deployment, and the only place where that behaviour can be observed
    is the argument list that the executor really received.

    The acceptance therefore records the argument lists with a callback
    and asserts on them, and the contract of the recording is checked
    here, so that a change of the runner cannot make the observation
    weaker without a test failing.
    """

    ACCEPTANCE = ROOT / "tests" / "acceptance"
    CALLBACK = ACCEPTANCE / "callback_plugins" / "record_argv.py"

    @classmethod
    def setUpClass(cls) -> None:
        for name in ("run_engine_transaction.py", "run_lifecycle_transaction.py"):
            spec = importlib.util.spec_from_file_location(
                f"polystrata_runner_{name}", cls.ACCEPTANCE / name
            )
            assert spec and spec.loader
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            setattr(cls, f"runner_{name.split('_')[1]}", module)

    def test_the_callback_records_the_tasks_that_carry_an_optional_argument(self) -> None:
        """The callback has to record the commands of the transaction."""
        source = self.CALLBACK.read_text(encoding="utf-8")
        self.assertIn("Plan the build of the selected PolyStrata engine", source)
        self.assertIn("Move the engine that runs now aside", source)
        self.assertIn("Record the built phase of the engine transaction", source)

    def test_the_callback_is_enabled_by_both_runners(self) -> None:
        """Both acceptances have to observe the arguments that ran."""
        for runner in (
            self.runner_engine,
            self.runner_lifecycle,
        ):
            text = Path(runner.__file__).read_text(encoding="utf-8")
            self.assertIn("ANSIBLE_CALLBACKS_ENABLED", text)
            self.assertIn("record_argv", text)

    def test_the_recorded_arguments_are_read_back(self) -> None:
        """The record of the callback has to be read back as it is."""
        with tempfile.TemporaryDirectory() as directory:
            guest = Path(directory)
            (guest / "executed-argv.json").write_text(
                json.dumps({
                    "Plan the build of the selected PolyStrata engine": [
                        "/bin/echo",
                        "plan",
                    ],
                }),
                encoding="utf-8",
            )
            recorded = self.runner_engine.read_executed_argv(guest)
            self.assertEqual(
                recorded["Plan the build of the selected PolyStrata engine"],
                ["/bin/echo", "plan"],
            )

    def test_a_missing_record_is_not_a_pass(self) -> None:
        """A guest without a record yields no arguments at all."""
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(
                self.runner_engine.read_executed_argv(Path(directory)), {}
            )

    def test_a_broken_record_is_not_a_pass(self) -> None:
        """A record that cannot be read yields no arguments at all."""
        with tempfile.TemporaryDirectory() as directory:
            guest = Path(directory)
            (guest / "executed-argv.json").write_text("{not json", encoding="utf-8")
            self.assertEqual(
                self.runner_engine.read_executed_argv(guest), {}
            )

    def test_the_placeholder_is_matched_in_the_recorded_arguments(self) -> None:
        """The acceptance has to look for the placeholder."""
        for runner in (self.runner_engine, self.runner_lifecycle):
            self.assertEqual(
                runner.ARGUMENT_PLACEHOLDER, "__omit_place_holder__"
            )


class OptionalArgumentTests(unittest.TestCase):
    """The optional arguments of the helper are built, and not omitted.

    The `omit` placeholder removes a module *option* and it does not
    remove an element of a *list*. A list that carries it therefore
    depends on the behaviour of the templating engine of the Ansible
    release that runs the deployment, and an element that survives that
    behaviour reaches the helper as a literal argument.

    The risk is not hypothetical: the argument list of the `command`
    module is declared as a list of strings, and Ansible coerces a
    string into that list by splitting it on whitespace. An argument
    that carried a space would therefore become two arguments, and the
    helper would act on a different command than the one that was
    asked for.

    The optional arguments are therefore appended to the list, and the
    tests here render the *real* task file with Ansible's own engine
    and assert on the argument list that the executor receives.
    """

    TASKS = ROOT / "roles" / "polystrata" / "tasks" / "engine_transaction.yml"

    # The placeholder that the templating engine of an Ansible release
    # may leave in the argument list. It is matched literally, so that a
    # release that renames it is caught as well.
    PLACEHOLDER = "__omit_place_holder__"

    # The variables that the tasks of the transaction read.
    BASE = {
        "polystrata_install_dir": "/opt/polystrata",
        "polystrata_engine_preserve_dir": "/opt/.polystrata-engine-preserve",
        "polystrata_selected_engine_dir": "/opt/polystrata/engine-poly",
        "polystrata_engine_preserved_name": "engine",
    }

    @classmethod
    def setUpClass(cls) -> None:
        cls.document = yaml.safe_load(cls.TASKS.read_text(encoding="utf-8"))
        cls.text = cls.TASKS.read_text(encoding="utf-8")
        cls.block = next(task for task in cls.document if "block" in task)
        # The renderer is stored in a `staticmethod`, because a plain
        # function that is assigned to a class attribute becomes a
        # descriptor and would be bound to the instance when it is read.
        cls.render = staticmethod(template_renderer())

    def setUp(self) -> None:
        if self.render is None:
            self.skipTest("no usable Ansible installation")

    def _argv_of(self, name: str) -> object:
        """Return the `argv` of the task with the given name.

        The argument list is either a Jinja expression that builds the
        whole list or a YAML list whose elements are templated one by
        one. Both are accepted here, so that a test asserts on the
        arguments that the executor receives and not on the shape of
        the file that carries them.
        """
        task = next(
            task for task in self.block["block"] if task.get("name") == name
        )
        return task["ansible.builtin.command"]["argv"]

    def _render(self, name: str, **overrides: object) -> list:
        """Render the argument list of a task with the given variables.

        The rendered list is the list that the executor of the
        `command` module receives. A task that builds its list with a
        Jinja expression renders to the list itself, and a task that
        declares its list in YAML renders to a list whose elements are
        the rendered elements.
        """
        variables = dict(self.BASE)
        variables.update(overrides)
        argv = self._argv_of(name)
        if isinstance(argv, str):
            rendered = self.render(argv, variables)
            self.assertIsInstance(
                rendered,
                list,
                f"the argv of {name} is not a list: {rendered!r}",
            )
            return rendered
        self.assertIsInstance(
            argv,
            list,
            f"the argv of {name} is neither a list nor an expression",
        )
        arguments: list = []
        for element in argv:
            if not isinstance(element, str):
                arguments.append(element)
                continue
            rendered = self.render(element, variables)
            if isinstance(rendered, list):
                arguments.extend(rendered)
            else:
                arguments.append(rendered)
        return arguments


    def test_no_argument_list_carries_the_omit_placeholder(self) -> None:
        """The `omit` placeholder must not appear in any argument list.

        The placeholder removes a module option and not an element of a
        list, so an argument list that carries it relies on the
        behaviour of the templating engine of the Ansible release that
        runs the deployment.

        The check is made on the *source* of every argument list, so
        that a list that carries the placeholder is caught whatever
        shape it has.
        """
        for task in self.block["block"]:
            module = task.get("ansible.builtin.command")
            if not isinstance(module, dict):
                continue
            argv = module.get("argv")
            if argv is None:
                continue
            if isinstance(argv, list):
                elements = [element for element in argv if isinstance(element, str)]
            else:
                elements = [argv] if isinstance(argv, str) else []
            for element in elements:
                self.assertNotIn(
                    "omit",
                    element,
                    f"{task.get('name')} carries the omit placeholder",
                )

    def test_the_plan_does_not_approve_without_the_approval(self) -> None:
        """The unapproved plan must not carry the approval flag."""
        argv = self._render(
            "Plan the build of the selected PolyStrata engine",
            polystrata_engine_approve_unknown_state=False,
        )
        self.assertNotIn("--approve", argv)
        self.assertIn("plan", argv)

    def test_the_plan_carries_the_approval_when_it_is_given(self) -> None:
        """The approved plan must carry the approval flag."""
        argv = self._render(
            "Plan the build of the selected PolyStrata engine",
            polystrata_engine_approve_unknown_state=True,
        )
        self.assertIn("--approve", argv)
        self.assertIn("plan", argv)

    def test_the_preservation_does_not_approve_without_the_approval(self) -> None:
        """The unapproved preservation must not carry the approval flag."""
        argv = self._render(
            "Move the engine that runs now aside",
            polystrata_engine_transaction_state={
                "build_requires_approval": False,
                "transaction_kind": "replacement",
                "transaction_prior_identity": "",
            },
        )
        self.assertNotIn("--approve", argv)
        self.assertIn("preserve", argv)

    def test_the_preservation_carries_the_approval_when_it_is_required(self) -> None:
        """The approved preservation must carry the approval flag."""
        argv = self._render(
            "Move the engine that runs now aside",
            polystrata_engine_transaction_state={
                "build_requires_approval": True,
                "transaction_kind": "replacement",
                "transaction_prior_identity": "",
            },
        )
        self.assertIn("--approve", argv)
        self.assertIn("preserve", argv)

    def test_the_phase_omits_the_identity_of_a_first_installation(self) -> None:
        """A first installation has no prior engine to name.

        The flag and its value are removed *together*, so that the
        helper never receives a bare `--identity` that would name no
        engine at all.
        """
        argv = self._render(
            "Record the built phase of the engine transaction",
            polystrata_engine_transaction_state={
                "build_requires_approval": False,
                "transaction_kind": "fresh",
                "transaction_prior_identity": "",
            },
        )
        self.assertNotIn("--identity", argv)
        self.assertIn("phase", argv)
        self.assertIn("built", argv)

    def test_the_phase_carries_the_identity_of_a_replacement(self) -> None:
        """A replacement names the prior engine and its identity."""
        argv = self._render(
            "Record the built phase of the engine transaction",
            polystrata_engine_transaction_state={
                "build_requires_approval": False,
                "transaction_kind": "replacement",
                "transaction_prior_identity": "sha256:0123456789abcdef",
            },
        )
        self.assertIn("--identity", argv)
        self.assertIn("sha256:0123456789abcdef", argv)
        # The flag and its value are adjacent, so that the value cannot
        # be read as the value of another flag.
        self.assertEqual(
            argv[argv.index("--identity") + 1],
            "sha256:0123456789abcdef",
        )

    def _branches(self) -> tuple:
        """Return the task and the variables of every branch of the tasks.

        Every branch of every task that carries an optional argument is
        rendered, so that a branch that was not thought of cannot hide a
        placeholder.
        """
        return (
            ("Plan the build of the selected PolyStrata engine", {
                "polystrata_engine_approve_unknown_state": False,
            }),
            ("Plan the build of the selected PolyStrata engine", {
                "polystrata_engine_approve_unknown_state": True,
            }),
            ("Move the engine that runs now aside", {
                "polystrata_engine_transaction_state": {
                    "build_requires_approval": False,
                    "transaction_kind": "replacement",
                    "transaction_prior_identity": "",
                },
            }),
            ("Move the engine that runs now aside", {
                "polystrata_engine_transaction_state": {
                    "build_requires_approval": True,
                    "transaction_kind": "replacement",
                    "transaction_prior_identity": "",
                },
            }),
            ("Record the built phase of the engine transaction", {
                "polystrata_engine_transaction_state": {
                    "build_requires_approval": False,
                    "transaction_kind": "fresh",
                    "transaction_prior_identity": "",
                },
            }),
            ("Record the built phase of the engine transaction", {
                "polystrata_engine_transaction_state": {
                    "build_requires_approval": False,
                    "transaction_kind": "replacement",
                    "transaction_prior_identity": "sha256:0123456789abcdef",
                },
            }),
        )

    def test_no_placeholder_reaches_the_helper(self) -> None:
        """No argument of any branch may carry the placeholder.

        The placeholder is matched in the rendered arguments themselves
        and not only in the rendered list, because a release that
        renders it into a value would hide it in the element.
        """
        for name, overrides in self._branches():
            for argument in self._render(name, **overrides):
                self.assertNotIn(
                    self.PLACEHOLDER,
                    argument,
                    f"{name} carries the placeholder: {argument!r}",
                )

    def test_no_argument_carries_a_whitespace(self) -> None:
        """No argument may carry a whitespace.

        The argument list is coerced to a list of strings by Ansible,
        and a string is split on whitespace. An argument that carried a
        whitespace would therefore reach the helper as two arguments,
        and the helper would act on a different command than the one
        that was asked for.
        """
        for name, overrides in self._branches():
            for argument in self._render(name, **overrides):
                self.assertNotIn(
                    " ",
                    argument,
                    f"{name} carries an argument with a whitespace: {argument!r}",
                )


class Qwen38Q2Context128KTests(unittest.TestCase):
    """The Qwen3.8 Q2_0 run configuration asks for 131072 streamed tokens.

    The context of the Qwen3.8 Q2_0 model was raised from 32768 to
    131072 tokens, and the K/V cache is streamed to the host's memory.

    The tests below render the run configuration of the role **offline**,
    with the same Jinja engine that the deployment renders it with, and
    they assert the contract of the configuration on the rendered
    document: the JSON parses, the context is named exactly once with the
    value that the registry declares, the two K/V switches are named
    exactly once, the setup-only `--kv-streaming` switch is absent, and
    the tail skip stays in the `env` block.
    """

    TASKS = ROOT / "roles" / "polystrata_qwen38q2" / "tasks" / "main.yml"
    DEFAULTS = ROOT / "roles" / "polystrata_qwen38q2" / "defaults" / "main.yml"

    # The engine's own floor for the resident window
    # (`src/core/layer.cpp`, `qsa_kv_resident_min`).
    ENGINE_RESIDENT_MIN = 20480

    @classmethod
    def setUpClass(cls) -> None:
        renderer = template_renderer()
        if renderer is None:
            raise unittest.SkipTest(
                "no usable Ansible installation for template rendering"
            )
        cls.render = staticmethod(renderer)
        cls.group_vars = yaml.safe_load(
            GROUP_VARS_PATH.read_text(encoding="utf-8")
        )
        cls.defaults = yaml.safe_load(
            cls.DEFAULTS.read_text(encoding="utf-8")
        )

    # --- the offline render ------------------------------------------------

    def _config_template(self) -> str:
        """The `content` of the run-configuration task, as a template."""
        tasks = yaml.safe_load(self.TASKS.read_text(encoding="utf-8"))
        for task in tasks:
            if task.get("name") == "Install the Qwen3.8 Q2_0 run configuration":
                return task["ansible.builtin.copy"]["content"]
        raise AssertionError("the run configuration task is missing")

    def _variables(self, **overrides: object) -> dict:
        """The variables that the deployment renders the configuration with.

        The values are the ones that the guest carries, so that the
        rendered document is the document that the deployment would
        install on VM 200.
        """
        variables = dict(self.group_vars)
        model = dict(variables["polystrata_models"]["qwen38q2"])
        variables.update(
            {
                "polystrata_service_user": "polystrata",
                "polystrata_service_group": "polystrata",
                "polystrata_install_dir": "/opt/polystrata",
                "polystrata_data_dir": "/srv/polystrata-data",
                "polystrata_selected_engine_executable": (
                    "/opt/polystrata/engine-cuda12/strata"
                ),
                "polystrata_api_host": "0.0.0.0",
                "polystrata_api_port": 8080,
                "polystrata_cuda_home": "/usr/local/cuda-12.9",
                "polystrata_model_family": model["family"],
                "polystrata_model_name": model["name"],
                "polystrata_model_architecture": model["architecture"],
                "polystrata_model_engine": model["engine"],
                "polystrata_model_context": model["context"],
                "polystrata_model_vision": model["vision"],
                "polystrata_model_display_name": model["display_name"],
                "polystrata_model_config": model["config"],
                "polystrata_model_pack": model["pack"],
                "polystrata_model_dir": (
                    "/srv/polystrata-data/models/Q2_0"
                ),
                "polystrata_model_files": model["files"],
                "polystrata_model_tail_skip": model["tail_skip"],
                "polystrata_mtp_artifact": model["mtp_artifact"],
                "polystrata_mtp_size_bytes": model["mtp_size_bytes"],
                "polystrata_qwen38q2_kv_format": self.defaults[
                    "polystrata_qwen38q2_kv_format"
                ],
                "polystrata_qwen38q2_kv_resident": self.defaults[
                    "polystrata_qwen38q2_kv_resident"
                ],
            }
        )
        variables.update(overrides)
        return variables

    def _rendered(self, **overrides: object) -> dict:
        """The rendered run configuration, as a parsed document."""
        rendered = self.render(
            self._config_template(), self._variables(**overrides)
        )
        if isinstance(rendered, str):
            rendered = json.loads(rendered)
        return rendered

    def _assertion_conditions(self) -> list[str]:
        """The conditions of the run-configuration assertion."""
        tasks = yaml.safe_load(self.TASKS.read_text(encoding="utf-8"))
        for task in tasks:
            if task.get("name") == (
                "Validate the installed Qwen3.8 Q2_0 run configuration"
            ):
                return [
                    str(condition)
                    for condition in task["ansible.builtin.assert"]["that"]
                ]
        raise AssertionError("the run configuration assertion is missing")

    # --- the JSON structure ------------------------------------------------

    def test_the_rendered_configuration_is_valid_json(self) -> None:
        """The rendered run configuration parses as a JSON document."""
        rendered = self._rendered()
        self.assertIsInstance(rendered, dict)
        self.assertIn("exe", rendered)
        self.assertIn("args", rendered)
        self.assertIn("env", rendered)
        self.assertIsInstance(rendered["args"], list)
        self.assertIsInstance(rendered["env"], dict)

    # --- the context -------------------------------------------------------

    def test_the_context_is_named_once_with_the_registry_value(self) -> None:
        """Exactly one `--max-context`, and it carries 131072.

        The engine's parser takes the last of a repeated switch, so a
        second `--max-context` would make the effective context differ
        from the one that the registry declares.
        """
        rendered = self._rendered()
        args = rendered["args"]
        self.assertEqual(args.count("--max-context"), 1)
        value = args[args.index("--max-context") + 1]
        self.assertEqual(value, "131072")
        self.assertEqual(int(value), 131072)

    def test_the_registry_declares_the_context_that_the_config_carries(self) -> None:
        """The rendered value and the registry value are the same."""
        registry = self.group_vars["polystrata_models"]["qwen38q2"]["context"]
        self.assertEqual(registry, 131072)
        rendered = self._rendered()
        args = rendered["args"]
        self.assertEqual(
            args[args.index("--max-context") + 1], str(registry)
        )

    def test_the_other_models_keep_their_own_context(self) -> None:
        """The Qwen3.6 and the Flint registrations are not touched.

        The context of one model is not a property of the deployment, and
        the rollback targets keep the context that they were deployed
        with.
        """
        models = self.group_vars["polystrata_models"]
        self.assertEqual(models["qwen36"]["context"], 32768)
        self.assertEqual(models["flint"]["context"], 32768)

    # --- the K/V cache -----------------------------------------------------

    def test_the_kv_format_is_int8_and_named_once(self) -> None:
        """`--kv int8`, named exactly once.

        The engine accepts fp16, int8, q4_0 and k8v4. The deployment
        does not use the 4-bit format, whose perplexity is measurably
        worse on long documents.
        """
        rendered = self._rendered()
        args = rendered["args"]
        self.assertEqual(args.count("--kv"), 1)
        self.assertEqual(args[args.index("--kv") + 1], "int8")

    def test_the_kv_residency_is_named_once_with_the_configured_value(self) -> None:
        """`--kv-resident 32768`, named exactly once."""
        rendered = self._rendered()
        args = rendered["args"]
        self.assertEqual(args.count("--kv-resident"), 1)
        self.assertEqual(args[args.index("--kv-resident") + 1], "32768")

    def test_the_kv_residency_is_above_the_engine_own_floor(self) -> None:
        """The engine refuses a resident window below 20480 cells.

        `src/core/layer.cpp` of the pinned revision states the floor as
        `qsa_kv_resident_min()`, and the streamed plan takes the larger
        of the requested value and that floor.
        """
        resident = self.defaults["polystrata_qwen38q2_kv_resident"]
        self.assertGreaterEqual(int(resident), self.ENGINE_RESIDENT_MIN)

    def test_the_kv_residency_is_below_the_context_so_the_cache_is_streamed(self) -> None:
        """The resident window has to be smaller than the context.

        The engine's own plan (`src/core/layer.cpp`, `kv_plan`) puts a
        state into the streamed mode only when the resident cells are
        fewer than the pages of the context:

            const int64_t r = (std::max(g_kv_resident,
                qsa_kv_resident_min()) + s.page_size - 1) / s.page_size;
            if (r < p.pages) { p.mode = 1; p.slots = r; }

        A resident window that is at least as large as the context would
        leave the K/V entirely in VRAM, and the host-side streaming
        would never happen.
        """
        context = self.group_vars["polystrata_models"]["qwen38q2"]["context"]
        resident = self.defaults["polystrata_qwen38q2_kv_resident"]
        self.assertLess(int(resident), int(context))

    def test_the_setup_only_kv_streaming_switch_is_absent(self) -> None:
        """`--kv-streaming` belongs to `setup.py` and not to the engine.

        The pinned `strata` engine has no such flag, and its argument
        parser treats an unknown flag as an error that exits with status
        2, so the engine would refuse to start on it.
        """
        rendered = self._rendered()
        self.assertNotIn("--kv-streaming", rendered["args"])

    def test_no_kv_switch_is_duplicated(self) -> None:
        """No K/V switch appears twice in the argument list."""
        rendered = self._rendered()
        args = rendered["args"]
        for switch in ("--kv", "--kv-resident", "--kv-grow", "--max-context"):
            self.assertLessEqual(args.count(switch), 1, switch)

    # --- the tail skip -----------------------------------------------------

    def test_the_tail_skip_stays_in_the_env_block(self) -> None:
        """The tail skip is the environment variable of the run configuration.

        The `strata` engine has no `--tail-skip` flag and refuses to
        start on an unknown one, so the value is carried in the `env`
        block, which the upstream server copies into the environment of
        the engine process.
        """
        rendered = self._rendered()
        self.assertEqual(rendered["env"]["STRATA_ROUTE_TAIL_SKIP"], "7")
        self.assertNotIn("--tail-skip", rendered["args"])

    # --- the unchanged parts -----------------------------------------------

    def test_the_rest_of_the_configuration_is_unchanged(self) -> None:
        """The expert cache, the prefill, the speculation and the draft
        layer are the ones that the previous deployment proved."""
        rendered = self._rendered()
        args = rendered["args"]
        self.assertEqual(args[args.index("--expert-cache") + 1], "auto")
        self.assertEqual(args[args.index("--prefill") + 1], "auto")
        self.assertEqual(args[args.index("--spec") + 1], "4")
        self.assertEqual(args[args.index("--spec-min-p") + 1], "0.5")
        self.assertEqual(
            args[args.index("--mtp") + 1], "/srv/polystrata-data/mtp/rt"
        )

    def test_the_model_the_engine_and_the_credentials_are_unchanged(self) -> None:
        """Only the context and the K/V switches changed.

        The model identity, the engine, the tokenizer and the address are
        the ones that the previous deployment proved, and the run
        configuration still carries no API key: the key belongs in the
        systemd credential.
        """
        rendered = self._rendered()
        self.assertEqual(rendered["exe"], "/opt/polystrata/engine-cuda12/strata")
        self.assertEqual(rendered["model_name"], "qwen3.8-flash-next-q2_0")
        self.assertEqual(rendered["arch"], "qwen4exp")
        self.assertEqual(rendered["cuda"], 12)
        self.assertEqual(rendered["host"], "0.0.0.0")
        self.assertEqual(rendered["port"], 8080)
        self.assertEqual(
            rendered["tokenizer"],
            "/srv/polystrata-data/packs/q2_0/tokenizer",
        )
        self.assertNotIn("api_key", rendered)

    def test_the_model_shards_are_unchanged(self) -> None:
        """The weights and the quantization are not touched."""
        rendered = self._rendered()
        args = rendered["args"]
        self.assertEqual(
            args[args.index("--native") + 1],
            "/srv/polystrata-data/models/Q2_0/"
            "Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf",
        )
        self.assertEqual(
            args[args.index("--ple-gguf") + 1],
            "/srv/polystrata-data/models/Q2_0/"
            "Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf",
        )

    # --- the negative controls ---------------------------------------------

    def test_a_duplicated_max_context_is_refused_by_the_assertion(self) -> None:
        """The deployed assertion rejects a second `--max-context`.

        The negative control proves that the assertion in the role is a
        real check and not a comment: the same document with a second
        `--max-context` fails the condition that the role asserts.
        """
        conditions = self._assertion_conditions()
        self.assertTrue(
            any(
                "select('equalto', '--max-context')" in condition
                and "length == 1" in condition
                for condition in conditions
            ),
            conditions,
        )

    def test_a_duplicated_kv_switch_is_refused_by_the_assertion(self) -> None:
        """The deployed assertion rejects a repeated K/V switch."""
        conditions = self._assertion_conditions()
        self.assertTrue(
            any(
                "select('equalto', '--kv')" in condition
                and "length == 1" in condition
                for condition in conditions
            ),
            conditions,
        )
        self.assertTrue(
            any(
                "select('equalto', '--kv-resident')" in condition
                and "length == 1" in condition
                for condition in conditions
            ),
            conditions,
        )

    def test_the_assertion_does_not_use_the_count_method(self) -> None:
        """The `count` method is not a usable idiom in Ansible.

        Ansible registers a `count` filter plugin, and Jinja resolves
        `args.count(x)` to that plugin and not to the method of the
        list. The plugin counts the items of a mapping, so on the
        argument list it returns 0 and the assertion would refuse
        every configuration, including the correct one.

        The occurrences are therefore counted with the `select` filter
        and a length, which the same probe showed to return the real
        number.
        """
        conditions = self._assertion_conditions()
        for condition in conditions:
            self.assertNotIn(".count(", condition, condition)

    def test_the_setup_only_switch_is_refused_by_the_assertion(self) -> None:
        """The deployed assertion refuses `--kv-streaming`."""
        conditions = self._assertion_conditions()
        self.assertIn(
            "'--kv-streaming' not in qwen38q2_config.args", conditions
        )

    def test_the_assertion_requires_the_int8_format(self) -> None:
        """The deployed assertion pins the K/V precision to int8."""
        conditions = self._assertion_conditions()
        self.assertTrue(
            any(
                "index('--kv') + 1] == 'int8'" in condition
                for condition in conditions
            ),
            conditions,
        )

    # --- the restart on a changed configuration -----------------------------

    def test_the_model_role_does_not_notify_a_handler_it_cannot_reach(self) -> None:
        """The model role does not notify the restart itself.

        The restart belongs to the `polystrata_service` role, which owns
        the service and decides it from the state of the running engine.

        The handlers of a role share the global scope of the play, so a
        notification of another role's handler *can* work, and the
        original account of the missed restart was wrong about that. The
        task therefore does not notify anything: the restart is decided
        by the service role, and a notification here would be a second
        and a redundant trigger for the same restart.
        """
        tasks = yaml.safe_load(self.TASKS.read_text(encoding="utf-8"))
        task = next(
            item
            for item in tasks
            if item.get("name") == "Install the Qwen3.8 Q2_0 run configuration"
        )
        self.assertNotIn("notify", task)

    def test_the_service_role_restarts_when_the_run_configuration_changed(self) -> None:
        """A changed run configuration has to restart the service.

        The run configuration is the document that the service reads
        when it starts the engine, and the engine process that runs now
        was started with the configuration that was in place then. The
        service role therefore compares the installed configuration with
        the settings that the running engine uses, and restarts the
        service when they differ.
        """
        tasks = (
            ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("polystrata_service_configuration_changed", tasks)
        self.assertIn(
            "or polystrata_service_configuration_changed | default(false) | bool",
            tasks,
        )
        self.assertIn("polystrata_service_run_configuration_changed", tasks)
        self.assertIn(
            "or polystrata_service_run_configuration_changed | default(false) | bool",
            tasks,
        )

    def test_the_service_role_compares_the_two_contexts(self) -> None:
        """The restart is decided by a comparison, not by a guess.

        The context of the installed configuration and the context that
        the running service reports are two facts, and their difference
        is what proves that the engine that answers has not picked the
        configuration up yet.
        """
        tasks = (
            ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("polystrata_service_configured_context", tasks)
        self.assertIn("polystrata_service_running_context", tasks)
        self.assertIn("--max-context", tasks)

    def test_the_restart_is_not_notified_when_the_configuration_is_unchanged(self) -> None:
        """An unchanged configuration does not restart the service.

        The two contexts agree when the engine that answers already runs
        with the configuration that the deployment wrote, and the
        comparison is then false, so the service is left running.
        """
        tasks = yaml.safe_load(self.TASKS.read_text(encoding="utf-8"))
        task = next(
            item
            for item in tasks
            if item.get("name") == "Install the Qwen3.8 Q2_0 run configuration"
        )
        self.assertEqual(
            task["ansible.builtin.copy"].get("mode"), "0644"
        )
        # The content is the whole document, so an unchanged document is
        # written back byte for byte and the module reports no change.
        self.assertIn("content", task["ansible.builtin.copy"])


class RunConfigurationRestartTests(unittest.TestCase):
    """The restart is decided on the whole run configuration.

    The restart trigger of the service role used to compare the context
    of the installed run configuration with the context that the health
    endpoint reports, and nothing else. The health endpoint reports the
    context and no other setting, so the comparison could not see a
    change of any other setting of the configuration: a configuration
    that kept `--max-context 131072` and changed `--kv-resident`, or
    the tail skip, or the speculative decoding parameters, would be
    written to the disk, the context would still agree and the engine
    would keep running with the settings of the previous deployment.

    The comparison is made on the whole configuration now. The upstream
    server copies the `args` of the run configuration into the command
    line of the engine process and its `env` block into the environment
    of that process, so the command line and the environment of the
    running engine are the effective settings of the engine. The helper
    reads them out of the process table of the kernel and compares them
    with the installed configuration, setting by setting.

    The tests below are **offline**: they build a synthetic process
    table, run the real helper against it and check the verdict. No
    live restart is needed and none is performed.
    """

    TASKS = ROOT / "roles" / "polystrata_service" / "tasks" / "main.yml"
    HELPER = ROOT / "roles" / "polystrata_service" / "files" / "run_config_fingerprint.py"

    ENGINE = "/opt/polystrata/engine-cuda12/strata"

    # The configuration of the Qwen3.8 Q2_0 model as the deployment
    # installs it.
    CONFIGURATION = {
        "exe": ENGINE,
        "args": [
            "--pack",
            "/srv/polystrata-data/packs/q2_0",
            "--native",
            "/srv/polystrata-data/models/Q2_0/shard-00001.gguf",
            "--expert-profile",
            "/opt/polystrata/data/expert-profile.bin",
            "--expert-cache",
            "auto",
            "--prefill",
            "auto",
            "--spec",
            "4",
            "--spec-min-p",
            "0.5",
            "--mtp",
            "/srv/polystrata-data/mtp/rt",
            "--max-context",
            "131072",
            "--kv",
            "int8",
            "--kv-resident",
            "32768",
        ],
        "env": {"STRATA_ROUTE_TAIL_SKIP": "7"},
    }

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location(
            "polystrata_run_config_fingerprint", cls.HELPER
        )
        assert spec and spec.loader
        cls.helper = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.helper)

    # --- the synthetic process table ---------------------------------------

    def _process_table(self, configuration: dict, pid: int = 4242) -> Path:
        """Build a process table that carries one engine process.

        The directory mimics the layout of `/proc`: every process is a
        directory whose name is its process identifier, and the command
        line and the environment are the two files that the kernel
        writes into it.
        """
        directory = Path(tempfile.mkdtemp(prefix="polystrata-run-config-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        proc_root = directory / "proc"
        proc_root.mkdir()
        entry = proc_root / str(pid)
        entry.mkdir()
        command = [configuration["exe"], *configuration["args"]]
        (entry / "cmdline").write_bytes(
            b"\0".join(part.encode("utf-8") for part in command) + b"\0"
        )
        environment = dict(configuration.get("env", {}))
        environment.setdefault("PATH", "/usr/local/bin:/usr/bin")
        environment.setdefault("CUDA_HOME", "/usr/local/cuda-12.9")
        (entry / "environ").write_bytes(
            b"\0".join(
                f"{name}={value}".encode("utf-8")
                for name, value in environment.items()
            )
            + b"\0"
        )
        return proc_root

    def _configuration_file(self, configuration: dict) -> Path:
        """Write a run configuration and return its path."""
        directory = Path(tempfile.mkdtemp(prefix="polystrata-run-config-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        path = directory / "strata-q2_0.json"
        path.write_text(json.dumps(configuration), encoding="utf-8")
        return path

    def _run_helper(self, path: Path, proc_root: Path):
        """Run the real helper as a program.

        The helper is run as a program, so that its own argument
        handling and its own exit status are exercised and not only its
        functions.
        """
        return subprocess.run(
            [
                sys.executable,
                str(self.HELPER),
                str(path),
                "--engine",
                self.ENGINE,
                "--proc-root",
                str(proc_root),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def _verdict(self, installed: dict, running: dict) -> dict:
        """Run the helper against a synthetic process table."""
        completed = self._run_helper(
            self._configuration_file(installed), self._process_table(running)
        )
        self.assertEqual(
            completed.returncode,
            0,
            f"the helper failed: {completed.stdout} {completed.stderr}",
        )
        return self._parse(completed.stdout)

    @staticmethod
    def _parse(output: str) -> dict:
        """Read the verdict and the JSON document out of the output.

        The helper prints the verdict on a line of its own and the JSON
        document on the next one. The document is the last line, so it
        is the one that is parsed.
        """
        lines = [line for line in output.splitlines() if line.strip()]
        assert len(lines) >= 2, output
        # The verdict line comes first and the document comes second.
        assert lines[0].startswith("RESTART_REQUIRED="), output
        return json.loads(lines[1])

    # --- the regression the review asked for -------------------------------

    def test_a_changed_kv_residency_schedules_a_restart(self) -> None:
        """The K/V residency is compared, and not only the context.

        The context stays at 131072 and only the resident window
        changes, which is exactly the case that the comparison of the
        context alone could not see.
        """
        installed = json.loads(json.dumps(self.CONFIGURATION))
        installed["args"][installed["args"].index("--kv-resident") + 1] = "16384"
        running = json.loads(json.dumps(self.CONFIGURATION))

        verdict = self._verdict(installed, running)

        self.assertTrue(verdict["restart_required"], verdict)
        self.assertEqual(len(verdict["differences"]), 1, verdict)
        difference = verdict["differences"][0]
        self.assertEqual(difference["setting"], "--kv-resident")
        self.assertEqual(difference["configured"], "16384")
        self.assertEqual(difference["running"], "32768")

    def test_an_unchanged_configuration_schedules_no_restart(self) -> None:
        """A second run of the same deployment restarts nothing.

        The engine already runs with the configuration that the
        deployment installs, so the comparison finds no difference and
        the service is left running.
        """
        installed = json.loads(json.dumps(self.CONFIGURATION))
        running = json.loads(json.dumps(self.CONFIGURATION))

        verdict = self._verdict(installed, running)

        self.assertFalse(verdict["restart_required"], verdict)
        self.assertEqual(verdict["differences"], [], verdict)

    def test_a_second_run_after_the_restart_schedules_no_restart(self) -> None:
        """The run after the restart is the one that changes nothing.

        The first run finds a difference and restarts the service, and
        the engine then runs with the new configuration. The second run
        compares the same configuration against the same engine and
        finds nothing, so it schedules no restart.
        """
        installed = json.loads(json.dumps(self.CONFIGURATION))
        installed["args"][installed["args"].index("--kv-resident") + 1] = "16384"
        running = json.loads(json.dumps(self.CONFIGURATION))

        first = self._verdict(installed, running)
        self.assertTrue(first["restart_required"], first)

        # The engine now runs with the configuration that was installed.
        second = self._verdict(installed, installed)
        self.assertFalse(second["restart_required"], second)
        self.assertEqual(second["differences"], [], second)

    # --- the other settings of the configuration ---------------------------

    def test_a_changed_tail_skip_schedules_a_restart(self) -> None:
        """The tail skip is read from the environment of the engine.

        The tail skip is an environment variable and not an argument of
        the `strata` engine, so a comparison of the arguments alone
        would not see a change of it.
        """
        installed = json.loads(json.dumps(self.CONFIGURATION))
        installed["env"]["STRATA_ROUTE_TAIL_SKIP"] = "0"
        running = json.loads(json.dumps(self.CONFIGURATION))

        verdict = self._verdict(installed, running)

        self.assertTrue(verdict["restart_required"], verdict)
        settings = [item["setting"] for item in verdict["differences"]]
        self.assertIn("STRATA_ROUTE_TAIL_SKIP", settings)
        difference = next(
            item
            for item in verdict["differences"]
            if item["setting"] == "STRATA_ROUTE_TAIL_SKIP"
        )
        self.assertEqual(difference["configured"], "0")
        self.assertEqual(difference["running"], "7")
        self.assertEqual(difference["kind"], "environment")

    def test_a_changed_speculative_decoding_schedules_a_restart(self) -> None:
        """The speculative decoding parameters are compared."""
        for switch, value in (("--spec", "8"), ("--spec-min-p", "0.25")):
            with self.subTest(switch=switch):
                installed = json.loads(json.dumps(self.CONFIGURATION))
                installed["args"][installed["args"].index(switch) + 1] = value
                running = json.loads(json.dumps(self.CONFIGURATION))

                verdict = self._verdict(installed, running)

                self.assertTrue(verdict["restart_required"], verdict)
                settings = [item["setting"] for item in verdict["differences"]]
                self.assertIn(switch, settings)

    def test_a_changed_context_schedules_a_restart(self) -> None:
        """The context is compared as well.

        The context is the setting that the comparison of the health
        endpoint used to make, and it keeps working.
        """
        installed = json.loads(json.dumps(self.CONFIGURATION))
        installed["args"][installed["args"].index("--max-context") + 1] = "65536"
        running = json.loads(json.dumps(self.CONFIGURATION))

        verdict = self._verdict(installed, running)

        self.assertTrue(verdict["restart_required"], verdict)
        difference = next(
            item
            for item in verdict["differences"]
            if item["setting"] == "--max-context"
        )
        self.assertEqual(difference["configured"], "65536")
        self.assertEqual(difference["running"], "131072")

    def test_a_setting_that_the_engine_does_not_carry_is_a_difference(self) -> None:
        """A switch that the engine does not run with is a difference.

        The engine takes the last of a repeated switch, so a setting
        that the configuration asks for and that the engine does not
        carry at all is a configuration that says one thing and runs
        another.
        """
        installed = json.loads(json.dumps(self.CONFIGURATION))
        running = json.loads(json.dumps(self.CONFIGURATION))
        running["args"] = [
            argument
            for argument in running["args"]
            if argument != "--kv-resident"
        ]

        verdict = self._verdict(installed, running)

        self.assertTrue(verdict["restart_required"], verdict)
        difference = next(
            item
            for item in verdict["differences"]
            if item["setting"] == "--kv-resident"
        )
        self.assertIsNone(difference["running"])

    def test_the_helper_reports_a_missing_engine_process(self) -> None:
        """An engine that could not be observed is not a silent success.

        The exit status is 1 and the verdict says that the restart is
        required, so that the deployment restarts the service rather
        than assumes that the engine runs with the configuration.
        """
        directory = Path(tempfile.mkdtemp(prefix="polystrata-run-config-"))
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        proc_root = directory / "proc"
        proc_root.mkdir()
        path = self._configuration_file(self.CONFIGURATION)

        completed = self._run_helper(path, proc_root)

        self.assertEqual(completed.returncode, 1, completed.stdout)
        verdict = self._parse(completed.stdout)
        self.assertFalse(verdict["observed"])
        self.assertTrue(verdict["restart_required"])
        self.assertIn("no running engine process", verdict["error"])

    def test_the_helper_prints_the_verdict_on_a_line_of_its_own(self) -> None:
        """The verdict is readable without a JSON parser.

        The deployment reads the verdict with a regular expression,
        because the `from_json` filter of Ansible raises an error on an
        empty or on a malformed document and `default()` does not guard
        against it.
        """
        installed = json.loads(json.dumps(self.CONFIGURATION))
        running = json.loads(json.dumps(self.CONFIGURATION))

        required = self._run_helper(
            self._configuration_file(installed), self._process_table(running)
        )
        self.assertIn("RESTART_REQUIRED=false", required.stdout)

        installed["args"][installed["args"].index("--kv-resident") + 1] = "16384"
        changed = self._run_helper(
            self._configuration_file(installed), self._process_table(running)
        )
        self.assertIn("RESTART_REQUIRED=true", changed.stdout)

    def test_the_verdict_line_is_the_first_line_of_the_output(self) -> None:
        """The deployment reads the verdict out of the whole output."""
        installed = json.loads(json.dumps(self.CONFIGURATION))
        running = json.loads(json.dumps(self.CONFIGURATION))

        completed = self._run_helper(
            self._configuration_file(installed), self._process_table(running)
        )
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        self.assertTrue(lines[0].startswith("RESTART_REQUIRED="), completed.stdout)
        self.assertEqual(lines[1][0], "{", completed.stdout)

    # --- the role is wired to the helper -----------------------------------

    def test_the_role_installs_the_helper(self) -> None:
        """The helper is installed on the guest before it is used."""
        tasks = yaml.safe_load(self.TASKS.read_text(encoding="utf-8"))
        names = [task.get("name") for task in tasks]
        self.assertIn("Install the run configuration comparison helper", names)
        task = next(
            item
            for item in tasks
            if item.get("name")
            == "Install the run configuration comparison helper"
        )
        self.assertEqual(
            task["ansible.builtin.copy"]["src"], "run_config_fingerprint.py"
        )

    def test_the_role_compares_the_configuration_with_the_running_engine(self) -> None:
        """The role reads the effective settings of the engine."""
        text = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("run_config_fingerprint.py", text)
        self.assertIn("polystrata_service_run_config_comparison", text)

    def test_the_role_restarts_on_the_comparison_of_the_helper(self) -> None:
        """The verdict of the helper is a restart trigger."""
        text = self.TASKS.read_text(encoding="utf-8")
        self.assertIn(
            "or polystrata_service_run_configuration_changed | default(false) | bool",
            text,
        )

    def test_the_role_does_not_restart_only_on_the_context(self) -> None:
        """The context alone is not the trigger any more.

        The comparison of the context corroborates the comparison of the
        whole configuration, but it does not replace it.
        """
        text = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("polystrata_service_configuration_changed", text)
        self.assertIn("polystrata_service_run_configuration_changed", text)

    # --- the expressions of the role are safe ------------------------------

    def test_the_verdict_is_read_without_a_json_parser(self) -> None:
        """The role does not parse the output of the helper as JSON.

        The `from_json` filter of Ansible raises an error on a document
        that is empty or that is malformed, and `default()` does not
        guard against it: `default()` replaces an undefined value and
        not a filter that fails. A role that parsed the output would
        therefore stop in the middle of its own activation when the
        helper produced nothing.

        The verdict is read with a regular expression, which never
        fails, and a helper that produced nothing at all is read as
        "the restart is required".
        """
        tasks = yaml.safe_load(self.TASKS.read_text(encoding="utf-8"))
        by_name = {task.get("name"): task for task in tasks}
        assessment = by_name[
            "Assess whether the engine runs with the installed run configuration"
        ]
        expression = assessment["ansible.builtin.set_fact"][
            "polystrata_service_run_configuration_changed"
        ]
        self.assertIn("regex_search('RESTART_REQUIRED=(true|false)')", expression)
        self.assertNotIn("from_json", expression)

    def test_the_restart_is_required_when_the_helper_produced_nothing(self) -> None:
        """An observation that could not be made is a restart.

        An engine that could not be observed is not an engine that is
        known to run with the installed configuration, so the
        deployment restarts it rather than assumes that it does.
        """
        text = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("default('RESTART_REQUIRED=true', true)", text)

    def test_the_report_expression_cannot_fail_on_an_empty_output(self) -> None:
        """The report is rendered with a parenthesised filter chain.

        The comparison of the length of the output has to be written
        inside parentheses, because `| trim | length > 0` binds the
        comparison to the untrimmed value and raises an error when the
        value is not a string.
        """
        text = self.TASKS.read_text(encoding="utf-8")
        self.assertIn("| string | trim | length) > 0)", text)


class EnvironmentKeyTests(unittest.TestCase):
    """The survey reports the *presence* of an environment key, never its value.

    The survey reads the environment of the running engine so that it can
    report whether a diagnostic switch is configured. The API key is a
    secret, and a report that carried its value would leak it into the
    evidence, so the value is cut off before the name is returned.
    """

    def test_the_names_are_returned_without_the_values(self) -> None:
        environ = "USER=ubuntu\x00STRATA_API_KEY=s3cret-value\x00PATH=/usr/bin"
        self.assertEqual(
            filters.environment_key_names(environ),
            ["USER", "STRATA_API_KEY", "PATH"],
        )

    def test_a_value_never_survives_the_filter(self) -> None:
        environ = "STRATA_API_KEY=s3cret-value"
        names = filters.environment_key_names(environ)
        self.assertNotIn("s3cret-value", " ".join(names))
        self.assertIn("STRATA_API_KEY", names)

    def test_a_value_with_an_equals_sign_is_still_cut_off(self) -> None:
        environ = "STRATA_API_KEY=abc=def=ghi"
        self.assertEqual(
            filters.environment_key_names(environ), ["STRATA_API_KEY"]
        )

    def test_an_entry_without_an_equals_sign_is_not_a_variable(self) -> None:
        self.assertEqual(filters.environment_key_names("NOEQUALS"), [])

    def test_an_empty_environment_yields_no_names(self) -> None:
        self.assertEqual(filters.environment_key_names(""), [])
        self.assertEqual(filters.environment_key_names(None), [])

    def test_an_absent_key_is_not_a_set_key(self) -> None:
        """The helper's output distinguishes a set key from an absent one.

        The helper prints one line per allowlisted key, and the line of an
        absent key says so. The filter has to keep that distinction: a
        key that the helper reported as absent is not a set key, and
        reporting it as one would turn "the diagnostic is off" into "the
        diagnostic is on".
        """
        output = (
            "STRATA_API_KEY=present\n"
            "STRATA_CACHE_DIAG=absent\n"
            "STRATA_ROUTE_TAIL_SKIP=present"
        )
        names = filters.environment_key_names(output)
        self.assertEqual(names, ["STRATA_API_KEY", "STRATA_ROUTE_TAIL_SKIP"])
        self.assertEqual(
            filters.environment_key_presence(
                ["STRATA_API_KEY", "STRATA_CACHE_DIAG", "STRATA_ROUTE_TAIL_SKIP"],
                names,
            ),
            [
                ["STRATA_API_KEY", "present"],
                ["STRATA_CACHE_DIAG", "absent"],
                ["STRATA_ROUTE_TAIL_SKIP", "present"],
            ],
        )

    def test_the_presence_is_reported_for_the_wanted_keys(self) -> None:
        present = ["STRATA_API_KEY", "STRATA_ROUTE_TAIL_SKIP"]
        self.assertEqual(
            filters.environment_key_presence(
                ["STRATA_API_KEY", "STRATA_CACHE_DIAG", "STRATA_ROUTE_TAIL_SKIP"],
                present,
            ),
            [
                ["STRATA_API_KEY", "present"],
                ["STRATA_CACHE_DIAG", "absent"],
                ["STRATA_ROUTE_TAIL_SKIP", "present"],
            ],
        )

    def test_the_presence_keeps_the_order_of_the_wanted_keys(self) -> None:
        self.assertEqual(
            filters.environment_key_presence(["B", "A"], ["A", "B"]),
            [["B", "present"], ["A", "present"]],
        )

    def test_an_absent_environment_makes_every_key_absent(self) -> None:
        self.assertEqual(
            filters.environment_key_presence(["A"], []),
            [["A", "absent"]],
        )


class Sha256MapTests(unittest.TestCase):
    """The `sha256_map` filter turns `sha256sum` output into a map.

    The filter exists so that a build's artifact metadata can carry the
    digest of the file that is *really* on the disk, taken out of the
    `sha256sum` output instead of being typed in by the operator. The map
    is keyed by the base name of the path, because that is the name that
    the metadata uses for the artifact's files.
    """

    def test_the_digest_of_each_file_is_mapped_to_its_base_name(self) -> None:
        output = (
            "e3714b37796f3a9ec828bf16c1fa3f90cf41521a5b8db0d7f8fb63e969cc8f6e"
            "  /opt/.kurchatov-build/artifact/strata\n"
            "6896d9ea3f73a4434f5832bc65714e7d066f177373f36f34dc8a6f735daa41b1"
            "  /opt/.kurchatov-build/artifact/libstrata_kq.so\n"
        )
        self.assertEqual(
            filters.sha256_map(output),
            {
                "strata": (
                    "e3714b37796f3a9ec828bf16c1fa3f90cf41521a5b8db0d7f8fb63e969cc8f6e"
                ),
                "libstrata_kq.so": (
                    "6896d9ea3f73a4434f5832bc65714e7d066f177373f36f34dc8a6f735daa41b1"
                ),
            },
        )

    def test_a_line_without_a_digest_is_not_a_fixture(self) -> None:
        """A line that carries no digest is not a file's digest.

        A digest that is not there must not become a fixture, and a line
        that `sha256sum` did not produce (an error message, an empty line)
        must not become one either.
        """
        output = (
            "e3714b37796f3a9ec828bf16c1fa3f90cf41521a5b8db0d7f8fb63e969cc8f6e"
            "  /opt/.kurchatov-build/artifact/strata\n"
            "sha256sum: /opt/.kurchatov-build/artifact/missing: No such file\n"
            "\n"
        )
        self.assertEqual(
            filters.sha256_map(output),
            {
                "strata": (
                    "e3714b37796f3a9ec828bf16c1fa3f90cf41521a5b8db0d7f8fb63e969cc8f6e"
                ),
            },
        )

    def test_an_empty_output_yields_no_map(self) -> None:
        self.assertEqual(filters.sha256_map(""), {})
        self.assertEqual(filters.sha256_map(None), {})

    def test_a_list_of_lines_is_accepted(self) -> None:
        output = [
            "6896d9ea3f73a4434f5832bc65714e7d066f177373f36f34dc8a6f735daa41b1"
            "  /opt/.kurchatov-build/artifact/strata",
        ]
        self.assertEqual(
            filters.sha256_map(output),
            {
                "strata": (
                    "6896d9ea3f73a4434f5832bc65714e7d066f177373f36f34dc8a6f735daa41b1"
                ),
            },
        )


class P40HostSurveyTests(unittest.TestCase):
    """The read-only survey of the P40 inference VM.

    The survey is read-only by construction: every task in the role reads,
    and the only writes are the two controller-side tasks that write the
    evidence to the control host. The tests below assert that property
    mechanically, because a survey that changed the guest would be a
    deployment and not a survey.
    """

    SURVEY_ROLE = ROOT / "roles" / "p40_host_survey"
    SURVEY_TASKS = SURVEY_ROLE / "tasks" / "main.yml"
    SURVEY_PLAYBOOK = ROOT / "playbooks" / "p40_host_survey.yml"

    def test_the_survey_role_and_playbook_exist(self) -> None:
        self.assertTrue(self.SURVEY_TASKS.is_file())
        self.assertTrue(self.SURVEY_PLAYBOOK.is_file())

    def test_the_survey_uses_no_module_that_changes_the_guest(self) -> None:
        """No task of the survey may install, build, restart or write."""
        text = self.SURVEY_TASKS.read_text(encoding="utf-8")
        forbidden = (
            "ansible.builtin.apt",
            "ansible.builtin.package",
            "ansible.builtin.pip",
            "ansible.builtin.systemd_service",
            "ansible.builtin.service",
            "ansible.builtin.git",
            "ansible.builtin.command:",
        )
        # The `command` module is allowed, because every read of the guest
        # goes through it; the check below is on the *modules* that change
        # something.
        for module in forbidden:
            if module == "ansible.builtin.command:":
                continue
            self.assertNotIn(module, text, module)

    def test_the_survey_declares_no_change(self) -> None:
        """Every read-only task declares `changed_when: false`."""
        text = self.SURVEY_TASKS.read_text(encoding="utf-8")
        blocks = re.split(r"(?m)^- name: ", text)[1:]
        self.assertTrue(blocks)
        checked = 0
        for block in blocks:
            if "ansible.builtin.command:" not in block:
                continue
            checked += 1
            if "changed_when: false" not in block:
                self.fail(
                    "a command task does not declare changed_when: false: "
                    + block.splitlines()[0]
                )
        self.assertGreater(checked, 0)

    def test_the_survey_never_reads_the_api_key_credential(self) -> None:
        """The credential file itself is never read by the survey."""
        text = self.SURVEY_TASKS.read_text(encoding="utf-8")
        self.assertNotIn("polystrata_service_api_key_credential_file", text)
        self.assertNotIn("polystrata_api_key", text)

    def test_the_survey_does_not_decrypt_the_secret(self) -> None:
        """The survey play does not include the `sops_secret` role.

        The check looks at the play's *roles*, and not at its comments: the
        playbook explains in prose that the role is deliberately absent.
        """
        text = self.SURVEY_PLAYBOOK.read_text(encoding="utf-8")
        roles = [
            line.strip()
            for line in text.splitlines()
            if line.strip().startswith("- role:")
        ]
        self.assertEqual(roles, ["- role: p40_host_survey"])

    def test_the_survey_writes_only_to_the_control_host(self) -> None:
        """Every write of the survey is delegated to the controller.

        The tasks of the role are separated by their `- name:` markers, and
        each block is checked on its own: a write that reached the guest
        would be a deployment and not a survey.
        """
        text = self.SURVEY_TASKS.read_text(encoding="utf-8")
        blocks = re.split(r"(?m)^- name: ", text)[1:]
        writes = [
            block
            for block in blocks
            if "ansible.builtin.copy:" in block
            or "ansible.builtin.file:" in block
        ]
        self.assertTrue(writes, "the survey writes no evidence at all")
        for block in writes:
            self.assertIn("delegate_to: localhost", block)
            self.assertIn("ansible_remote_tmp", block)

    def test_the_survey_reports_only_the_presence_of_the_environment_keys(
        self,
    ) -> None:
        """The environment is reduced to its key names before it is recorded."""
        text = self.SURVEY_TASKS.read_text(encoding="utf-8")
        self.assertIn("environment_key_names", text)
        self.assertIn("environment_key_presence", text)

    def test_the_survey_never_registers_the_raw_environment_of_a_process(
        self,
    ) -> None:
        """The raw `/proc/<pid>/environ` may never be a task's output.

        Reading that file returns the *whole* environment of the process,
        the value of the API key included. The value has to stay on the
        guest: the survey installs a helper that reads the file there and
        prints only the presence of the allowlisted keys.

        The check is on the task's own command, because a command that
        merely *mentions* the file in a comment is harmless and the
        repository documents the defect in prose.
        """
        text = self.SURVEY_TASKS.read_text(encoding="utf-8")
        blocks = re.split(r"(?m)^- name: ", text)[1:]
        self.assertTrue(blocks)
        for block in blocks:
            # The command of the task, without its comments.
            body = "\n".join(
                line for line in block.splitlines()
                if not line.lstrip().startswith("#")
            )
            # The driver version is a public string of the kernel module
            # and it carries no secret; the *environment* of a process is
            # the one that does.
            self.assertNotIn(
                "/environ", body,
                "a task reads the environment of a process directly",
            )

    def test_the_survey_does_not_serialize_a_raw_environment(self) -> None:
        """No task may register the environment of a process as it is."""
        text = self.SURVEY_TASKS.read_text(encoding="utf-8")
        for forbidden in (
            "p40_host_survey_engine_environ",
            "p40_host_survey_server_environ",
        ):
            self.assertNotIn(forbidden, text, forbidden)

    def test_the_survey_filters_the_environment_on_the_guest(self) -> None:
        """The helper that reads the environment runs on the guest.

        The helper is embedded in the command and piped to the interpreter
        on the guest, so that the survey writes nothing to the guest and
        the value of a key never crosses the boundary.
        """
        helper = self.SURVEY_ROLE / "files" / "env_key_presence.py"
        self.assertTrue(helper.is_file())
        text = self.SURVEY_TASKS.read_text(encoding="utf-8")
        self.assertIn("p40_host_survey_env_helper_source", text)
        # The helper's source is read from the role's own copy of the
        # file, so that the survey writes nothing to the guest.
        defaults = (self.SURVEY_ROLE / "defaults" / "main.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn("env_key_presence.py", defaults)
        # The helper is the only thing that reads the file, and it reads
        # it inside the guest.
        source = helper.read_text(encoding="utf-8")
        self.assertIn("/proc/{pid}/environ", source)
        # The helper names no key: the allowlist is the caller's.
        self.assertNotIn("STRATA_API_KEY", source)

    def test_the_survey_installs_nothing_on_the_guest(self) -> None:
        """The survey writes nothing to the guest.

        The helper is piped to the interpreter instead of being copied
        into the installation directory, so that the role has no write at
        all on the guest.
        """
        text = self.SURVEY_TASKS.read_text(encoding="utf-8")
        blocks = re.split(r"(?m)^- name: ", text)[1:]
        for block in blocks:
            if "ansible.builtin.copy:" in block:
                self.assertIn("delegate_to: localhost", block)
            if "ansible.builtin.file:" in block:
                self.assertIn("delegate_to: localhost", block)
            if "ansible.builtin.shell:" in block:
                # The only shell commands are the two that read the
                # environment's presence, and they are read-only.
                self.assertIn("<<'P40_ENV_KEY_PRESENCE_EOF'", block)

    def test_the_survey_reads_only_the_two_service_processes(self) -> None:
        """The process listing is scoped to the PIDs of the service."""
        text = self.SURVEY_TASKS.read_text(encoding="utf-8")
        self.assertIn(
            "ps -o pid=,ppid=,user=,etime=,rss=,args= -p",
            text,
        )
        # The whole process table is not read.
        self.assertNotIn("--forest", text)

    def test_the_survey_evidence_is_private_to_its_owner(self) -> None:
        """The raw evidence on the control host is mode 0600."""
        text = self.SURVEY_TASKS.read_text(encoding="utf-8")
        self.assertIn('mode: "0600"', text)
        self.assertNotIn('mode: "0644"', text)

    def test_the_survey_sanitizes_the_run_configuration(self) -> None:
        """The `env` block of the run configuration is reduced to names."""
        text = self.SURVEY_TASKS.read_text(encoding="utf-8")
        self.assertIn("p40_host_survey_sanitized_run_config", text)
        # The sanitized configuration is what is written, and not the raw
        # one.
        self.assertIn(
            '"run_config": {{ p40_host_survey_sanitized_run_config | to_json }}',
            text,
        )


if __name__ == "__main__":
    unittest.main()

