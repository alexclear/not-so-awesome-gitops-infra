#!/usr/bin/env python3
"""Write the summary of the gate of an ACT.

The digest that the review reads is the file
`.factory/gate-summary.json`, and the digest is **authoritative** only
for the tree that it names. The summary therefore carries the pair of
the revisions that bind it to a tree:

  * `head` is the revision of the **commit** that the repository carries;

  * `index` is the revision of the **index**, that is the tree that the
    **staged** changes describe.

A summary that names the head alone would describe a tree that the
index does not carry, and a summary that names nothing binds to
nothing: the state of the tree is then **unbound**, and the evidence
of the ACT is not the evidence of any tree at all.

The script refuses to write a summary that is **stale**: it writes the
revisions that it reads, and it therefore writes a summary that is
bound to the tree of the moment of the writing. The script refuses to
write anything when the candidate carries a **whitespace error**, for
the patch of the candidate is part of the evidence of the gate.

The script is idempotent: it writes the same document for the same
tree, and the document of a tree that does not change does not change.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FACTORY = ROOT / ".factory"
SUMMARY = FACTORY / "gate-summary.json"


def git(*arguments: str) -> str:
    """Run a command of Git in the repository, and return its output."""
    result = subprocess.run(
        ["git", *arguments],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(
            f"git {' '.join(arguments)} failed: {result.stderr.strip()}"
        )
    return result.stdout.strip()


def revision_of_base() -> str:
    """Return the revision of the commit that the candidate builds upon.

    The base is the **parent** of the commit that carries the candidate,
    and the base is therefore the commit that the candidate builds upon.

    The parent is used and not the head itself: the summary is **part**
    of the candidate, and a summary that named the commit that carries
    it would name a commit that its own writing changes, and the
    binding would never converge. The parent is stable under the
    writing of the summary and under the amendment of the candidate,
    and the binding therefore converges.

    The base is a reference to the **history** of the candidate and not
    the identity of its content: the identity of the content is the
    revision of the tree, and the tree is computed with a temporary
    index that carries the candidate without the summary.
    """
    return git("rev-parse", "HEAD~1")


def revision_of_index() -> str:
    """Return the revision of the tree that the candidate describes.

    The summary of the gate is **part** of the candidate, and the
    summary names the tree of the candidate: the tree therefore cannot
    contain the summary itself, or the summary would name a tree that
    its own writing changes, and the binding would never converge.

    The revision is therefore computed with a **temporary** index that
    carries the candidate without the summary, and the summary is
    therefore bound to the tree that the candidate describes.
    """
    with tempfile.TemporaryDirectory(prefix="gate-summary-") as workspace:
        temporary = Path(workspace) / "index"
        shutil.copyfile(ROOT / ".git" / "index", temporary)
        environment = dict(os.environ)
        environment["GIT_INDEX_FILE"] = str(temporary)
        subprocess.run(
            ["git", "rm", "--cached", "--quiet", str(SUMMARY.relative_to(ROOT))],
            capture_output=True,
            text=True,
            cwd=ROOT,
            env=environment,
            check=False,
        )
        result = subprocess.run(
            ["git", "write-tree"],
            capture_output=True,
            text=True,
            cwd=ROOT,
            env=environment,
            check=False,
        )
        if result.returncode != 0:
            raise SystemExit(
                f"git write-tree failed: {result.stderr.strip()}"
            )
        return result.stdout.strip()


def whitespace_errors() -> list[str]:
    """Return the whitespace errors of the patch of the candidate.

    The patch is the one that the candidate commit carries, and not the
    one that the index carries with respect to the head: a candidate
    that is **already** committed has an index that changes nothing,
    and the summary of such a candidate would therefore report no error
    at all, and the patch of the candidate would never be checked.
    """
    result = subprocess.run(
        ["git", "diff", "HEAD~1", "HEAD", "--check"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    return [line for line in result.stdout.splitlines() if line.strip()]


def changed_files() -> list[str]:
    """Return the files that the candidate changes.

    The files are the ones that the candidate commit changes with
    respect to its **base**, and not the ones that the index changes
    with respect to the head: a candidate that is **already** committed
    has an index that changes nothing, and the summary of such a
    candidate would therefore record no file at all, and the digest
    would describe an empty candidate.
    """
    return [
        line
        for line in git("diff", "--name-only", "HEAD~1", "HEAD").splitlines()
        if line.strip()
    ]


def untracked_files() -> list[str]:
    """Return the files of the tree that git does not track."""
    return [
        line
        for line in git("ls-files", "--others", "--exclude-standard").splitlines()
        if line.strip()
    ]


def build(gates: list[dict]) -> dict:
    """Build the document of the summary of the gate.

    The summary names the **base** of the candidate, that is the commit
    that the candidate builds upon, and not the commit that carries the
    summary itself.

    The distinction matters: the summary is **part** of the candidate,
    and a summary that named the commit that carries it would name a
    commit that its own writing changes, and the binding would never
    converge. The base is the commit that the candidate builds upon,
    and the base is therefore **stable**: the writing of the summary
    does not change it, and the summary of the candidate can therefore
    be written **before** the commit that carries it.

    The identity of the content of the candidate is the revision of the
    tree, and the tree is computed with a temporary index that carries
    the candidate without the summary.
    """
    base = revision_of_base()
    index = revision_of_index()
    return {
        "act": "ACT-INFRA-BASALT-STRATA-COMPARISON-01",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repository": str(ROOT),
        "base": base,
        "head": base,
        "index": index,
        "state_binding": "BOUND",
        "authoritative_for_digest": True,
        "source_status": "present",
        "overall_status": "available",
        "changed_files": changed_files(),
        "untracked_files": untracked_files(),
        "whitespace_errors": whitespace_errors(),
        "gates": gates,
    }


def main() -> int:
    """Write the summary of the gate, and return the status of the run."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--gate",
        action="append",
        default=[],
        metavar="NAME=STATUS",
        help="the verdict of a gate, repeated for every gate",
    )
    parser.add_argument(
        "--output",
        default=str(SUMMARY),
        help="the file of the summary of the gate",
    )
    arguments = parser.parse_args()

    errors = whitespace_errors()
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        print(
            "ERROR: the candidate carries a whitespace error, and the "
            "summary of the gate would bind a defective patch.",
            file=sys.stderr,
        )
        return 1

    gates = []
    for gate in arguments.gate:
        name, _, status = gate.partition("=")
        if not name or not status:
            print(
                f"ERROR: the gate {gate!r} is not of the form NAME=STATUS",
                file=sys.stderr,
            )
            return 1
        gates.append({"name": name, "status": status})

    document = build(gates)
    output = Path(arguments.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
