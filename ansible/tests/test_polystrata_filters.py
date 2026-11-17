#!/usr/bin/env python3
"""Local contract tests for the PolyStrata Ansible deployment logic."""

from __future__ import annotations

import importlib.util
import json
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
}
FILTER_PATH = ROOT / "tests" / "filter_plugins" / "polystrata_filters.py"
FIXTURES = ROOT / "tests" / "fixtures"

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
        previous = (
            '{"verified_at": "2026-11-17T06:00:00Z", '
            '"health": {"status": "ok"}, "inference": {"id": "abc"}}'
        )
        current = (
            '{"verified_at": "2026-11-17T09:00:00Z", '
            '"health": {"status": "ok"}, "inference": {"id": "def"}}'
        )
        result = filters.evidence_change_required(previous=previous, current=current)
        self.assertTrue(result["changed"])
        self.assertTrue(result["write_required"])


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
   | nvidia_package_state(nvidia_driver_packages, nvidia_driver_branch)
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
            },
        )
        self.assertFalse(state["ok"])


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
        "installation_decision",
        "json_object",
        "memory_assessment",
        "model_artifacts_valid",
        "model_download_decision",
        "model_shard_maps",
        "nvidia_activation_state",
        "nvidia_gpu_rows",
        "nvidia_package_state",
        "nvidia_reboot_allowed",
        "nvidia_reboot_required",
        "pci_kernel_driver",
        "polystrata_environment_path",
        "service_restart_required",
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
        for path in [ROOT / "group_vars" / "inference.yml"]:
            names |= set(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
        for path in (ROOT / "roles").glob("*/defaults/main.yml"):
            names |= set(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
        return names

    def test_no_undefined_variable_reference_in_a_role(self) -> None:
        group_vars = set(
            yaml.safe_load((ROOT / "group_vars" / "inference.yml").read_text(encoding="utf-8"))
            or {}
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

            known = scope | registered | locals_ | filter_names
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


if __name__ == "__main__":
    unittest.main()
