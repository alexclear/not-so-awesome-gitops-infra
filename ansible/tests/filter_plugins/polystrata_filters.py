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


def memory_assessment(
    mem_total_kib: int,
    minimum_gib: int,
    configured_gib: int | None = None,
    available_kib: int | None = None,
    workload_gib: int | None = None,
    reservation_tolerance_percent: float = 5.0,
) -> dict[str, Any]:
    """Assess guest memory against the documented minimum capacity.

    Three quantities are kept apart on purpose:

    * the *configured* capacity of the VM (declarative, from the OpenTofu
      definition) which is the physical memory the guest was given;
    * the *usable* memory the guest kernel actually exposes after its own
      reservations (``MemTotal``);
    * the *workload* requirement of the selected model, which is a separate
      runtime budget and not a capacity threshold.

    A kernel reservation below ``reservation_tolerance_percent`` of the
    configured capacity is expected and must not fail the deployment: the
    PolyStrata documentation asks for 32 GB of *system* RAM, which a
    32 GiB-configured guest satisfies even though it exposes slightly less
    than 32 GiB of ``MemTotal``.
    """
    minimum = int(minimum_gib)
    minimum_bytes = minimum * 1024**3
    usable_bytes = int(mem_total_kib) * 1024
    configured = int(configured_gib) if configured_gib else 0
    configured_bytes = configured * 1024**3
    available_bytes = int(available_kib) * 1024 if available_kib else 0

    configured_ok = bool(configured and configured_bytes >= minimum_bytes)
    if configured_ok:
        # The kernel may reserve a small, documented fraction of the guest's
        # physical memory. Tolerate that, but not a materially smaller guest.
        tolerance_bytes = int(configured_bytes * reservation_tolerance_percent / 100.0)
        usable_ok = usable_bytes >= (minimum_bytes - tolerance_bytes)
    else:
        usable_ok = False

    if workload_gib is None:
        workload_ok = True
        workload = None
    else:
        workload = int(workload_gib)
        workload_ok = usable_bytes >= workload * 1024**3

    return {
        "minimum_gib": minimum,
        "minimum_bytes": minimum_bytes,
        "configured_gib": configured or None,
        "configured_bytes": configured_bytes,
        "usable_bytes": usable_bytes,
        "usable_gib": round(usable_bytes / 1024**3, 3),
        "available_bytes": available_bytes,
        "available_gib": round(available_bytes / 1024**3, 3) if available_bytes else None,
        "reserved_bytes": max(configured_bytes - usable_bytes, 0) if configured_bytes else 0,
        "reserved_gib": (
            round(max(configured_bytes - usable_bytes, 0) / 1024**3, 3) if configured_bytes else 0
        ),
        "workload_gib": workload,
        "workload_ok": workload_ok,
        "configured_ok": configured_ok,
        "usable_ok": usable_ok,
        "ok": configured_ok and usable_ok and workload_ok,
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


def deepest_existing_path(paths: Any) -> str:
    """Return the deepest existing path from a path list."""
    candidates = []
    for path in paths or []:
        if isinstance(path, str) and path:
            candidates.append(Path(path))
    if not candidates:
        return "/"
    return str(max(candidates, key=lambda path: len(path.parts)))


def zip_to_dict(pairs: Any) -> dict[str, Any]:
    """Convert a sequence of key-value pairs to a dictionary."""
    if not isinstance(pairs, list):
        return {}
    result: dict[str, Any] = {}
    for pair in pairs:
        if isinstance(pair, (list, tuple)) and len(pair) == 2:
            result[str(pair[0])] = pair[1]
    return result


def model_capacity_target(
    model_dir: str,
    mounts: Any = None,
    existing_paths: Any = None,
) -> str:
    """Return the existing model-path ancestor whose mount owns the model."""
    model_path = Path(model_dir)
    ancestors = [model_path, *model_path.parents]
    if isinstance(existing_paths, list):
        existing = [str(path) for path in existing_paths if isinstance(path, str) and path]
    else:
        existing = [str(path) for path in ancestors if path.exists()]
    if not existing:
        existing = ["/"]

    mount_entries = []
    if isinstance(mounts, dict):
        for mountpoint, filesystem in mounts.items():
            if isinstance(filesystem, dict):
                mount_entries.append((str(mountpoint), filesystem))
    elif isinstance(mounts, list):
        for entry in mounts:
            if isinstance(entry, dict):
                mount_entries.append((str(entry.get("mountpoint", "")), entry))

    # Prefer a separate mount below the root. A mount entry at "/" describes
    # the root filesystem and must not hide a deeper existing directory.
    candidates = []
    for mountpoint, filesystem in mount_entries:
        if not mountpoint:
            continue
        mount_path = Path(mountpoint)
        if any(
            existing_path == str(mount_path)
            or existing_path.startswith(str(mount_path).rstrip("/") + "/")
            for existing_path in existing
        ):
            candidates.append((mountpoint, filesystem))

    if candidates:
        deepest_existing = deepest_existing_path(existing)
        matching = [
            entry
            for entry in candidates
            if deepest_existing == entry[0]
            or deepest_existing.startswith(entry[0].rstrip("/") + "/")
        ]
        if matching:
            separate = [entry for entry in matching if entry[0] != "/"]
            if separate:
                mountpoint, filesystem = max(
                    separate,
                    key=lambda entry: len(Path(entry[0]).parts),
                )
                return str(filesystem.get("mountpoint") or mountpoint)

    # A directory on the root filesystem is still the correct `df` target;
    # the mount table only matters when it contains a deeper separate mount.
    deepest = deepest_existing_path(existing)
    if deepest != "/":
        return deepest
    mountpoint, filesystem = max(
        candidates,
        key=lambda entry: len(Path(entry[0]).parts),
    )
    return str(filesystem.get("mountpoint") or mountpoint)


def partial_download_sizes(
    stat_results: Any,
    expected_sizes: dict[str, int] | None = None,
    partial_suffixes: Any = (".part",),
    partial_names: Any = None,
) -> dict[str, int]:
    """Return bytes occupied by resumable partial shard downloads.

    Only a recognized partial-download filename is credited. A file at the
    final artifact name may be invalid or truncated and cannot safely be
    resumed, so the conservative replacement budget remains the full size.
    """
    sizes = {str(name): int(size) for name, size in (expected_sizes or {}).items()}
    suffixes = tuple(str(suffix) for suffix in partial_suffixes)
    names = None
    if isinstance(partial_names, list):
        names = {}
        for name in partial_names:
            partial_name = str(name)
            base_name = next(
                (
                    candidate
                    for candidate in sizes
                    if partial_name == candidate
                    or partial_name.startswith(candidate + ".")
                ),
                partial_name,
            )
            names[partial_name] = base_name
    occupied: dict[str, int] = {}
    if not isinstance(stat_results, list):
        return occupied
    for entry in stat_results:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("item", ""))
        stat = entry.get("stat") if isinstance(entry.get("stat"), dict) else {}
        if not name or not stat.get("exists"):
            continue
        if names is not None:
            if name not in names:
                continue
        elif not suffixes or not name.endswith(suffixes):
            continue
        size = int(stat.get("size") or 0)
        expected = sizes.get(name, size)
        base_name = next(
            (
                candidate
                for candidate in sizes
                if name.startswith(candidate)
            ),
            name,
        )
        if names is not None:
            base_name = names.get(name, base_name)
        expected = sizes.get(base_name, expected)
        if size < expected:
            occupied[base_name] = size
    return occupied


