#!/usr/bin/env python3
"""Hash a model shard once and remember the digest beside the file.

The two shards of the Qwen3.8 Q2_0 model are 66.4 GB. The SHA-256 of a
file is the only proof of its identity, but hashing the shards on every
run of the deployment costs several minutes of reading of the whole
model, and nothing about the model changes between two runs of the
deployment.

This helper therefore computes the digest of a file **once** and records
it *beside* the file, in a JSON document that carries the digest, the
size and the modification time of the file that the digest was computed
from. A later run reads that record instead of the file.

The record is a cache, and it is never trusted blindly. It is used only
when it describes the file that is actually in place: the size has to
match, and the modification time has to match as well. A file whose size
or whose modification time moved is hashed again, because those are the
only ways in which the bytes of a file can have changed.

The command is:

    python digest_cache.py digest --cache-dir DIR FILE [FILE ...]
    python digest_cache.py verify --cache-dir DIR --expected FILE=JSON FILE [FILE ...]

``digest`` prints one JSON object per file on the standard output, with
the keys ``file``, ``sha256``, ``size``, ``mtime`` and ``cached``, and
writes the record beside the file. A file that already carries a valid
record is not hashed again.

``verify`` reads the records and prints one JSON object per file, with
the keys ``file``, ``sha256``, ``size``, ``mtime``, ``cached``, ``valid``
and ``expected``. The ``valid`` key says whether the digest that the
record carries is the digest that the deployment expects.

The exit status is 0 when every file was handled and 1 when a file could
not be hashed or read.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any

CHUNK = 1024 * 1024


def digest_of(path: Path) -> str:
    """Return the SHA-256 of a file, read in chunks.

    The file is read in chunks so that a 37 GB shard does not have to be
    held in memory. The digest is the digest of the whole file.
    """
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def record_path(cache_dir: Path, path: Path) -> Path:
    """Return the path of the record of a file.

    The record lives in the cache directory and is named after the file
    that it describes, so that the record of a shard is found beside the
    other records of the same model.
    """
    return cache_dir / f"{path.name}.sha256.json"


def file_state(path: Path) -> dict[str, Any]:
    """Return the size and the modification time of a file."""
    info = path.stat()
    return {"size": int(info.st_size), "mtime": int(info.st_mtime)}


def read_record(cache_dir: Path, path: Path) -> dict[str, Any] | None:
    """Return the record of a file, or None when there is none.

    A record that cannot be parsed is treated as no record at all: it is
    the evidence of an interrupted write, and the file is hashed again.
    """
    record = record_path(cache_dir, path)
    try:
        document = json.loads(record.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(document, dict):
        return None
    return document


def record_matches(record: dict[str, Any] | None, path: Path) -> bool:
    """Say whether a record describes the file that is in place.

    The size and the modification time have to match. The size alone is
    not enough, because a file can be replaced by another one of the
    same size, and the modification time is what distinguishes the two.
    """
    if not record:
        return False
    digest = record.get("sha256")
    if not isinstance(digest, str) or len(digest) != 64:
        return False
    try:
        state = file_state(path)
    except OSError:
        return False
    return record.get("size") == state["size"] and record.get("mtime") == state["mtime"]


def write_record(cache_dir: Path, path: Path, digest: str) -> dict[str, Any]:
    """Write the record of a file and return it."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    state = file_state(path)
    document = {
        "file": path.name,
        "sha256": digest,
        "size": state["size"],
        "mtime": state["mtime"],
    }
    target = record_path(cache_dir, path)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(document, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, target)
    return document


