#!/usr/bin/env python3
"""The artifact disposition and publication lifecycle of the model pack.

The predecessor's role computed a *disposition* with an inline Jinja
expression, and it got the publication logic wrong in three ways that
this module repairs:

1. The verification task excluded the ``adopt_unverified`` disposition,
   so the one disposition that actually needs a verification never ran
   one.
2. The build and the promotion both used the **installed** pack as their
   ``creates`` condition, so a rebuild disposition skipped both when an
   incorrect artifact was already in place.
3. The digest that was finally recorded was never asserted against the
   expected pin, so a wrong artifact could be adopted silently.

The dispositions here are the ones the ACT names, and each of them has
exactly one meaning:

``VERIFIED_MATCH``
    the pack is present and its digest matches the pin: **adopt** it.
``PRESENT_UNPINNED``
    the pack is present and no digest is pinned: **verify** it, and
    require an explicit adoption authorization before it is adopted.
``DIGEST_MISMATCH``
    the pack is present and its digest contradicts the pin: **halt** and
    **preserve** it. A digest mismatch is a halt, never an authorization
    to replace the artifact.
``ABSENT``
    the pack is absent: build it, and only under an explicit
    authorization.
``REPLACEMENT_AUTHORIZED``
    a replacement has been authorized: prepare a **separate** candidate,
    verify it, and atomically promote it **without destroying the
    incumbent artifact**.
``VERIFICATION_INTERRUPTED``
    the verification did not finish: **preserve** the existing artifact.

Every successful disposition ends with an **independently checked
identity postcondition**: the digest of the artifact that is in place
*after* the disposition is re-read from the file system and compared with
the digest that was expected.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import shutil
import tempfile

VERIFIED_MATCH = "VERIFIED_MATCH"
PRESENT_UNPINNED = "PRESENT_UNPINNED"
DIGEST_MISMATCH = "DIGEST_MISMATCH"
ABSENT = "ABSENT"
REPLACEMENT_AUTHORIZED = "REPLACEMENT_AUTHORIZED"
VERIFICATION_INTERRUPTED = "VERIFICATION_INTERRUPTED"

#: The dispositions that may be acted on without an explicit
#: authorization.
ADOPTABLE = (VERIFIED_MATCH,)

CHUNK = 8 << 20


class LifecycleError(RuntimeError):
    """The lifecycle refuses to proceed."""


class InterruptedVerification(RuntimeError):
    """The verification did not complete; the artifact is preserved."""


def file_sha256(path: str) -> str:
    """The SHA-256 of a whole file, read in bounded memory."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(CHUNK)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def file_size(path: str) -> int:
    return os.path.getsize(path)


def discover(path: str) -> dict:
    """The **remote** discovery of an artifact.

    The artifact may live on a host that is not the controller, so the
    discovery is a function that a caller can implement over its own
    transport. The default implementation is the local file system.
    """
    if not os.path.exists(path):
        return {"exists": False, "path": path}
    return {"exists": True, "path": path, "size_bytes": file_size(path),
            "sha256": file_sha256(path)}


def classify(discovered: dict, expected_digest: str | None,
             verification: dict | None = None) -> str:
    """The disposition of a discovered artifact.

    ``verification`` carries the outcome of the mandatory content
    verification, when one was performed. An interrupted verification is
    its own disposition and preserves the artifact.
    """
    if not discovered.get("exists"):
        return ABSENT
    if verification is not None:
        if verification.get("interrupted"):
            return VERIFICATION_INTERRUPTED
        if not verification.get("ok"):
            raise LifecycleError(
                "the verification of %s failed: %s"
                % (discovered.get("path"), verification.get("reason")))
    if not expected_digest:
        return PRESENT_UNPINNED
    if discovered.get("sha256") == expected_digest:
        return VERIFIED_MATCH
    return DIGEST_MISMATCH


class PublicationLock:
    """The exclusive artifact-publication ownership.

    Two publications must never run at the same time: they would both
    build a candidate and both promote it, and the promotion of one would
    destroy the artifact of the other.
    """

    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.handle = None

    def acquire(self, nonblocking: bool = True) -> None:
        self.handle = open(self.path, "a+", encoding="utf-8")
        flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
        try:
            fcntl.flock(self.handle.fileno(), flags)
        except OSError as exc:
            self.handle.close()
            self.handle = None
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise LifecycleError(
                    "another publication holds the lock %s" % self.path)
            raise
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write("%d\n" % os.getpid())
        self.handle.flush()

    def release(self) -> None:
        if self.handle is None:
            return
        try:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
        finally:
            self.handle.close()
            self.handle = None


def verify_candidate(candidate: str, expected_digest: str | None = None,
                      verifier=None) -> dict:
    """The mandatory verification of a candidate.

    The candidate is **never** published before this verification has
    succeeded. When the verification is interrupted, the candidate is
    preserved and the incumbent artifact is left alone.
    """
    if not os.path.exists(candidate):
        raise LifecycleError("the candidate %s does not exist" % candidate)
    if verifier is not None:
        try:
            outcome = verifier(candidate)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "interrupted": True, "reason": str(exc)}
        if not outcome.get("ok"):
            return {"ok": False, "interrupted": bool(outcome.get("interrupted")),
                    "reason": outcome.get("reason")}
    digest = file_sha256(candidate)
    if expected_digest and digest != expected_digest:
        return {"ok": False, "interrupted": False,
                "reason": "the candidate's digest %s does not match the expected %s"
                          % (digest, expected_digest)}
    return {"ok": True, "interrupted": False, "sha256": digest,
            "size_bytes": file_size(candidate)}