def installation_capacity_assessment(
    available_bytes: int,
    artifact_states: Any = None,
    artifact_sizes: dict[str, int] | None = None,
    partial_downloads: dict[str, int] | None = None,
    temporary_download_bytes: int = 0,
    build_overhead_bytes: int = 0,
    safety_margin_bytes: int = 0,
) -> dict[str, Any]:
    """Return the additional disk capacity the installation still requires.

    The capacity is incremental: it is measured against the space that the
    installation still needs, not against a fixed total. An artifact that is
    already present and valid occupies the disk already and contributes
    nothing to the requirement; a missing or invalid artifact contributes
    its full size, and a partially downloaded artifact contributes only the
    part that is still missing, so the space it already occupies is not
    counted twice.

    ``artifact_states`` maps an artifact name to its validity. ``artifact_
    sizes`` maps an artifact name to its full size in bytes. ``partial_
    downloads`` maps an artifact name to the number of bytes it already
    occupies on the disk.

    ``temporary_download_bytes`` is the transient space that one download
    needs on top of its final artifact, for example the incomplete file
    that the downloader renames into place. It is charged once for the
    largest artifact that still has to be fetched, because the downloader
    fetches the artifacts one after another, and not at all when nothing
    has to be downloaded.
    """
    available = int(available_bytes)
    sizes = {str(name): int(size) for name, size in (artifact_sizes or {}).items()}
    states = artifact_states if isinstance(artifact_states, dict) else {}
    partial = {
        str(name): int(size) for name, size in (partial_downloads or {}).items()
    }

    required = 0
    missing: list[str] = []
    satisfied: list[str] = []
    largest_missing = 0
    for name, size in sizes.items():
        if states.get(name):
            satisfied.append(name)
            continue
        missing.append(name)
        largest_missing = max(largest_missing, size)
        # The bytes that the partial download already occupies are already
        # gone from the free space, so only the remainder is required.
        required += max(size - partial.get(name, 0), 0)

    temporary = int(temporary_download_bytes) if missing else 0
    overhead = temporary + int(build_overhead_bytes)
    margin = int(safety_margin_bytes)
    total_required = required + overhead + margin

    return {
        "available_bytes": available,
        "missing_artifacts": sorted(missing),
        "satisfied_artifacts": sorted(satisfied),
        "artifact_bytes": required,
        "partial_download_bytes": sum(partial.values()),
        "largest_missing_bytes": largest_missing,
        "temporary_download_bytes": temporary,
        "build_overhead_bytes": int(build_overhead_bytes),
        "safety_margin_bytes": margin,
        "required_bytes": total_required,
        "deficit_bytes": max(total_required - available, 0),
        "ok": available >= total_required,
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


def _as_name_map(value: Any) -> dict[str, Any] | None:
    """Return a filename-keyed mapping, or None when the shape is unusable.

    The contract for model shards is a mapping keyed by shard filename. A
    positional list carries no filename binding, so it cannot be validated and
    is rejected rather than silently mis-paired.
    """
    if not isinstance(value, dict):
        return None
    return {str(key): item for key, item in value.items()}


def model_shard_maps(stat_results: Any) -> dict[str, dict[str, Any]]:
    """Return the filename-keyed existence and checksum maps of model shards.

    The input is the ``results`` list of an ``ansible.builtin.stat`` loop. A
    shard that does not exist has no ``checksum`` attribute at all, so the
    checksum is read defensively and reported as ``None`` instead of raising.
    """
    states: dict[str, bool] = {}
    checksums: dict[str, str | None] = {}
    if not isinstance(stat_results, list):
        return {"states": states, "checksums": checksums}
    for entry in stat_results:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("item", ""))
        stat = entry.get("stat") if isinstance(entry.get("stat"), dict) else {}
        states[name] = bool(stat.get("exists", False))
        checksum = stat.get("checksum")
        checksums[name] = checksum if isinstance(checksum, str) and checksum else None
    return {"states": states, "checksums": checksums}


