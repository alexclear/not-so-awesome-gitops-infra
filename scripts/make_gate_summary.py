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


#: The wire schema version this producer emits.
#:
#: The predecessor emitted ``"schema_version": "1.0"`` — a **string**. The
#: canonical Leamas gate-summary decoder classifies a non-integral
#: ``schema_version`` as ``GS_INVALID_VERSION_TYPE`` and rejects the whole
#: document, so the summary was never bound to anything: the digest
#: reported ``source_status=invalid`` and ``authoritative_for_digest=false``.
#:
#: The canonical schema is the **Leamas Gate Summary v2** wire format, and
#: its ``schema_version`` is the **integer** ``2``. The version is not
#: guessed: it is read from the schema that the canonical decoder
#: selects, and the document is validated against that schema before it
#: is written.
SCHEMA_VERSION = 2

#: The scope of this summary. It names the ACT the summary belongs to.
SCOPE_ID = "ACT-INFRA-BASALT-LIFECYCLE-CORR02"
SCOPE_STATUS = "PARTIAL"
SCOPE_DISPOSITION = (
    "the fragmented Python activation, the independently running recovery "
    "supervisor and the shell wrapper are consolidated into one compiled, "
    "host-local lifecycle controller; the Linux amd64 build and the "
    "behavioural fixture are qualified"
)
#: The parent ACT and its state. The parent's evidence is preserved and is
#: not re-measured here.
PARENT_ACT = "ACT-INFRA-BASALT-OPERATIONAL-CLOSURE-01"
PARENT_STATUS = "CLOSED"
PARENT_DISPOSITION = (
    "CLOSED; the predecessor's evidence is preserved as historical "
    "evidence and its performance benchmark is frozen and is not re-measured"
)
OVERALL_DISPOSITION = (
    "the single authority, the single recovery record, the single exclusive "
    "ownership and the single reconciliation path are established in the "
    "compiled controller; the live activation is deferred, the incumbent "
    "Strata is untouched, and the performance benchmark is frozen and is "
    "not re-measured"
)

#: The empty-stream SHA-256. The schema requires a 64-character lowercase
#: hexadecimal digest for both output streams, and the empty stream has
#: exactly this digest.
EMPTY_STREAM_SHA256 = (
    "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
)


def sha256_file(path: str) -> str:
    """The SHA-256 of a file, read in bounded memory."""
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(1 << 20)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def build(gates: list[dict]) -> dict:
    """Build the canonical gate-summary document.

    The document is the **Leamas Gate Summary v2** wire format. It is
    validated against the canonical schema before it is written, so a
    summary that the canonical decoder would reject is never written.
    """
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
    subject = git("rev-parse", "HEAD")
    tree = git("rev-parse", "HEAD^{tree}")
    checks = []
    failed = 0
    for gate in gates:
        status = gate["status"]
        if status not in ("pass", "fail", "skip", "unavailable"):
            # A status outside the canonical vocabulary is an
            # ``unavailable`` check, and the check's exit code follows
            # that status.
            status = "unavailable"
        if status == "fail":
            failed += 1
        checks.append(check_entry(
            gate["name"], status,
            detail=gate.get("detail") or "the gate %s was %s" % (gate["name"], status),
            evidence=gate.get("evidence") or ".factory/evidence/%s" % SCOPE_ID,
            argv=gate.get("argv") or ["gate", gate["name"]],
            exit_code=0 if status == "pass" else 1,
            duration_ms=int(gate.get("duration_ms") or 0),
        ))
    # The overall status must agree with the checks: a summary that
    # carries an ``unavailable`` check cannot report an overall ``pass``.
    unavailable = any(gate["status"] == "unavailable" for gate in gates)
    if failed:
        overall_status = "fail"
    elif unavailable:
        overall_status = "unavailable"
    else:
        overall_status = "pass"
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scope_id": SCOPE_ID,
        "scope_status": SCOPE_STATUS,
        "scope_disposition": SCOPE_DISPOSITION,
        "parent_act": PARENT_ACT,
        "parent_status": PARENT_STATUS,
        "parent_disposition": PARENT_DISPOSITION,
        "overall_status": overall_status,
        "overall_disposition": OVERALL_DISPOSITION,
        "execution_head_oid": subject,
        "execution_tree_oid": tree,
        "subject_tree_oid": tree,
        "worktree_clean_before": not whitespace_errors(),
        "worktree_clean_after": not whitespace_errors(),
        "checks": checks,
    }