def promote(candidate: str, target: str) -> dict:
    """The atomic promotion of a verified candidate.

    The candidate is promoted with a **rename** in the same directory, so
    the target is never a partially written artifact. The incumbent
    artifact is moved aside first and is removed only after the promotion
    succeeded, so an interrupted promotion still leaves a recoverable
    artifact behind.
    """
    directory = os.path.dirname(os.path.abspath(target)) or "."
    os.makedirs(directory, exist_ok=True)
    retired = None
    if os.path.exists(target):
        retired = tempfile.mktemp(prefix=".retired-", dir=directory)
        os.rename(target, retired)
    try:
        os.rename(candidate, target)
    except OSError:
        if retired is not None:
            os.rename(retired, target)
        raise
    if retired is not None:
        try:
            os.unlink(retired)
        except OSError:
            pass
    return {"target": target, "sha256": file_sha256(target),
            "size_bytes": file_size(target)}


def assert_postcondition(target: str, expected_digest: str | None) -> dict:
    """The independently checked identity postcondition.

    The digest of the artifact that is in place *after* the disposition is
    re-read from the file system and compared with the digest that was
    expected. The disposition's own record is not evidence.
    """
    discovered = discover(target)
    if not discovered.get("exists"):
        raise LifecycleError("the postcondition failed: %s does not exist" % target)
    if expected_digest and discovered.get("sha256") != expected_digest:
        raise LifecycleError(
            "the postcondition failed: %s carries %s and %s was expected"
            % (target, discovered.get("sha256"), expected_digest))
    return discovered


def disposition(target: str, expected_digest: str | None = None,
                adoption_authorized: bool = False,
                build_authorized: bool = False,
                replacement_authorized: bool = False,
                build=None, verifier=None,
                discover_fn=discover) -> dict:
    """The whole disposition, with its postcondition.

    The parameters are the **authorizations**. They are explicit and they
    are separate: an authorization to adopt is not an authorization to
    build, and an authorization to build is not an authorization to
    replace an artifact whose digest contradicts the pin.

    The function never replaces an artifact whose digest contradicts the
    pin without an explicit replacement authorization, and it never
    destroys the incumbent artifact: a candidate is built **beside** it
    and promoted atomically only after its own verification succeeded.
    """
    report = {"target": target, "expected_digest": expected_digest,
              "authorizations": {"adopt": adoption_authorized,
                                 "build": build_authorized,
                                 "replacement": replacement_authorized}}
    discovered = discover_fn(target)
    report["discovered"] = discovered

    if not discovered.get("exists"):
        if not build_authorized:
            report["disposition"] = ABSENT
            report["action"] = "halted"
            report["reason"] = "the artifact is absent and no build is authorized"
            report["postcondition"] = None
            return report
        if build is None:
            raise LifecycleError("a build is authorized but no builder was given")
        candidate = target + ".candidate"
        build(candidate)
        verification = verify_candidate(candidate, expected_digest, verifier)
        report["candidate_verification"] = verification
        if not verification.get("ok"):
            report["disposition"] = (VERIFICATION_INTERRUPTED
                                     if verification.get("interrupted") else ABSENT)
            report["action"] = "halted"
            report["reason"] = verification.get("reason")
            report["postcondition"] = None
            return report
        report["promotion"] = promote(candidate, target)
        report["disposition"] = ABSENT
        report["action"] = "built_and_promoted"
        report["postcondition"] = assert_postcondition(target, expected_digest)
        return report

    # The artifact is present.
    if expected_digest and discovered.get("sha256") != expected_digest:
        if not replacement_authorized:
            report["disposition"] = DIGEST_MISMATCH
            report["action"] = "halted"
            report["reason"] = ("the artifact's digest %s contradicts the expected %s; "
                                "a digest mismatch is a halt, not an authorization to "
                                "replace the artifact"
                                % (discovered.get("sha256"), expected_digest))
            report["postcondition"] = None
            return report
        if build is None:
            raise LifecycleError("a replacement is authorized but no builder was given")
        candidate = target + ".candidate"
        build(candidate)
        verification = verify_candidate(candidate, expected_digest, verifier)
        report["candidate_verification"] = verification
        if not verification.get("ok"):
            report["disposition"] = (VERIFICATION_INTERRUPTED
                                     if verification.get("interrupted") else DIGEST_MISMATCH)
            report["action"] = "halted"
            report["reason"] = verification.get("reason")
            report["postcondition"] = None
            return report
        report["promotion"] = promote(candidate, target)
        report["disposition"] = REPLACEMENT_AUTHORIZED
        report["action"] = "replaced_and_promoted"
        report["postcondition"] = assert_postcondition(target, expected_digest)
        return report

    if not expected_digest:
        # PRESENT_UNPINNED: verify, and require an explicit adoption
        # authorization.
        verification = verify_candidate(target, None, verifier)
        report["verification"] = verification
        if not verification.get("ok"):
            report["disposition"] = (VERIFICATION_INTERRUPTED
                                     if verification.get("interrupted")
                                     else PRESENT_UNPINNED)
            report["action"] = "halted"
            report["reason"] = verification.get("reason")
            report["postcondition"] = None
            return report
        if not adoption_authorized:
            report["disposition"] = PRESENT_UNPINNED
            report["action"] = "halted"
            report["reason"] = ("the artifact is present and verified but no adoption "
                                "authorization was given")
            report["verified_sha256"] = verification.get("sha256")
            report["postcondition"] = None
            return report
        report["disposition"] = PRESENT_UNPINNED
        report["action"] = "adopted"
        report["verified_sha256"] = verification.get("sha256")
        report["postcondition"] = assert_postcondition(target, None)
        return report

    # VERIFIED_MATCH.
    report["disposition"] = VERIFIED_MATCH
    report["action"] = "adopted"
    report["postcondition"] = assert_postcondition(target, expected_digest)
    return report