def shard_validity_map(
    shard_states: Any,
    shard_checksums: Any = None,
    expected_checksums: dict[str, str] | None = None,
) -> dict[str, bool]:
    """Return per-shard validity without treating the set as all-or-nothing."""
    states = _as_name_map(shard_states) or {}
    checksums = _as_name_map(shard_checksums) or {}
    expected = {
        str(name): str(digest) for name, digest in (expected_checksums or {}).items()
    }
    return {
        name: bool(
            states.get(name)
            and isinstance(checksums.get(name), str)
            and checksums.get(name) == digest
        )
        for name, digest in expected.items()
    }


def model_artifacts_valid(
    shard_states: Any,
    shard_checksums: Any = None,
    expected_checksums: dict[str, str] | None = None,
) -> bool:
    """Return true only when every required shard exists and has the pinned hash.

    The filter is used in Ansible's pipe syntax, so the first argument is the
    piped value and the remaining arguments are passed by keyword:

        {{ shard_states | model_artifacts_valid(shard_checksums, expected) }}

    Both ``shard_states`` and ``shard_checksums`` are mappings keyed by shard
    filename. The set of filenames must match the expected set exactly, every
    shard must exist, and every shard must carry the pinned SHA-256 digest. A
    missing or non-string checksum is a mismatch, never an exception.
    """
    states = _as_name_map(shard_states)
    checksums = _as_name_map(shard_checksums)
    expected = {
        str(name): str(digest) for name, digest in (expected_checksums or {}).items()
    }
    if not expected or states is None or checksums is None:
        return False
    if set(states) != set(expected):
        return False
    for name, digest in expected.items():
        if not states.get(name):
            return False
        actual = checksums.get(name)
        if not isinstance(actual, str) or not actual:
            return False
        if actual != digest:
            return False
    return True


