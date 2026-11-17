"""Pure local filters for the PolyStrata deployment's decision logic.

These functions intentionally have no guest or network dependencies. The local
test suite exercises them directly, while Ansible roles call the same filters
so that the tested transformations are the deployed transformations.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any


def guest_agent_accepted(service: dict[str, Any] | None) -> bool:
    """Return true for an active static or enabled guest-agent unit."""
    if not service:
        return False
    return service.get("state") == "running" and service.get("status") in {
        "enabled",
        "static",
    }


def memory_assessment(mem_total_kib: int, configured_bytes: int | None, minimum_gib: int) -> dict[str, Any]:
    """Distinguish configured VM RAM from usable RAM after kernel reservations."""
    usable_bytes = mem_total_kib * 1024
    configured = int(configured_bytes) if configured_bytes else 0
    minimum_bytes = int(minimum_gib) * 1024**3
    return {
        "configured_bytes": configured,
        "configured_gib": round(configured / 1024**3, 3) if configured else None,
        "usable_bytes": usable_bytes,
        "usable_gib": round(usable_bytes / 1024**3, 3),
        "minimum_bytes": minimum_bytes,
        "configured_ok": bool(configured and configured >= minimum_bytes),
        "usable_ok": usable_bytes >= minimum_bytes,
    }


def disk_assessment(available_bytes: int, required_bytes: int) -> dict[str, Any]:
    """Return a byte-exact disk capacity decision and measured deficit."""
    available = int(available_bytes)
    required = int(required_bytes)
    return {
        "available_bytes": available,
        "required_bytes": required,
        "deficit_bytes": max(required - available, 0),
        "ok": available >= required,
    }


def nvidia_gpu_rows(csv_output: str) -> list[dict[str, Any]]:
    """Parse nvidia-smi CSV into typed GPU records."""
    rows: list[dict[str, Any]] = []
    for raw_line in csv_output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        fields = [field.strip() for field in line.split(",")]
        if len(fields) != 4:
            raise ValueError(f"expected four nvidia-smi fields, got {fields!r}")
        name, memory, driver, compute_cap = fields
        memory_match = re.search(r"(\d+)\s*MiB", memory)
        driver_match = re.search(r"(\d+)\.(\d+)", driver)
        cap_match = re.search(r"(\d+)\.(\d+)", compute_cap)
        if not memory_match or not driver_match or not cap_match:
            raise ValueError(f"unparseable nvidia-smi row: {raw_line!r}")
        rows.append(
            {
                "name": name,
                "memory_mib": int(memory_match.group(1)),
                "driver_version": driver_match.group(0),
                "driver_major": int(driver_match.group(1)),
                "compute_capability": cap_match.group(0),
                "compute_major": int(cap_match.group(1)),
                "compute_minor": int(cap_match.group(2)),
            }
        )
    return rows


def pci_kernel_driver(lspci_output: str) -> str | None:
    """Extract the active kernel driver from actual lspci -nnk output."""
    match = re.search(r"Kernel driver in use:\s*(\S+)", lspci_output)
    return match.group(1) if match else None


def artifact_state(paths: dict[str, str]) -> dict[str, bool]:
    """Return existence decisions for required installation artifacts."""
    return {name: Path(path).is_file() for name, path in paths.items()}


def model_artifacts_valid(
    shard_states: dict[str, bool],
    shard_checksums: dict[str, str],
    expected_checksums: dict[str, str],
) -> bool:
    """Return true only when every required shard exists and has the pinned hash."""
    if set(shard_states) != set(expected_checksums):
        return False
    if not all(shard_states.get(name, False) for name in expected_checksums):
        return False
    return all(shard_checksums.get(name) == expected for name, expected in expected_checksums.items())


def installation_decision(
    git_sha: str | None,
    expected_sha: str,
    engine_valid: bool,
    config_valid: bool,
    model_valid: bool,
) -> dict[str, bool]:
    """Decide which installation phases are required."""
    source_valid = git_sha == expected_sha
    return {
        "source_valid": source_valid,
        "engine_valid": engine_valid,
        "config_valid": config_valid,
        "model_valid": model_valid,
        "install_engine_required": source_valid and not engine_valid,
        "install_model_required": source_valid and engine_valid and not model_valid,
        "install_config_required": source_valid and engine_valid and model_valid and not config_valid,
        "reinstall_required": not source_valid,
    }


def service_restart_required(changed_artifacts: list[str]) -> bool:
    """Return true only for runtime-relevant artifact changes."""
    runtime_artifacts = {
        "engine",
        "engine_metadata",
        "model_config",
        "model_shard",
        "systemd_unit",
    }
    return bool(runtime_artifacts.intersection(changed_artifacts))


def nvidia_reboot_required(package_changed: bool, driver_ready: bool) -> bool:
    """Return true only when a package change still needs module activation."""
    return package_changed and not driver_ready


def json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object for local contract tests."""
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def environment_path(base: str | None = None) -> str:
    """Return a PATH with the managed CUDA directory first."""
    current = base if base is not None else os.environ.get("PATH", "")
    return f"/usr/local/cuda-12.9/bin:{current}" if current else "/usr/local/cuda-12.9/bin"


class FilterModule:
    """Ansible filter plugin entry point."""

    def filters(self) -> dict[str, Any]:
        return {
            "guest_agent_accepted": guest_agent_accepted,
            "memory_assessment": memory_assessment,
            "disk_assessment": disk_assessment,
            "nvidia_gpu_rows": nvidia_gpu_rows,
            "pci_kernel_driver": pci_kernel_driver,
            "artifact_state": artifact_state,
            "model_artifacts_valid": model_artifacts_valid,
            "installation_decision": installation_decision,
            "service_restart_required": service_restart_required,
            "nvidia_reboot_required": nvidia_reboot_required,
            "json_object": json_object,
            "polystrata_environment_path": environment_path,
        }
