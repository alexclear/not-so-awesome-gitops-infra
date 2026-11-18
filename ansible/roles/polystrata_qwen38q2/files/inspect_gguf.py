#!/usr/bin/env python3
"""Print the metadata of a GGUF file as JSON.

The reader is the upstream one, `tools/gguf_reader.py` of the pinned
PolyStrata revision. It reads the header of the file only, so the
metadata is proved without reading the whole artifact.

    python inspect_gguf.py /srv/polystrata-data/models/.../model.gguf

The output is one JSON object on the standard output. The keys that the
deployment asserts on are:

    general.architecture              the architecture, e.g. "qwen35moe"
    general.file_type                 the GGML file type, e.g. 10
    general.quantization_version      the quantization version
    general.size_label                the parameter count, e.g. "35B-A3B"
    <architecture>.nextn_predict_layers
                                      the number of embedded MTP (nextn)
                                      layers, absent when the file has no
                                      MTP block
    nextn_tensor_count                the number of nextn.* tensors
"""
from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

ROOT = Path("/opt/polystrata")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: inspect_gguf.py FILE", file=sys.stderr)
        return 2
    sys.path.insert(0, str(ROOT / "tools"))
    try:
        from gguf_reader import GGUFFile  # noqa: PLC0415
    except ImportError as error:
        print(f"the upstream GGUF reader is missing: {error}", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    try:
        gguf = GGUFFile(path)
    except (OSError, ValueError, struct.error) as error:
        # A truncated file fails with struct.error, a file that is not a GGUF
        # at all fails with ValueError. Both are a rejected artifact.
        print(f"{path}: not a readable GGUF: {error}", file=sys.stderr)
        return 1
    metadata = {str(key): value for key, value in gguf.metadata.items()}
    metadata["nextn_tensor_count"] = sum(
        1 for tensor in gguf.tensors if "nextn." in tensor.name
    )
    json.dump(metadata, sys.stdout, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