def model_download_decision(
    shard_states: Any,
    shard_checksums: Any = None,
    expected_checksums: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Decide whether the model shards must be downloaded again.

    A fully valid installation returns ``download_required`` false so that the
    second run performs no model download.
    """
    states = _as_name_map(shard_states) or {}
    checksums = _as_name_map(shard_checksums) or {}
    expected = {
        str(name): str(digest) for name, digest in (expected_checksums or {}).items()
    }
    missing = [
        name
        for name in expected
        if not states.get(name) or checksums.get(name) != expected[name]
    ]
    return {
        "valid": model_artifacts_valid(states, checksums, expected),
        "download_required": bool(missing),
        "missing_shards": missing,
    }


def installation_decision(
    git_sha: str | None,
    expected_sha: str,
    engine_valid: bool = False,
    config_valid: bool = False,
    model_valid: bool = False,
) -> dict[str, bool]:
    """Decide which installation phases are required.

    The filter is used in Ansible's pipe syntax, so the checked-out commit is
    the piped value:

        {{ git_sha | installation_decision(expected, engine, config, model) }}
    """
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


def nvidia_reboot_allowed(reboots_performed: int, maximum: int = 1) -> bool:
    """Return true while the single permitted guest reboot is still available."""
    return int(reboots_performed) < int(maximum)


def nvidia_activation_state(
    probe_rc: int,
    package_changed: bool,
    reboot_performed: bool = False,
    reboots_performed: int = 0,
) -> dict[str, Any]:
    """Classify the state of the proprietary NVIDIA driver.

    The very first ``nvidia-smi`` invocation is a *readiness probe*: it tells
    us whether the newly installed module is already active. It is not a
    success criterion, so a failing probe after a package change means the
    driver still needs module activation and the single permitted reboot is
    used. A probe that fails without a package change is an unexpected
    failure and stays visible instead of being papered over.

    ``reboots_performed`` counts the guest reboots already spent on the
    driver activation, so that the single permitted reboot is never exceeded.
    """
    probe_success = int(probe_rc) == 0
    probe_failure = not probe_success

    if probe_success:
        stage = "ready"
    elif package_changed and nvidia_reboot_allowed(reboots_performed):
        stage = "reboot_required"
    else:
        stage = "failed"

    reboot_required = stage == "reboot_required"
    return {
        "stage": stage,
        "probe_rc": int(probe_rc),
        "probe_success": probe_success,
        "probe_failure": probe_failure,
        "package_changed": bool(package_changed),
        "reboot_performed": bool(reboot_performed),
        "reboot_required": reboot_required,
        "reboots_performed": int(reboots_performed),
        "driver_valid": stage == "ready",
    }


def _package_branch(package_name: str, branch: str) -> str | None:
    """Return the driver branch of an NVIDIA package name, if it carries one."""
    match = re.search(r"^nvidia-[a-z0-9-]*?-(\d+)-server$", package_name)
    if match:
        return f"{match.group(1)}-server"
    match = re.search(r"^nvidia-(\d+)$", package_name)
    if match:
        return match.group(1)
    return None


def _is_open_kernel_module_package(package_name: str) -> bool:
    """Return true for a package that ships the open kernel module."""
    return "-open" in package_name or package_name.endswith("-open")


def _dependency_name(dependency: str) -> str:
    """Return the bare package name of an APT dependency expression."""
    return dependency.split(" ")[0].split("(")[0].strip()


def _dependency_constraint(dependency: str) -> tuple[str, str] | None:
    """Return the operator and version of an APT dependency expression."""
    match = re.search(r"\(\s*(>=|=)\s*([0-9][^)]*)\)", dependency)
    if not match:
        return None
    return match.group(1), match.group(2).strip()


def _version_number(version: str) -> tuple[int, ...]:
    """Return a comparable numeric version tuple."""
    base = version.split("-", 1)[0]
    return tuple(int(part) for part in re.findall(r"\d+", base))


def _dependency_version_satisfied(actual: str, operator: str, required: str) -> bool:
    """Return true when an installed version satisfies an APT constraint."""
    if operator == "=":
        return actual.split("-", 1)[0] == required.split("-", 1)[0]
    actual_number = _version_number(actual)
    required_number = _version_number(required)
    length = max(len(actual_number), len(required_number))
    return actual_number + (0,) * (length - len(actual_number)) >= (
        required_number + (0,) * (length - len(required_number))
    )


def nvidia_dependency_closure(closure: dict[str, Any] | None) -> dict[str, list[str]]:
    """Return the dependency map of the managed driver branch.

    The input is either the recorded Ubuntu 24.04 dependency closure, which
    lists the packages with their dependencies, or the flat mapping that the
    group scope declares. Each package maps to the packages it depends on,
    so the filter can check the declared version constraints of every
    installed member.
    """
    if not isinstance(closure, dict):
        return {}
    packages = closure.get("packages")
    if not isinstance(packages, list):
        # The flat mapping: a package name to its list of dependencies.
        return {
            str(name): [str(dep) for dep in (deps or [])]
            for name, deps in closure.items()
            if isinstance(deps, list)
        }
    result: dict[str, list[str]] = {}
    for entry in packages:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name", ""))
        if not name:
            continue
        depends = entry.get("depends")
        result[name] = [str(dep) for dep in depends] if isinstance(depends, list) else []
    return result


def nvidia_package_state(
    installed_packages: dict[str, Any],
    managed_packages: list[str] | None = None,
    branch: str = "580-server",
    dependency_closure: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Assess installed NVIDIA packages against the managed driver branch.

    The filter is used in Ansible's pipe syntax, so the installed package map
    is the piped value:

        {{ packages | nvidia_package_state(managed_packages, branch, closure) }}

    ``dependency_closure`` maps a package name to the packages it depends on.
    The closure is the real Ubuntu 24.04 dependency closure of the managed
    branch, so every legitimate proprietary dependency - the DKMS package,
    the kernel common, kernel source and compute utilities packages, the
    matching libraries and the versioned firmware package - is accepted.
    It is not a blanket ``nvidia-*`` allow rule: a package that is neither
    managed nor a declared dependency is still a conflict.

    A conflicting driver branch, an open kernel module package and an
    incompatible dependency version are rejected, so that a mixed
    installation must be resolved explicitly rather than papered over.
    """
    managed = [str(name) for name in (managed_packages or [])]
    installed = installed_packages if isinstance(installed_packages, dict) else {}
    closure = {
        str(name): [str(dep) for dep in (deps or [])]
        for name, deps in (dependency_closure or {}).items()
    }

    conflicts: list[str] = []
    managed_versions: dict[str, str] = {}
    closure_versions: dict[str, str] = {}
    managed_branch = branch.split("-")[0]

    def _version_of(package_name: str) -> str | None:
        entries = installed.get(package_name) or []
        for entry in entries if isinstance(entries, list) else [entries]:
            version = (
                entry.get("version")
                if isinstance(entry, dict)
                else getattr(entry, "version", None)
            )
            if version:
                return str(version)
        return None

    for package_name in sorted(installed):
        if not (package_name.startswith("nvidia") or package_name.startswith("libnvidia")):
            continue

        version = _version_of(package_name)
        if version:
            closure_versions[package_name] = version

        if package_name in managed:
            if version:
                managed_versions[package_name] = version
            continue

        if _is_open_kernel_module_package(package_name):
            conflicts.append(package_name)
            continue

        package_branch = _package_branch(package_name, branch)
        if package_branch is not None and package_branch.split("-")[0] != managed_branch:
            conflicts.append(package_name)
            continue

        if package_name not in closure:
            # Neither managed nor a declared dependency of the managed
            # branch: it must not silently join the installation.
            conflicts.append(package_name)
            continue

        if version:
            closure_versions[package_name] = version

    # Every installed closure member must satisfy the version constraint
    # that the managed branch declares for it.
    inconsistent_versions = False
    for package_name, dependencies in closure.items():
        if package_name not in installed:
            continue
        for dependency in dependencies:
            constraint = _dependency_constraint(dependency)
            if not constraint:
                continue
            operator, required = constraint
            actual = closure_versions.get(_dependency_name(dependency))
            if actual is None:
                continue
            if operator == ">=":
                if not _dependency_version_satisfied(actual, operator, required):
                    inconsistent_versions = True
                    conflicts.append(package_name)

    # Exact constraints apply to the package that owns the dependency entry.
    # A minimum constraint on the same target still governs whether that
    # target is compatible with the managed branch.
    for package_name, dependencies in closure.items():
        if package_name not in installed:
            continue
        for dependency in dependencies:
            constraint = _dependency_constraint(dependency)
            if not constraint:
                continue
            operator, required = constraint
            if operator != "=":
                continue
            actual = closure_versions.get(package_name)
            if actual is None:
                continue
            if actual.split("-", 1)[0] != required.split("-", 1)[0]:
                inconsistent_versions = True
                conflicts.append(package_name)

    # The managed packages and the closure members must remain in the managed
    # driver branch. Package names already reject a different branch; do not
    # weaken that isolation by requiring every patch release to be identical.
    managed_major_versions = {
        version.split("-", 1)[0].split(".", 1)[0]
        for version in managed_versions.values()
    }
    closure_major_versions = {
        version.split("-", 1)[0].split(".", 1)[0]
        for version in closure_versions.values()
        if version.split("-", 1)[0].split(".", 1)[0] == managed_branch
    }
    if managed_major_versions:
        incompatible_managed = {
            name
            for name, version in managed_versions.items()
            if version.split("-", 1)[0].split(".", 1)[0] != managed_branch
        }
        if incompatible_managed:
            inconsistent_versions = True
            conflicts.extend(sorted(incompatible_managed))

    return {
        "ok": not conflicts,
        "conflicts": sorted(set(conflicts)),
        "managed_present": sorted(name for name in managed if name in installed),
        "managed_versions": managed_versions,
        "inconsistent_versions": inconsistent_versions,
    }


VOLATILE_EVIDENCE_KEYS = ("verified_at",)

# The keys of the evidence payload that describe the per-run observation
# rather than the state of the installation. A new inference response has a
# new identifier, a new creation timestamp, new token counts and new GPU
# telemetry on every run, so these keys are observations and not a change of
# the managed configuration.
DIAGNOSTIC_EVIDENCE_KEYS = (
    "verified_at",
    "inference",
    "gpu_before_inference",
    "gpu_after_inference",
)


def _stable_evidence(text: str | None) -> Any:
    """Return the evidence payload without its volatile fields."""
    if text is None:
        return None
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return str(text)
    if isinstance(payload, dict):
        return {key: value for key, value in payload.items() if key not in VOLATILE_EVIDENCE_KEYS}
    return payload


def split_evidence(payload: Any) -> dict[str, Any]:
    """Split the evidence into the stable state and the per-run observations.

    The stable part describes the installation and the health of the API and
    is what decides whether the managed configuration changed. The diagnostic
    part keeps the per-run execution evidence, which is useful but changes
    on every run.
    """
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (TypeError, ValueError):
            return {"stable": payload, "diagnostic": {}}
    if not isinstance(payload, dict):
        return {"stable": payload, "diagnostic": {}}
    stable = {
        key: value
        for key, value in payload.items()
        if key not in DIAGNOSTIC_EVIDENCE_KEYS
    }
    diagnostic = {
        key: value
        for key, value in payload.items()
        if key in DIAGNOSTIC_EVIDENCE_KEYS
    }
    return {"stable": stable, "diagnostic": diagnostic}


def evidence_change_required(previous: str | None, current: str = "") -> dict[str, Any]:
    """Decide whether the verification evidence file must be rewritten.

    The filter is used in Ansible's pipe syntax, so the previous content is
    the piped value:

        {{ previous | evidence_change_required(current) }}

    Unchanged evidence must not be reported as a change, so that a repeat run
    performs no service restart and no evidence rewrite. The comparison uses
    the stable part of the payload only: the verification timestamp and the
    per-run diagnostic observations are a new inference response, not a
    change of the managed configuration.
    """
    if previous is None:
        return {"changed": True, "write_required": True}
    previous_stable = split_evidence(previous)["stable"]
    current_stable = split_evidence(current)["stable"]
    changed = previous_stable != current_stable
    return {"changed": changed, "write_required": changed}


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
            "installation_capacity_assessment": installation_capacity_assessment,
            "deepest_existing_path": deepest_existing_path,
            "model_capacity_target": model_capacity_target,
            "zip_to_dict": zip_to_dict,
            "partial_download_sizes": partial_download_sizes,
            "nvidia_gpu_rows": nvidia_gpu_rows,
            "pci_kernel_driver": pci_kernel_driver,
            "artifact_state": artifact_state,
            "model_artifacts_valid": model_artifacts_valid,
            "shard_validity_map": shard_validity_map,
            "model_shard_maps": model_shard_maps,
            "model_download_decision": model_download_decision,
            "installation_decision": installation_decision,
            "service_restart_required": service_restart_required,
            "nvidia_reboot_required": nvidia_reboot_required,
            "nvidia_reboot_allowed": nvidia_reboot_allowed,
            "nvidia_activation_state": nvidia_activation_state,
            "nvidia_package_state": nvidia_package_state,
            "nvidia_dependency_closure": nvidia_dependency_closure,
            "evidence_change_required": evidence_change_required,
            "split_evidence": split_evidence,
            "json_object": json_object,
            "polystrata_environment_path": environment_path,
        }