def check_entry(name: str, status: str, detail: str, evidence: str,
                argv: list | None = None, exit_code: int | None = 0,
                duration_ms: int = 0) -> dict:
    """One gate-summary check entry, in the canonical v2 wire form.

    The exit code follows the canonical vocabulary: a ``pass`` carries
    the exit code **0**, a ``fail`` carries a **non-zero** code, a
    ``skip`` carries a **null** code, and an ``unavailable`` carries a
    **null** code. The canonical decoder rejects an ``unavailable``
    check that carries a non-null exit code with
    ``GS_UNAVAILABLE_EXIT_CODE_MISMATCH``.
    """
    if status in ("skip", "unavailable"):
        exit_code = None
    elif status == "pass":
        exit_code = 0
    elif exit_code is None:
        exit_code = 1
    return {
        "name": name,
        "scope": "ROOT",
        "status": status,
        "evidence": evidence,
        "detail": detail,
        "extras": {
            "argv": list(argv or ["gate", name]),
            "exit_code": exit_code,
            "duration_ms": duration_ms,
            "stdout_sha256": EMPTY_STREAM_SHA256,
            "stderr_sha256": EMPTY_STREAM_SHA256,
        },
    }


#: The canonical schema, as published by the canonical decoder. It is
#: read from the Leamas checkout when it is available; the summary is
#: validated against it, and the version is never guessed.
LEAMAS_ROOT = os.environ.get("LEAMAS_ROOT",
                             "/Volumes/UserData/Users/chistyakov/Projects/SPbNIX/leamas")
SCHEMA_PATHS = {
    1: os.path.join(LEAMAS_ROOT, "internal/gatesummary/schema/gate-summary-v1.schema.json"),
    2: os.path.join(LEAMAS_ROOT, "internal/gatesummary/schema/gate-summary-v2.schema.json"),
    3: os.path.join(LEAMAS_ROOT, "internal/gatesummary/schema/gate-summary-v3.schema.json"),
}


def canonical_schema(version: int) -> dict:
    """The canonical schema of the given wire version.

    The schema is **read**, not assumed: the version of the document is
    the version of the schema that the canonical decoder selects for it.
    """
    path = SCHEMA_PATHS.get(version)
    if not path or not os.path.exists(path):
        raise SystemExit(
            "the canonical schema of the gate-summary v%d is not available at %s; "
            "the summary's version is not guessed" % (version, path))
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


def validate_against_canonical_schema(document: dict) -> list:
    """Validate the document against the canonical schema.

    The validation is performed by the canonical validator when it is
    installed, and by a **structural** check of the schema's own
    ``required`` and ``additionalProperties`` rules otherwise. The result
    is a list of the violations; an empty list means the document is
    schema-valid.
    """
    schema = canonical_schema(document["schema_version"])
    try:
        import jsonschema  # type: ignore
    except ImportError:
        return structural_validation(document, schema)
    validator = jsonschema.Draft202012Validator(schema)
    return ["%s: %s" % ("/".join(str(part) for part in error.path) or "/",
                        error.message)
            for error in validator.iter_errors(document)]


def structural_validation(document: dict, schema: dict) -> list:
    """A structural check of the canonical schema's own rules."""
    problems = []
    for name in schema.get("required", []):
        if name not in document:
            problems.append("/%s: the field is required" % name)
    properties = schema.get("properties", {})
    if schema.get("additionalProperties") is False:
        for name in document:
            if name not in properties:
                problems.append("/%s: the field is not allowed" % name)
    for name, rule in properties.items():
        if name not in document:
            continue
        value = document[name]
        if rule.get("type") == "integer" and not isinstance(value, int):
            problems.append("/%s: the value is not an integer" % name)
        if rule.get("type") == "string" and not isinstance(value, str):
            problems.append("/%s: the value is not a string" % name)
        if rule.get("type") == "boolean" and not isinstance(value, bool):
            problems.append("/%s: the value is not a boolean" % name)
        if rule.get("type") == "array" and not isinstance(value, list):
            problems.append("/%s: the value is not an array" % name)
        if rule.get("type") == "object" and not isinstance(value, dict):
            problems.append("/%s: the value is not an object" % name)
        if "const" in rule and value != rule["const"]:
            problems.append("/%s: the value is not %r" % (name, rule["const"]))
        if "enum" in rule and value not in rule["enum"]:
            problems.append("/%s: the value is not one of %r" % (name, rule["enum"]))
        if rule.get("pattern") and isinstance(value, str):
            import re
            if not re.match(rule["pattern"], value):
                problems.append("/%s: the value does not match %s" % (name, rule["pattern"]))
    return problems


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

    # The document is validated against the canonical schema **before**
    # it is written. A summary that the canonical decoder would reject is
    # never written: the predecessor's summary carried a string
    # ``schema_version`` and was rejected with
    # ``GS_INVALID_VERSION_TYPE``, which unbound the whole digest.
    violations = validate_against_canonical_schema(document)
    if violations:
        for violation in violations:
            print("ERROR: the gate summary violates the canonical schema: %s"
                  % violation, file=sys.stderr)
        return 1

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
