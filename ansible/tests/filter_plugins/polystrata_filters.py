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


def absolute_ancestors(path: str) -> list[str]:
    """Return cumulative absolute ancestors from root through path."""
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = Path("/") / candidate
    return [str(parent) for parent in reversed(candidate.parents)] + [str(candidate)]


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
    partial_suffix: str = ".part",
) -> dict[str, int]:
    """Return bytes occupied by resumable partial shard downloads.

    The registered loop item identifies the final shard. The actual stat path
    identifies the partial file, which is distinct from the final artifact.
    """
    sizes = {str(name): int(size) for name, size in (expected_sizes or {}).items()}
    occupied: dict[str, int] = {}
    if not isinstance(stat_results, list):
        return occupied
    for entry in stat_results:
        if not isinstance(entry, dict):
            continue
        item = str(entry.get("item", ""))
        stat = entry.get("stat") if isinstance(entry.get("stat"), dict) else {}
        if not item or not stat.get("exists"):
            continue
        path = str(stat.get("path") or "")
        if not path.endswith(partial_suffix):
            continue
        base_name = Path(path).name[: -len(partial_suffix)] if partial_suffix else Path(path).name
        if base_name not in sizes:
            base_name = item
        size = int(stat.get("size") or 0)
        expected = sizes.get(base_name, size)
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


def digest_records_to_maps(
    digest_records: Any,
) -> dict[str, dict[str, Any]]:
    """Return the existence and checksum maps of digest records.

    The input is the list of JSON documents that the digest helper
    prints, one per file. Each document carries the name of the file, its
    digest and its size. A file that the helper could not read carries an
    ``error`` key instead of a digest, and it is reported as absent: a
    file that cannot be read is not a file that can be published.

    The maps have the same shape as the ones that ``model_shard_maps``
    returns for the results of the ``stat`` module, so that the two can
    be used by the same filters.
    """
    states: dict[str, bool] = {}
    checksums: dict[str, str | None] = {}
    if not isinstance(digest_records, list):
        return {"states": states, "checksums": checksums}
    for entry in digest_records:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("file", ""))
        digest = entry.get("sha256")
        error = entry.get("error")
        # A record that carries an error describes a file that could not
        # be read, and it is reported as absent.
        states[name] = bool(digest) and not error
        checksums[name] = digest if isinstance(digest, str) and digest else None
    return {"states": states, "checksums": checksums}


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


def _debian_version_key(version: str) -> tuple[Any, ...]:
    """Return a total-order Debian version key."""
    epoch = 0
    remainder = version
    if ":" in remainder:
        epoch_text, remainder = remainder.split(":", 1)
        epoch = int(epoch_text)
    upstream, separator, revision = remainder.partition("-")
    return (
        epoch,
        _debian_part_key(upstream),
        _debian_part_key(revision) if separator else (),
    )


def _debian_part_key(part: str) -> tuple[Any, ...]:
    """Return an orderable key for one Debian version component."""
    result: list[Any] = []
    for component in part.split("."):
        match = re.match(r"^(\d+)", component)
        if match:
            result.extend((1, int(match.group(1))))
        elif component.startswith("~"):
            result.append(-1)
        else:
            result.extend((0, component))
    return tuple(result)


def _dependency_version_satisfied(actual: str, operator: str, required: str) -> bool:
    """Return true when an installed version satisfies an APT constraint."""
    actual_key = _debian_version_key(actual)
    required_key = _debian_version_key(required)
    if operator == "=":
        return actual_key == required_key
    return actual_key >= required_key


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
            dependency_name = _dependency_name(dependency)
            actual = closure_versions.get(dependency_name)
            if actual is None:
                continue
            if not _dependency_version_satisfied(actual, operator, required):
                inconsistent_versions = True
                conflicts.append(dependency_name)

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
    "polystrata_service_gpu_before_inference",
    "polystrata_service_gpu_after_inference",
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


def sha256_map(lines: Any) -> dict[str, str]:
    """Map the base name of each file to its SHA-256, from `sha256sum` output.

    The output of `sha256sum` is one line per file, of the form
    ``<digest>  <path>``. The map is keyed by the **base name** of the
    path, because that is the name that the deployment's metadata uses
    for the artifact's files.

    A line that does not carry a digest is skipped: it is not a file's
    digest, and a digest that is not there must not become a fixture.
    """
    if not lines:
        return {}
    if isinstance(lines, str):
        lines = lines.splitlines()
    digests: dict[str, str] = {}
    for line in lines:
        match = re.match(r"^([0-9a-f]{64})\s+(.*)$", str(line).strip())
        if not match:
            continue
        digest, path = match.group(1), match.group(2)
        digests[os.path.basename(path)] = digest
    return digests


