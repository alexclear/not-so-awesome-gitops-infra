#!/usr/bin/env python3
"""Hash a model shard once and remember the digest beside the file.

The two shards of the Qwen3.8 Q2_0 model are 66.4 GB. The SHA-256 of a
file is the only proof of its identity, but hashing the shards on every
run of the deployment costs several minutes of reading of the whole
model, and nothing about the model changes between two runs of the
deployment.

This helper therefore computes the digest of a file **once** and records
it *beside* the file, in a JSON document that carries the digest and the
identity of the file that the digest was computed from. A later run reads
that record instead of the file.

The record is a cache, and it is never trusted blindly. It is used only
when it describes the file that is actually in place, and the identity is
the full metadata of the file: the device and the inode it lives on, its
size, its modification time and its status-change time, both with
nanosecond resolution, and its canonical path.

The size and the modification time alone are **not** an identity. They
were the identity of the first version of this helper, and they are not
enough:

* the modification time was truncated to whole seconds, so a file that
  was rewritten inside the same second kept the time of the record;
* a file that is rewritten with the same length and whose modification
  time is restored afterwards is indistinguishable from the file that
  was recorded, and its bytes can be anything at all.

Both together produce a cache that certifies modified bytes as valid: the
helper reads the digest of the old file out of the record, compares it
with the pinned digest and reports a match, while the file on the disk is
a different one. The status-change time cannot be restored with
``os.utime``, and the inode cannot be restored at all, so the identity
above tells the two apart.

The metadata is read **before** the file is hashed and **after** it was
hashed. A file that changed while it was being read is not described by
the digest that was computed from it, and the helper refuses it instead
of recording a digest that belongs to no state of the file.

The identity that the digest was computed from is the one that is
recorded. The helper does not read the metadata again when it writes the
record, and it refuses to write it when the file moved between the
hashing and the writing. A record therefore always describes the bytes
that were hashed, and a file that was replaced in between is never
described by the digest of its predecessor.

The metadata of a file is not a cryptographic proof of its content. It
is enough to detect an ordinary local modification, an interrupted
download or a replaced file, and it is what makes the cache worth
having. A guarantee against an arbitrary mutation of the bytes needs
either an independently protected immutable artifact or a fresh content
hash, and neither is a cache.

The command is:

    python digest_cache.py digest --cache-dir DIR FILE [FILE ...]
    python digest_cache.py verify --cache-dir DIR --expected FILE=JSON FILE [FILE ...]

``digest`` prints one JSON object per file on the standard output, with
the keys ``file``, ``sha256``, ``size``, ``mtime``, ``mtime_ns`` and
``cached``, and writes the record beside the file. A file that already
carries a valid record is not hashed again.

``verify`` reads the records and prints one JSON object per file, with
the keys ``file``, ``sha256``, ``size``, ``mtime``, ``mtime_ns``,
``cached``, ``valid`` and ``expected``. The ``valid`` key says whether
the digest that the record carries is the digest that the deployment
expects.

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


class UnstableFile(OSError):
    """Raised when a file changed while it was being hashed.

    The digest of such a file describes no state of it: the bytes that
    were read belong to one version of the file and the metadata that
    was read belongs to another one. Recording it would let the cache
    certify a file that never existed.
    """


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
    """Return the identity of a file.

    The identity is the metadata that says *which* file is in place: the
    device and the inode it lives on, its size, its modification time and
    its status-change time, both with nanosecond resolution, and its
    canonical path.

    The times are read in nanoseconds. The whole-second truncation of
    ``st_mtime`` is what let a file that was rewritten inside the same
    second keep the time of the record. The status-change time cannot be
    set by ``os.utime``, and the inode is a new one for every file that is
    created, so neither of them can be forged by restoring the
    modification time of another file.
    """
    info = path.stat()
    return {
        "path": str(path.resolve()),
        "dev": int(info.st_dev),
        "ino": int(info.st_ino),
        "size": int(info.st_size),
        "mtime": int(info.st_mtime),
        "mtime_ns": int(info.st_mtime_ns),
        "ctime_ns": int(info.st_ctime_ns),
    }


def identity_matches(record: dict[str, Any], state: dict[str, Any]) -> bool:
    """Say whether a record describes the file whose state is given.

    Every field of the identity has to match. A record that carries an
    older identity, or one that was written by a version of this helper
    that only knew the size and the second-resolution modification time,
    describes no file that is in place, so it is never used.
    """
    return all(
        record.get(key) == state[key]
        for key in ("path", "dev", "ino", "size", "mtime", "mtime_ns", "ctime_ns")
    )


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

    The size and the modification time are not enough on their own: a
    file can be replaced by another one of the same size whose
    modification time was restored afterwards, and the cache would then
    certify the bytes of the old file for the new one. The identity of
    the file is compared instead, and it carries the inode, the device
    and the two timestamps of the file that the digest was computed
    from.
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
    return identity_matches(record, state)


def write_record(
    cache_dir: Path, path: Path, digest: str, state: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Write the record of a file and return it.

    The state is the identity that the digest was computed from, and the
    caller passes the identity that it verified itself. The record
    therefore describes the bytes that were hashed, and not a later state
    of the file: a file that is replaced between the hashing and the
    writing of the record would otherwise be described by the digest of
    its predecessor.

    The identity is read again before the record is written, and the
    writing is refused when it moved. A record that describes a file that
    is no longer in place is the evidence of a race, and it must not be
    written.
    """
    if state is None:
        state = file_state(path)
    current = file_state(path)
    if current != state:
        raise UnstableFile(
            f"the file {path} changed before its digest could be recorded"
        )
    cache_dir.mkdir(parents=True, exist_ok=True)
    document = {
        "file": path.name,
        "sha256": digest,
        **state,
    }
    target = record_path(cache_dir, path)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(document, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, target)
    return document