def command_digest(cache_dir: Path, files: list[Path]) -> int:
    """Print the digest of every file and record it beside the file."""
    status = 0
    for path in files:
        if not path.exists():
            json.dump({"file": path.name, "error": "absent"}, sys.stdout, sort_keys=True)
            sys.stdout.write("\n")
            status = 1
            continue
        record = read_record(cache_dir, path)
        if record_matches(record, path):
            # The file was already proved and it did not change, so its
            # digest is read from the record instead of the 37 GB.
            document = {
                "file": path.name,
                "sha256": record["sha256"],
                "size": record["size"],
                "mtime": record["mtime"],
                "cached": True,
            }
        else:
            written = write_record(cache_dir, path, digest_of(path))
            document = dict(written)
            document["cached"] = False
        json.dump(document, sys.stdout, sort_keys=True)
        sys.stdout.write("\n")
    return status


def command_verify(
    cache_dir: Path, expected: dict[str, str], files: list[Path]
) -> int:
    """Print the digest of every file and say whether it is the expected one."""
    status = 0
    for path in files:
        record = read_record(cache_dir, path)
        if not record_matches(record, path):
            # The record does not describe the file that is in place, so
            # the digest of the file is computed again.
            if not path.exists():
                json.dump(
                    {"file": path.name, "error": "absent", "valid": False},
                    sys.stdout,
                    sort_keys=True,
                )
                sys.stdout.write("\n")
                status = 1
                continue
            record = write_record(cache_dir, path, digest_of(path))
        digest = record.get("sha256", "")
        wanted = expected.get(path.name, "")
        valid = bool(wanted) and digest == wanted
        if not valid:
            status = 1
        json.dump(
            {
                "file": path.name,
                "sha256": digest,
                "size": record.get("size"),
                "mtime": record.get("mtime"),
                "cached": True,
                "valid": valid,
                "expected": wanted,
            },
            sys.stdout,
            sort_keys=True,
        )
        sys.stdout.write("\n")
    return status


def read_expectations(path: Path) -> dict[str, str]:
    """Return the expectations of a document.

    The document maps the name of every file to its pinned digest. The
    deployment writes it, so that the argument list of the command
    carries no JSON document with a space in it.
    """
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(
            f"the expectations at {path} could not be read: {error}"
        ) from error
    if not isinstance(document, dict):
        raise ValueError(f"the expectations at {path} are not a JSON object")
    expectations: dict[str, str] = {}
    for name, digest in document.items():
        if not isinstance(digest, str) or not digest:
            raise ValueError(
                f"the expectation for {name!r} carries no digest"
            )
        expectations[str(name)] = digest
    return expectations


def parse_expected(pairs: list[str]) -> dict[str, str]:
    """Parse the `FILE=JSON` pairs of the expected digests.

    The value of a pair is a JSON document, and the digest is its
    `sha256` key. A pair whose value is not a JSON document with that
    key is refused, so that a mistyped expectation is never mistaken
    for a match.
    """
    expected: dict[str, str] = {}
    for pair in pairs:
        name, _, raw = pair.partition("=")
        if not name or not raw:
            raise ValueError(f"the expectation {pair!r} is not FILE=JSON")
        try:
            document = json.loads(raw)
        except ValueError as error:
            raise ValueError(
                f"the expectation for {name!r} is not a JSON document: {error}"
            ) from error
        if not isinstance(document, dict) or "sha256" not in document:
            raise ValueError(
                f"the expectation for {name!r} carries no 'sha256' key"
            )
        expected[name] = str(document["sha256"])
    return expected


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("digest", "verify"))
    parser.add_argument("--cache-dir", required=True)
    parser.add_argument("--expected", action="append", default=[])
    parser.add_argument("--expectations")
    parser.add_argument("files", nargs="+")
    arguments = parser.parse_args()
    cache_dir = Path(arguments.cache_dir)
    files = [Path(name) for name in arguments.files]
    try:
        if arguments.command == "digest":
            return command_digest(cache_dir, files)
        expected = parse_expected(arguments.expected)
        if arguments.expectations:
            # The document of the expectations and the expectations of the
            # command line are merged, and the command line wins.
            document = read_expectations(Path(arguments.expectations))
            document.update(expected)
            expected = document
        return command_verify(cache_dir, expected, files)
    except ValueError as error:
        print(f"digest_cache: {error}", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"digest_cache: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