def environment_key_names(environ: Any) -> list[str]:
    """Return the names of the environment variables that are *set*.

    The input is either the raw content of ``/proc/<pid>/environ``, whose
    entries are NUL-separated and of the form ``NAME=VALUE``, or the
    output of the guest-side helper, whose lines are of the form
    ``NAME=present`` and ``NAME=absent``.

    Only the names of the variables that are actually set are returned, so
    that the caller can tell a set variable from an absent one. The
    *value* of a variable is never returned: in the first form it is cut
    off at the first ``=``, and in the second form there is none.

    A name whose state is ``absent`` is dropped, because the question the
    caller asks is "which of these keys are set", and an absent key is not
    one of them.
    """
    if environ is None:
        return []
    if isinstance(environ, bytes):
        text = environ.decode("utf-8", "replace")
    elif isinstance(environ, str):
        text = environ
    else:
        text = "\n".join(str(part) for part in environ)
    names: list[str] = []
    for entry in text.replace("\x00", "\n").split("\n"):
        name, separator, value = entry.partition("=")
        if not separator or not name:
            continue
        # The helper's own form carries the state in the value. The raw
        # form carries the value of the variable, and the two are told
        # apart by the state that only the helper ever writes.
        if value == "absent":
            continue
        if value == "present":
            names.append(name)
            continue
        names.append(name)
    return names


def environment_key_presence(
    wanted: list[str] | None,
    present: list[str] | None,
) -> list[list[str]]:
    """Report which of the wanted environment keys are set.

    The result is a list of ``[name, "present" | "absent"]`` pairs, one for
    each wanted key and in the order of the wanted list. Only the presence
    is reported: the value of a variable never reaches the evidence.
    """
    present_names = set(present or [])
    return [
        [name, "present" if name in present_names else "absent"]
        for name in (wanted or [])
    ]


def environment_path(base: str | None = None) -> str:
    """Return a PATH with the managed CUDA directory first."""
    current = base if base is not None else os.environ.get("PATH", "")
    return f"/usr/local/cuda-12.9/bin:{current}" if current else "/usr/local/cuda-12.9/bin"


def parse_lsblk_disk(lines: Any, columns: list[str] | None = None) -> list[dict[str, str]]:
    """Parse ``lsblk -P`` output into a list of per-device dictionaries.

    The column names are normalised to lower case, so that the keys are the
    same in the parser, in the selection and in the Jinja expressions. The
    values stay strings: the callers compare sizes and serial identifiers,
    and the parsing of the size belongs to the caller that knows the unit.
    """
    if isinstance(lines, str):
        lines = lines.splitlines()
    names = [str(name).strip().lower() for name in (columns or [])]
    devices: list[dict[str, str]] = []
    for line in lines or []:
        if not isinstance(line, str) or not line.strip():
            continue
        fields: dict[str, str] = {}
        for token in re.findall(r'([A-Z_]+)="([^"]*)"', line):
            fields[token[0].lower()] = token[1]
        if not fields:
            continue
        if not names:
            names = sorted(fields)
        devices.append({name: fields.get(name, "") for name in names})
    return devices


def disk_size_bytes(value: str | None) -> int:
    """Return the size in bytes of an ``lsblk`` size value.

    ``lsblk`` prints a size with a unit suffix. The unit is interpreted
    with binary multiples, because that is what the block device reports
    through ``BLOCK_SIZE`` and what the Proxmox API reports for the disk
    size.
    """
    text = (value or "").strip()
    if not text:
        return 0
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([KMGTPE]i?B?|B)?", text)
    if not match:
        return 0
    number = float(match.group(1))
    unit = (match.group(2) or "B").strip().upper().replace("IB", "I").replace("B", "")
    exponents = {"": 0, "K": 1, "M": 2, "G": 3, "T": 4, "P": 5, "E": 6}
    if unit not in exponents:
        return 0
    return int(number * (1024 ** exponents[unit]))


