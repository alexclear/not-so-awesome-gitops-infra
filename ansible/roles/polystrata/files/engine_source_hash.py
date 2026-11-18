#!/usr/bin/env python3
"""Print the fingerprint of the engine source of a PolyStrata checkout.

The upstream `setup.py` writes the fingerprint of the files that the
compiled engine is built from into `engine-poly/BUILD.json`, under the
key `src`. It rebuilds the engine when that fingerprint no longer
matches the checkout, because the engine would otherwise run code that
the checkout no longer has.

The deployment has to know the same thing before it calls the upstream
procedure: an engine that was compiled from an older revision of the
source carries the old kernels, so the deployment must not treat it as
ready. This script computes the fingerprint of the current checkout with
the upstream's own function, so that the two can never disagree.

    python engine_source_hash.py /opt/polystrata

The output is the fingerprint on the standard output. The exit status is
0 when the fingerprint could be computed and 1 when it could not.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def load_setup(root: Path):
    """Import the upstream `setup.py` of the checkout without running it."""
    path = root / "setup.py"
    spec = importlib.util.spec_from_file_location("polystrata_setup", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"the upstream setup.py is missing: {path}")
    module = importlib.util.module_from_spec(spec)
    # The upstream dataclasses need the module to be registered before
    # they are created, so it is put into sys.modules first.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: engine_source_hash.py CHECKOUT", file=sys.stderr)
        return 2
    root = Path(sys.argv[1]).resolve()
    if not (root / "setup.py").is_file():
        print(f"the checkout has no setup.py: {root}", file=sys.stderr)
        return 1
    try:
        setup = load_setup(root)
    except Exception as error:  # noqa: BLE001 - the reason is printed
        print(f"the upstream setup.py could not be loaded: {error}", file=sys.stderr)
        return 1
    try:
        fingerprint = setup.source_hash(setup.ENGINE_SOURCES)
    except Exception as error:  # noqa: BLE001 - the reason is printed
        print(f"the engine source fingerprint could not be computed: {error}", file=sys.stderr)
        return 1
    print(fingerprint)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())