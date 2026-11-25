#!/usr/bin/env python3
"""Verify that the review bundle is complete and self-consistent.

The ACT requires that the bundle be verified to contain the implementation
files **before** publication, and that repetitive raw benchmark JSON not
consume the whole digest budget. This script checks both.

It exits non-zero when the bundle is not publishable.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BUNDLE = os.path.join(HERE, "bundle")

# The implementation files the bundle must contain.
REQUIRED = [
    "implementation/harness.py",
    "implementation/promptlib.py",
    "implementation/make_suite.py",
    "implementation/memguard.py",
    "implementation/pack_identity.py",
    "implementation/basalt_ready_patch.py",
    "implementation/cancel_probe.py",
    "implementation/compare.py",
    "implementation/activate_basalt.sh",
    "implementation/basalt_watchdog.sh",
    "implementation/verify_pack_full.sh",
    "implementation/build_pack.sh",
    "implementation/verify_pack.sh",
    "implementation/agentic.py",
    "implementation/collect.py",
    "role/basalt/defaults/main.yml",
    "role/basalt/tasks/main.yml",
    "role/basalt/tasks/activate.yml",
    "role/basalt/templates/basalt.service.j2",
    "role/basalt/templates/basalt_config.json.j2",
    "role/basalt.yml",
    "role/basalt_activate.yml",
    "tests/test_basalt_harness_corr01.py",
    "tests/test_basalt_corr01_role.py",
    "tests/test_basalt_role.py",
    "evidence/01-predecessor-counter-audit.json",
    "evidence/10-exit-report.md",
    "results/comparison.json",
    "results/per-repetition-counters.json",
    "results/repro-legacy.json",
    "results/repro-fixed.json",
    "results/cancel-probe-basalt.json",
]

# The bundle's own digest budget.
MAX_BYTES = 16 * 1024 * 1024


def sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main() -> int:
    problems = []

    if not os.path.isdir(BUNDLE):
        print("the bundle directory is missing", file=sys.stderr)
        return 1

    missing = [name for name in REQUIRED if not os.path.isfile(os.path.join(BUNDLE, name))]
    if missing:
        problems.append("missing files: %s" % missing)

    # The bundle's own manifest must verify.
    manifest = os.path.join(BUNDLE, "SHA256SUMS")
    if not os.path.isfile(manifest):
        problems.append("the bundle has no SHA256SUMS")
    else:
        bad = []
        count = 0
        with open(manifest, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                digest, _, name = line.partition("  ")
                name = name.lstrip("*")
                path = os.path.join(BUNDLE, name)
                if not os.path.isfile(path):
                    path = os.path.join(BUNDLE, os.path.basename(name))
                count += 1
                if not os.path.isfile(path):
                    bad.append("%s (absent)" % name)
                elif sha256(path) != digest:
                    bad.append("%s (digest)" % name)
        if bad:
            problems.append("the manifest does not verify: %s" % bad)
        print("manifest: %d entries verified" % count)

    total = 0
    for root, _dirs, files in os.walk(BUNDLE):
        for name in files:
            total += os.path.getsize(os.path.join(root, name))
    print("bundle size: %d bytes (%.1f MiB)" % (total, total / 1048576.0))
    if total > MAX_BYTES:
        problems.append("the bundle exceeds its %d byte budget" % MAX_BYTES)

    # The compactness requirement: the raw JSON must not dominate.
    raw = 0
    for root, _dirs, files in os.walk(os.path.join(BUNDLE, "results")):
        for name in files:
            raw += os.path.getsize(os.path.join(root, name))
    share = (raw / total * 100.0) if total else 0.0
    print("raw results share: %.1f %%" % share)
    if share > 60.0:
        problems.append("the raw results consume %.1f %% of the bundle" % share)

    if problems:
        for problem in problems:
            print("PROBLEM: " + problem, file=sys.stderr)
        return 1
    print("the bundle is publishable")
    return 0


if __name__ == "__main__":
    sys.exit(main())