def disk_mountpoints(device: dict[str, Any]) -> list[str]:
    """Return the mount points of a block device as a list of paths.

    ``lsblk`` reports the column ``MOUNTPOINTS`` in the plural, and the
    parser normalises the column names to lower case, so the parsed key is
    ``mountpoints``. The value is a space separated list of paths, because
    a device can be mounted at more than one place.

    The singular ``mountpoint`` key is accepted as well, so that a caller
    that assembles a device by hand keeps working. The singular key was
    the original defect: the parser never produces it, so a check that
    reads only the singular key silently observes an empty mount and
    accepts a disk that is already mounted.
    """
    raw = device.get("mountpoints")
    if raw is None:
        raw = device.get("mountpoint")
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        entries = [str(item) for item in raw]
    else:
        entries = str(raw).split()
    return [entry.strip() for entry in entries if entry.strip()]


def model_disk_candidates(
    devices: Any,
    serial: str,
    minimum_bytes: int = 0,
    maximum_bytes: int = 0,
) -> list[dict[str, Any]]:
    """Select the whole disks whose serial matches the managed identifier.

    The selection is deliberately narrow. Only whole disks are considered,
    a partition is never a candidate, and the size must match the declared
    capacity within the tolerated range. A device that is mounted, holds a
    filesystem or carries a partition table is still returned, but it is
    reported with its state so that the caller can refuse to use it.

    The mount points of the device are reported under ``mountpoints``,
    which is the name that :func:`parse_lsblk_disk` produces, and under
    the singular ``mountpoint`` for the first of them.
    """
    wanted = (serial or "").strip()
    if not wanted:
        return []
    minimum = int(minimum_bytes or 0)
    maximum = int(maximum_bytes or 0)
    candidates: list[dict[str, Any]] = []
    for device in devices or []:
        if device.get("type") != "disk":
            continue
        if (device.get("serial") or "").strip() != wanted:
            continue
        size = disk_size_bytes(device.get("size"))
        if minimum and size < minimum:
            continue
        if maximum and size > maximum:
            continue
        mountpoints = disk_mountpoints(device)
        candidates.append(
            {
                "name": device.get("name", ""),
                "path": device.get("path", ""),
                "serial": (device.get("serial") or "").strip(),
                "size": device.get("size", ""),
                "size_bytes": size,
                "fstype": (device.get("fstype") or "").strip(),
                "uuid": (device.get("uuid") or "").strip(),
                "mountpoints": mountpoints,
                "mountpoint": mountpoints[0] if mountpoints else "",
            }
        )
    return candidates


def model_disk_mount_sources(raw: Any) -> dict[str, str]:
    """Return the mount sources of the guest, keyed by the mount target.

    ``findmnt`` reports the source device and the mount target of every
    mounted filesystem. The two are separated by whitespace, so the line is
    split into the source and the target.

    The mapping tells which device owns a mount target. The identity check
    needs it, because a mount target that is occupied by another device is
    not available for the model filesystem.
    """
    sources: dict[str, str] = {}
    if raw is None:
        return sources
    if isinstance(raw, dict):
        items = [(str(key), str(value)) for key, value in raw.items()]
    else:
        items = []
        entries = raw if isinstance(raw, (list, tuple, set)) else str(raw).splitlines()
        for entry in entries:
            text = str(entry).strip()
            if not text:
                continue
            parts = text.split(None, 1)
            if len(parts) == 2:
                items.append((parts[1].strip(), parts[0].strip()))
            else:
                items.append((text, ""))
    for target, source in items:
        target = target.strip()
        source = source.strip()
        if not target:
            continue
        if len(source) > 1 and source[0] == source[-1] and source[0] in "\"'":
            source = source[1:-1]
        sources[target] = source
    return sources


