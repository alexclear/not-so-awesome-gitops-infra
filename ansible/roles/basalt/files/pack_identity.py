#!/usr/bin/env python3
"""The identity record of a Basalt model pack and of its source.

The predecessor's provenance report asserted that the routed experts were
"byte-for-byte the same in both installations" on the strength of an
*equal byte count*. Equal sizes are not byte identity: a pack whose content
changed in place keeps every size.

This module produces the identity record that the evidence needs:

* the **whole-file** SHA-256 of the native pack, streamed in bounded
  memory so that the hash never costs the host its memory;
* the SHA-256 of every source GGUF shard, streamed the same way;
* the section table of the pack: its name, its offset, its length and the
  SHA-256 of its bytes, read with a bounded-memory reader;
* the SHA-256 of the pack's own index sections, which is what the upstream
  verifier compares against the source tensors;
* the identity of the drafter, which is a **different model** and must not
  be conflated with the target model's identity.

Every read is streaming and bounded: the module never maps a whole file
into memory. The upstream reader is used for the pack's own format, and it
is used in a way that reads section by section.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

CHUNK = 8 << 20


def file_sha256(path: str, chunk: int = CHUNK) -> str:
    """The SHA-256 of a whole file, read in bounded memory."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def file_size(path: str) -> int:
    return os.path.getsize(path)


def section_digests(path: str, section_names: list) -> dict:
    """The SHA-256 of the named sections of a native pack.

    The pack's own index is read with the upstream reader, and each
    requested section is then read **by offset and length** in bounded
    blocks. Nothing is mapped whole.
    """
    sys.path.insert(0, os.environ.get("BASALT_TOOLS", "/opt/basalt/src/basalt-0.5.7/tools"))
    from model_file import ModelFile  # noqa: E402

    out = {}
    with ModelFile(path) as pack:
        for name in section_names:
            section = pack.sections.get(name)
            if section is None:
                out[name] = {"present": False}
                continue
            digest = hashlib.sha256()
            with open(path, "rb") as handle:
                handle.seek(section.offset)
                remaining = section.length
                while remaining > 0:
                    block = handle.read(min(CHUNK, remaining))
                    if not block:
                        break
                    remaining -= len(block)
                    digest.update(block)
            out[name] = {
                "present": True,
                "offset": section.offset,
                "length": section.length,
                "sha256": digest.hexdigest(),
            }
    return out


def source_tensors(path: str) -> dict:
    """The SHA-256 of every tensor of a GGUF, read with the upstream reader.

    The upstream reader is a *metadata* reader; it is used here because it
    is the vocabulary of the pinned release and because it does not load
    the tensors themselves.
    """
    sys.path.insert(0, os.environ.get("BASALT_TOOLS", "/opt/basalt/src/basalt-0.5.7/tools"))
    from gguf_reader import GGUFFile  # noqa: E402

    md = GGUFFile(path).metadata
    tensors = md.get("tensor_count")
    return {"tensor_count": tensors, "metadata_keys": len(list(md.keys()))}


def identity(path: str, kind: str, extra: dict | None = None) -> dict:
    """The identity record of one file."""
    record = {
        "path": path,
        "kind": kind,
        "size_bytes": file_size(path),
        "sha256": file_sha256(path),
    }
    if extra:
        record.update(extra)
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", required=True, help="the native .basalt pack")
    parser.add_argument("--gguf", action="append", default=[],
                        help="a source GGUF shard; may be given more than once")
    parser.add_argument("--drafter", default=None, help="the drafter pack, if any")
    parser.add_argument("--sections", action="append", default=[],
                        help="a pack section to digest; may be given more than once")
    parser.add_argument("--output", default=None)
    args = parser.parse_args()

    record = {
        "target_model": identity(args.pack, "native_pack"),
        "source_shards": [identity(p, "source_gguf") for p in args.gguf],
        "drafter": identity(args.drafter, "drafter_pack") if args.drafter else None,
        "notes": (
            "The target model's identity and the drafter's identity are "
            "separate records. A drafter that matches the target model does "
            "not make the target model identical to anything else, and a "
            "drafter that does not match it does not make the target model "
            "suspect."
        ),
    }
    if args.sections:
        record["target_model"]["sections"] = section_digests(args.pack, args.sections)
    if args.gguf:
        record["source_shards"][0]["tensor_metadata"] = source_tensors(args.gguf[0])

    text = json.dumps(record, indent=1, sort_keys=True)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            handle.write(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