def digest_of_stable_file(path: Path) -> tuple[str, dict[str, Any]]:
    """Return the SHA-256 of a file that did not change while it was read.

    The metadata of the file is read before the digest is computed and
    again after it. A file that moved between the two reads describes no
    single state, so the digest that was computed from it belongs to
    neither of them and must not be recorded.

    The file is read in chunks, so that a 37 GB shard does not have to be
    held in memory.
    """
    before = file_state(path)
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    after = file_state(path)
    if before != after:
        raise UnstableFile(
            f"the file {path} changed while it was being hashed"
        )
    return digest.hexdigest(), before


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
                "mtime_ns": record["mtime_ns"],
                "cached": True,
            }
        else:
            try:
                digest, state = digest_of_stable_file(path)
            except UnstableFile as error:
                json.dump(
                    {"file": path.name, "error": "unstable"},
                    sys.stdout,
                    sort_keys=True,
                )
                sys.stdout.write("\n")
                print(f"digest_cache: {error}", file=sys.stderr)
                status = 1
                continue
            try:
                written = write_record(cache_dir, path, digest, state)
            except UnstableFile as error:
                json.dump(
                    {"file": path.name, "error": "unstable"},
                    sys.stdout,
                    sort_keys=True,
                )
                sys.stdout.write("\n")
                print(f"digest_cache: {error}", file=sys.stderr)
                status = 1
                continue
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
            try:
                digest, state = digest_of_stable_file(path)
            except UnstableFile as error:
                json.dump(
                    {"file": path.name, "error": "unstable", "valid": False},
                    sys.stdout,
                    sort_keys=True,
                )
                sys.stdout.write("\n")
                print(f"digest_cache: {error}", file=sys.stderr)
                status = 1
                continue
            try:
                record = write_record(cache_dir, path, digest, state)
            except UnstableFile as error:
                json.dump(
                    {"file": path.name, "error": "unstable", "valid": False},
                    sys.stdout,
                    sort_keys=True,
                )
                sys.stdout.write("\n")
                print(f"digest_cache: {error}", file=sys.stderr)
                status = 1
                continue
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
                "mtime_ns": record.get("mtime_ns"),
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