def model_disk_identity(
    candidates: Any,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assess whether exactly one unambiguous model disk was discovered.

    The contract is fail-closed: zero candidates and more than one
    candidate are both errors, and a candidate that is the root disk is
    never accepted.

    The mount state of the disk decides whether the disk is usable, and
    the disk is usable in exactly three situations:

    * a blank disk that is not mounted yet, so that the role may format it
      for the first time;
    * a disk that already holds the managed filesystem and is not mounted
      yet, so that the role may mount it again;
    * a disk that is mounted at the mount point that this role manages.

    An unmounted disk is therefore never refused on its own. The earlier
    contract refused every disk whose managed mount point was not mounted,
    which made a fresh guest fail before the role could create the
    filesystem and mount it, and which made an otherwise healthy disk
    impossible to recover by mounting it again.

    A mount is only acceptable when it is the mount point that this role
    manages. A disk that is mounted somewhere else is refused, because
    formatting it or mounting it again would corrupt data that another
    mount point is using. The mount point that this role manages is
    accepted, so that a repeat run over an already provisioned disk
    converges instead of failing.

    The mount point that this role manages must not be occupied by another
    device. The guest reports the source of every mount target, so a mount
    target that belongs to another device is refused even when the model
    disk itself is not mounted at all.

    The UUID of the filesystem is compared when one is required. A
    required UUID that the disk does not carry is a mismatch as well, so
    that a disk without a filesystem identity is never mounted in the
    place of the managed one.

    The observations are passed as a mapping in ``settings`` and not as
    keyword arguments. Ansible binds a mapping that is passed to a filter
    to the first positional parameter, so the mapping has to be the first
    parameter for the observations to arrive.
    """
    options: dict[str, Any] = dict(settings or {})
    root = str(options.get("root_device") or "").strip()
    expected_mount = str(options.get("expected_mount_point") or "").strip()
    expected_id = str(options.get("expected_uuid") or "").strip()
    mounted = {
        str(path).strip()
        for path in disk_mountpoints({"mountpoints": options.get("mounted_paths")})
        if str(path).strip()
    }
    sources = model_disk_mount_sources(options.get("mounted_sources"))
    found = list(candidates or [])
    reasons: list[str] = []
    if not found:
        reasons.append("no disk carries the configured serial")
    if len(found) > 1:
        reasons.append(
            "more than one disk carries the configured serial: "
            + ", ".join(str(item.get("path")) for item in found)
        )
    device = found[0] if len(found) == 1 else {}
    path = str(device.get("path", "")).strip()
    mountpoints = disk_mountpoints(device) if device else []
    if device:
        if root and path == root:
            reasons.append("the discovered disk is the root disk")
        for mountpoint in mountpoints:
            if expected_mount and mountpoint == expected_mount:
                continue
            reasons.append(
                f"the discovered disk is mounted at {mountpoint}"
                + (
                    f" instead of {expected_mount}"
                    if expected_mount
                    else ""
                )
            )
        # The managed mount point must not be occupied by another device.
        # The guest reports the source of every mount target, so the owner
        # of the mount target is compared with the discovered disk.
        if expected_mount and expected_mount in sources:
            owner = sources.get(expected_mount, "").strip()
            if owner and owner != path:
                reasons.append(
                    f"the expected mount point {expected_mount} is occupied by "
                    f"{owner} instead of the discovered disk {path}"
                )
        # The UUID of the filesystem is the persistent identity of the
        # mount. A required UUID that the disk does not carry is a
        # mismatch as well, so a disk without a filesystem identity is
        # never mounted in the place of the managed one.
        if expected_id:
            actual_id = str(device.get("uuid") or "").strip()
            if not actual_id:
                reasons.append(
                    "the discovered disk carries no UUID, while the managed "
                    f"UUID {expected_id} is required"
                )
            elif actual_id != expected_id:
                reasons.append(
                    f"the discovered disk carries the UUID {actual_id} instead "
                    f"of the managed UUID {expected_id}"
                )
    return {
        "ok": not reasons,
        "reasons": reasons,
        "count": len(found),
        "device": device,
        "path": path,
        "mountpoints": mountpoints,
        "mounted": sorted(mounted),
        "mount_sources": sources,
    }


def model_disk_blank_state(
    partition_table: Any = False,
    signatures: Any = None,
    fstype: str | None = None,
    uuid: str | None = None,
) -> dict[str, Any]:
    """Assess whether a disk is blank enough to receive a filesystem.

    A disk is blank when it carries no partition table, no filesystem or
    other signature and no identifying UUID. The check is independent of
    the filesystem module, because the module cannot detect every existing
    data format.

    The partition table observation is the first positional argument, so
    that the role can pipe it into the filter.
    """
    found = [str(item).strip() for item in (signatures or []) if str(item).strip()]
    reasons: list[str] = []
    if partition_table:
        reasons.append("the disk carries a partition table")
    if found:
        reasons.append("the disk carries filesystem signatures: " + ", ".join(found))
    if (fstype or "").strip():
        reasons.append(f"the disk already holds a {fstype.strip()} filesystem")
    if (uuid or "").strip():
        reasons.append(f"the disk already carries the UUID {uuid.strip()}")
    return {
        "ok": not reasons,
        "reasons": reasons,
        "blank": not reasons,
        "partition_table": bool(partition_table),
        "signatures": found,
        "fstype": (fstype or "").strip(),
        "uuid": (uuid or "").strip(),
    }


def model_disk_mount_source(
    fstype: str | None = None,
    uuid: str | None = None,
    device: str | None = None,
) -> str:
    """Return the persistent mount source for the model filesystem.

    The filesystem UUID is the stable identifier: the device name of a
    virtio disk is a function of the enumeration order and must not be
    persisted. The UUID is only usable together with the filesystem type,
    because ``UUID=`` alone is ambiguous across filesystems.
    """
    if not (fstype or "").strip() or not (uuid or "").strip():
        return ""
    return f"UUID={uuid.strip()}"


def model_storage_state(
    blank: Any = None,
    partition_table: bool = False,
    signatures: Any = None,
    fstype: str | None = None,
    uuid: str | None = None,
    expected_fstype: str | None = None,
) -> dict[str, Any]:
    """Classify the model disk as blank, managed or foreign.

    The disk is *blank* when it carries no partition table, no signature and
    no filesystem, *managed* when it already holds exactly the filesystem
    that this role creates, and *foreign* in every other case. Only a blank
    disk may be formatted, and only a managed disk may be reused, so
    existing data is never destroyed and an already provisioned disk is
    preserved.

    The blank assessment is either passed in as the result of
    :func:`model_disk_blank_state` or computed from the raw observations.
    """
    if isinstance(blank, dict) and "blank" in blank:
        blank_state = blank
    else:
        blank_state = model_disk_blank_state(
            partition_table=partition_table,
            signatures=signatures,
            fstype=fstype,
            uuid=uuid,
        )
    expected = (expected_fstype or "").strip().lower()
    # The raw observations travel with the blank assessment, so that the
    # managed branch can evaluate them even when the assessment was piped
    # in from a previous filter.
    actual = str(blank_state.get("fstype", fstype or "")).strip().lower()
    observed_signatures = blank_state.get("signatures", signatures or [])
    observed_partition_table = bool(
        blank_state.get("partition_table", partition_table)
    )
    reasons: list[str] = []
    if blank_state["blank"]:
        return {
            "state": "blank",
            "ok": True,
            "format_required": True,
            "reuse": False,
            "reasons": [],
        }
    managed = bool(
        expected
        and actual == expected
        and not observed_partition_table
        and all(
            str(item).strip().lower() in {expected, f"{expected} partition"}
            for item in (observed_signatures or [])
            if str(item).strip()
        )
    )
    if managed:
        return {
            "state": "managed",
            "ok": True,
            "format_required": False,
            "reuse": True,
            "reasons": [],
        }
    for reason in blank_state["reasons"]:
        if reason.startswith("the disk already holds a "):
            continue
        reasons.append(reason)
    if not reasons:
        reasons.append(
            f"the disk holds a {actual or 'unknown'} filesystem that this role "
            f"does not manage (expected {expected or 'none'})"
        )
    return {
        "state": "foreign",
        "ok": False,
        "format_required": False,
        "reuse": False,
        "reasons": reasons,
    }



class FilterModule:
    """Ansible filter plugin entry point."""

    def filters(self) -> dict[str, Any]:
        return {
            "guest_agent_accepted": guest_agent_accepted,
            "memory_assessment": memory_assessment,
            "disk_assessment": disk_assessment,
            "installation_capacity_assessment": installation_capacity_assessment,
            "absolute_ancestors": absolute_ancestors,
            "deepest_existing_path": deepest_existing_path,
            "model_capacity_target": model_capacity_target,
            "partial_download_sizes": partial_download_sizes,
            "nvidia_gpu_rows": nvidia_gpu_rows,
            "pci_kernel_driver": pci_kernel_driver,
            "artifact_state": artifact_state,
            "model_artifacts_valid": model_artifacts_valid,
            "shard_validity_map": shard_validity_map,
            "model_shard_maps": model_shard_maps,
            "digest_records_to_maps": digest_records_to_maps,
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
            "sha256_map": sha256_map,
            "environment_key_names": environment_key_names,
            "environment_key_presence": environment_key_presence,
            "polystrata_environment_path": environment_path,
            "parse_lsblk_disk": parse_lsblk_disk,
            "disk_size_bytes": disk_size_bytes,
            "disk_mountpoints": disk_mountpoints,
            "model_disk_candidates": model_disk_candidates,
            "model_disk_identity": model_disk_identity,
            "model_disk_mount_sources": model_disk_mount_sources,
            "model_disk_blank_state": model_disk_blank_state,
            "model_disk_mount_source": model_disk_mount_source,
            "model_storage_state": model_storage_state,
        }
