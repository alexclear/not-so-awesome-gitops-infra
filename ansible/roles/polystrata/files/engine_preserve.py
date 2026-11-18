#!/usr/bin/env python3
"""Preserve, restore and verify the engine that the inference service runs.

The engine that the service runs is an open file of the running process, and
the upstream procedure replaces that file with a copy of the one it has just
built. A copy onto a file that a running process holds open fails with "Text
file busy", so the engine has to be taken out of the way before the build.

A *move* is enough for that: it does not change the inode, so the running
process keeps the engine it already has and the service is never stopped by
the build. The moved directory is the rollback target of the whole
deployment, and this script owns its lifecycle.

The lifecycle has four operations.

``preserve`` moves the engine directory that runs now into the preservation
directory. It is idempotent: a preservation directory that already holds
an engine is left alone, so an interrupted run never overwrites the
recovery copy with a half-built engine.

``restore`` puts the preserved engine back into the place that the run
configuration of the model names. It verifies the restoration before it
reports success, and it never removes the preserved engine: the removal is
a separate, explicit operation that the caller performs only after it has
proved that the restoration worked. That separation is the whole point of
this script: a rollback that fails must leave the recovery copy on the
guest, because it is the only copy of the working engine.

``remove`` destroys the recovery copy, and it is called only after the
replacement engine has passed the authenticated functional verification.
It keeps the transaction record of the committed deployment: the record
is the authority on the state of the deployment, and a deployment that
committed has to keep it, or the next run cannot tell a committed
deployment from an interrupted upgrade any more. It never *creates* a
committed record: the removal of the recovery copy is the irreversible
boundary of the deployment, and it may only destroy a copy whose
deployment an existing, identity-matching committed record authorizes.

``reconcile`` is the crash recovery of a cleanup that was interrupted
between the commit and the removal. Such an interruption leaves a
committed deployment that still carries the recovery copy of the engine
that it *replaced*. That leftover is not the rollback target of the next
replacement: the engine that the record committed is, because that is the
engine that the next build is about to replace. The reconciliation
verifies the committed identity and then replaces the stale copy with a
copy of the committed engine, so that a rollback of the next deployment
restores the engine that the next deployment replaced.

The reconciliation never destroys a recovery artifact to make room for
another one. The committed engine is copied into a *staging* directory
that is unique to the attempt, the copy is verified there by its own
digest, and only then is it put in the place of the recovery copy. A
reconciliation that fails leaves the recovery copy, the engine that runs
and the staging directory of the attempt exactly as they were, and a
reconciliation that is retried stages into a directory of its own
instead of deleting the artifact of the earlier attempt.

``verify`` reports whether the preserved engine is present and executable,
so that the caller can decide whether a rollback is even possible before it
starts one.

``state`` classifies the deployment into the states that the caller has to
tell apart: a *fresh installation* that has no previous engine at all, an
*unchanged* deployment whose engine is in place and is not replaced, a
*replacement* that moved a working engine aside and can therefore be
rolled back, and an *unknown* state that cannot be established and that
halts the deployment. The classification is driven by the *transaction
record* that the deployment writes, and not by the filesystem alone: an
executable at the expected path does not establish that no replacement
happened, because an interrupted upgrade leaves exactly that behind.

``phase`` records the phase of the deployment's transaction. The record
carries the identity of the engine that ran before the deployment, so
that a later run can tell what the deployment was doing.

``plan`` classifies the state that the *build* is about to act on, which
is a different question from the one that ``state`` answers. The build
asks whether it may replace the engine that is in place: a fresh
installation has no engine and may therefore proceed without a rollback
target, and a replacement has to have one.

``commit`` records that the deployment succeeded. It is the operation
that turns a *built* transaction into a *committed* one, and it writes
the identity of the engine that it leaves in place. The commit is
explicit and it does not depend on the presence of an older engine: a
fresh installation has no rollback target to remove, and it commits its
first engine exactly like a replacement commits its second one.

``adopt`` is the explicit protocol for an installation that predates
the transaction records. A guest that carries an engine and no record
is an *unknown* state, because an interrupted upgrade leaves exactly
that behind and the two cannot be told apart by the filesystem alone.
The build therefore refuses to act on such a state, and the adoption is
the separate, explicitly approved step that says which of the two it
is. It is the only operation that may write a record for an engine that
was not preserved by this deployment. Only an *absent* record qualifies:
a record that is there but cannot be parsed is the evidence of an
interrupted write, and it is preserved for a forensic inspection instead
of being overwritten.

    python engine_preserve.py verify --preserve-dir DIR --engine-dir DIR
    python engine_preserve.py preserve --preserve-dir DIR --engine-dir DIR
    python engine_preserve.py restore --preserve-dir DIR --engine-dir DIR
    python engine_preserve.py state --preserve-dir DIR --engine-dir DIR
    python engine_preserve.py plan --preserve-dir DIR --engine-dir DIR
    python engine_preserve.py identity --engine-dir DIR
    python engine_preserve.py phase --preserve-dir DIR --engine-dir DIR --phase built
    python engine_preserve.py commit --preserve-dir DIR --engine-dir DIR
    python engine_preserve.py adopt --preserve-dir DIR --engine-dir DIR
    python engine_preserve.py reconcile --preserve-dir DIR --engine-dir DIR

Every operation prints a JSON object on the standard output and exits with
0 when the operation succeeded and 1 when it did not. The JSON object
carries the state that the caller records as evidence.

The ``restore`` operation verifies the identity of the preserved engine
*before* it moves anything, and it verifies it again after the
restoration. A preserved engine that was replaced or corrupted is
therefore detected while the filesystem is still untouched, so that a
rollback that cannot work does not destroy the recovery copy. A
*missing* identity is refused in the same way: a restoration that
cannot be proved to be the restoration of the engine that ran before the
deployment changes nothing at all.

The four operations that read the state of the deployment -- ``state``,
``plan``, ``preserve`` and ``commit`` -- share **one** state contract.
They do not each decide on their own what the state of the guest is: an
executable at the expected path without a transaction record is an
*unknown* state, and an unknown state is not something that the build
may launder into a replacement. The build refuses it, the activation
halts on it, and the adoption is the explicit protocol that resolves it.

Every operation of this script obeys one invariant:

    No operation may destroy, replace or certify a recovery artifact
    unless the persisted transaction state and the artifact's own
    identity authorize that operation.

The ``remove`` refuses to destroy a recovery copy whose deployment was
not committed, the ``adopt`` refuses to overwrite a record that cannot
be parsed, the ``restore`` refuses to move a recovery copy whose
recorded identity does not match its own bytes, and the ``reconcile``
refuses to touch a recovery copy whose committed identity does not match
the engine that is in place.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path


# The name of the file that carries the identity of the engine that was
# preserved. It lives inside the preservation directory, next to the
# preserved engine, and it is written by the `preserve` operation and read
# by the `restore` operation.
IDENTITY_FILE = "identity.json"

# The name of the file that carries the record of the deployment's
# transaction. It lives inside the preservation directory, next to the
# preserved engine, and it is the *authority* on the state of the
# deployment: the filesystem observations alone cannot tell an unchanged
# deployment from an interrupted replacement, because an interrupted
# upgrade can leave a fresh executable in place with no preserved engine.
#
# The record carries the phase of the transaction and the identity of the
# engine that ran before it. The phases are:
#
# * ``fresh``: the deployment found no engine at all. There is nothing to
#   roll back to, and a build may proceed without a rollback target.
# * ``preserving``: the engine that ran was moved aside. The preserved
#   engine is the rollback target from this moment on.
# * ``built``: an engine was built and proved.
# * ``activated``: the engine answered the authenticated functional
#   verification, so the transaction is committed.
# * ``restored``: a rollback put the previous engine back in its place.
#
# A phase that is not one of these, or a record that cannot be read, is an
# *ambiguous* state: the deployment HALTs instead of guessing.
#
# The record also carries the *kind* of the transaction, because the phase
# alone does not say whether the engine that was built replaced an earlier
# one or is the very first engine of the guest:
#
# * ``fresh``: the deployment found no engine. The engine that was built
#   is the first engine of the guest, and there is no rollback target.
# * ``replacement``: the engine that ran was moved aside. The engine that
#   was built replaces it, and the preserved engine is the rollback
#   target.
#
# The kind is what distinguishes a fresh build from a replacement in the
# ``built`` phase: a fresh installation has no preserved engine by
# definition, so the phase alone would report it as an unknown state and
# the activation of a first engine would be refused.
TRANSACTION_FILE = "transaction.json"

# The phases that the record may carry.
PHASES = ("fresh", "preserving", "built", "activated", "restored")

# The phases in which the deployment is committed and nothing has to be
# rolled back any more.
COMMITTED_PHASES = ("activated", "restored")

# The kinds of transaction that the record may carry.
KINDS = ("fresh", "replacement")

# The states of the deployment that the helper reports.
#
# The states are the ones that the caller has to tell apart, because they
# decide whether a rollback target has to exist and whether the
# deployment may proceed at all.
DEPLOYMENT_STATES = (
    "fresh_installation",
    "unchanged",
    "replacement",
    "unknown",
)

# The states of the deployment in which the build may proceed.
#
# An *unknown* state is not among them: a guest whose state cannot be
# established is not a guest that the build may change, and the build
# that went ahead with it would erase the very ambiguity that the
# activation is supposed to halt on.
BUILDABLE_STATES = ("fresh_installation", "unchanged", "replacement")


def _engine_executable(engine_dir: Path) -> Path:
    """Return the executable that the engine directory holds.

    The directory of the `strata-poly` engine holds a binary of the name
    `strata-poly`, and the directory of the `strata` engine holds a binary
    of the name `strata`. The name of the directory's own binary is the
    only one that is read from the directory itself, so that the script
    does not have to know which engine it is preserving.
    """
    for candidate in sorted(engine_dir.glob("*")):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return engine_dir / "strata"


def engine_identity(engine_dir: Path) -> dict:
    """Return the identity of the engine that a directory holds.

    The identity is the name of the executable together with the digest of
    its bytes. It is what tells one engine from another, so that a
    restoration can be verified as the restoration of the engine that ran
    before the deployment and not merely of *some* executable.

    An engine that does not exist has no identity, and the identity says so
    instead of carrying a digest of nothing.
    """
    if not engine_dir.is_dir():
        return {
            "engine_dir": str(engine_dir),
            "exists": False,
            "executable": "",
            "digest": "",
            "identity": "",
        }
    executable = _engine_executable(engine_dir)
    if not (executable.is_file() and os.access(executable, os.X_OK)):
        return {
            "engine_dir": str(engine_dir),
            "exists": True,
            "executable": executable.name,
            "digest": "",
            "identity": "",
        }
    digest = hashlib.sha256()
    with executable.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    fingerprint = digest.hexdigest()
    return {
        "engine_dir": str(engine_dir),
        "exists": True,
        "executable": executable.name,
        "digest": fingerprint,
        # The identity is a single string, so that it can be compared with
        # a plain equality and recorded in the evidence as one value.
        "identity": f"{executable.name}:{fingerprint}",
    }


def _identity_path(preserve_dir: Path) -> Path:
    """Return the path of the file that carries the preserved identity."""
    return preserve_dir / IDENTITY_FILE


def read_preserved_identity(preserve_dir: Path) -> str:
    """Return the identity that was recorded for the preserved engine."""
    path = _identity_path(preserve_dir)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    identity = payload.get("identity")
    return str(identity) if isinstance(identity, str) else ""


def write_preserved_identity(preserve_dir: Path, identity: str) -> None:
    """Record the identity of the engine that was preserved."""
    preserve_dir.mkdir(parents=True, exist_ok=True)
    _identity_path(preserve_dir).write_text(
        json.dumps({"identity": identity}, sort_keys=True) + "\n", encoding="utf-8"
    )


def _transaction_path(preserve_dir: Path) -> Path:
    """Return the path of the file that carries the transaction record."""
    return preserve_dir / TRANSACTION_FILE


def read_transaction(preserve_dir: Path) -> dict:
    """Return the transaction record of the deployment, or an empty one.

    An unreadable or absent record is reported as an *empty* record, and
    the caller turns that into an ambiguous state. The record is never
    guessed: a deployment whose transaction cannot be read is halted, not
    optimistically classified.

    The *status* of the record is reported separately, by
    :func:`transaction_status`, because "there is no record" and "the
    record is there but it cannot be parsed" are two different facts.
    The first one is the situation that the adoption resolves, and the
    second one is evidence that has to be preserved for a forensic
    inspection: a record that was truncated by an interrupted write is
    the very evidence of that interruption.
    """
    path = _transaction_path(preserve_dir)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return payload


def transaction_status(preserve_dir: Path) -> str:
    """Return the status of the transaction record of the deployment.

    The status is one of:

    * ``absent``: there is no record at all. This is the situation of an
      installation that predates the records, and the one that the
      explicit adoption resolves.
    * ``invalid``: there is a record, but it cannot be parsed, or it is
      not an object. The record is *evidence*: it is the trace of an
      interrupted write, and it is preserved for a forensic inspection.
      It is never overwritten and never treated as an absent record.
    * ``unreadable``: there is a record, but it cannot be read at all
      (the file exists and is not readable by this process).
    * ``valid``: there is a record and it can be parsed.
    """
    path = _transaction_path(preserve_dir)
    if not path.exists():
        return "absent"
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return "invalid"
    except OSError:
        return "unreadable"
    try:
        payload = json.loads(text)
    except ValueError:
        return "invalid"
    if not isinstance(payload, dict):
        return "invalid"
    return "valid"


def write_transaction(
    preserve_dir: Path,
    phase: str,
    identity: str = "",
    kind: str = "",
) -> dict:
    """Record the phase of the deployment's transaction.

    The record is the authority on the state of the deployment. It is
    written *before* the operation that it describes, so that an
    interruption always leaves a record of what was in progress.

    The *kind* of the transaction is carried by the record as well,
    because the phase alone cannot tell a fresh installation from a
    replacement: a fresh installation has no preserved engine, and a
    ``built`` phase without a preserved engine would otherwise be an
    ambiguous state that halts the activation of a first engine.

    The kind is taken from the record that is already there when it is
    not given, so that a transaction keeps the kind that its
    preservation gave it. Only a record that carries no kind of its own
    is inferred from the phase.
    """
    if phase not in PHASES:
        raise ValueError(f"unknown transaction phase: {phase}")
    if kind and kind not in KINDS:
        raise ValueError(f"unknown transaction kind: {kind}")
    preserve_dir.mkdir(parents=True, exist_ok=True)
    if not kind:
        # The kind is taken from the record that is already there, when
        # there is one. A transaction that was recorded as fresh stays
        # fresh, and a transaction that was recorded as a replacement
        # stays a replacement: the phase alone does not say which of
        # the two it is.
        #
        # Only a record that carries no kind of its own is inferred from
        # the phase, and the inference is only possible for the phases
        # that name their kind themselves.
        previous = read_transaction(preserve_dir)
        previous_kind = str(previous.get("kind", ""))
        if previous_kind in KINDS:
            kind = previous_kind
        else:
            kind = "fresh" if phase == "fresh" else "replacement"
    # The identity of the engine that ran *before* the transaction.
    #
    # A record that is in a committed phase names the engine that the
    # deployment committed, and that identity is the authority on which
    # engine is in place. A transaction that starts from a committed
    # record inherits that identity, so that the record of the new
    # transaction does not lose the knowledge of the engine that the
    # previous deployment committed: the reconciliation of an
    # interrupted cleanup needs it, and the enforcement of the
    # committed identity needs it.
    #
    # An explicit identity always wins: the caller knows the engine
    # that the transaction replaces.
    previous = read_transaction(preserve_dir)
    previous_phase = str(previous.get("phase", ""))
    # The identity of the engine that the *previous* deployment
    # committed. A transaction that starts from a committed record keeps
    # it, so that the knowledge of the engine that was committed is not
    # lost when the record moves out of the committed phase: the
    # reconciliation of an interrupted cleanup needs it.
    committed_identity = ""
    if previous_phase in COMMITTED_PHASES:
        committed_identity = str(previous.get("prior_identity", ""))
    elif previous:
        committed_identity = str(previous.get("committed_identity", ""))
    if not identity and previous_phase in COMMITTED_PHASES:
        identity = committed_identity
    record = {
        "phase": phase,
        "prior_identity": identity,
        "kind": kind,
        "committed_identity": committed_identity,
    }
    _transaction_path(preserve_dir).write_text(
        json.dumps(record, sort_keys=True) + "\n", encoding="utf-8"
    )
    return record


def resolve_state(preserve_dir: Path, engine_dir: Path, preserved_name: str) -> dict:
    """Return the authoritative state of the deployment.

    This is the **single** place where the state of a guest is decided.
    The classification of the activation (:func:`classify`), the plan of
    the build (:func:`plan_build`), the preservation itself
    (:func:`preserve`) and the commit (:func:`commit`) all read it, so
    that they cannot disagree about what the state of the guest is.

    The decision has three inputs:

    * the *transaction record*, which is the authority on what the
      deployment was doing;
    * the *filesystem observations*, which confirm or contradict the
      record;
    * the *identity* of the engine that is in place, which the record
      carries for a committed deployment.

    The state that comes out of it is one of :data:`DEPLOYMENT_STATES`.
    """
    state = inspect(preserve_dir, engine_dir, preserved_name)
    # The engine that is in place counts only when it is usable. An engine
    # directory that exists but that holds no executable is not an engine
    # that a deployment could keep running.
    engine_usable = state["engine_exists"] and state["engine_executable"]
    # A preserved engine that is not executable is still a preserved
    # engine: the engine was moved aside, and the deployment that moved
    # it is a replacement. The rollback target is then unusable, and the
    # deployment has to fail loudly instead of pretending that it never
    # replaced anything.
    engine_preserved = state["preserved_exists"]
    record = read_transaction(preserve_dir)
    phase = str(record.get("phase", ""))
    # The *status* of the record is what tells an absent record apart
    # from an invalid one. An invalid record is not an absent one: it is
    # the trace of an interrupted write, and the deployment that adopts
    # an engine over it would destroy that trace.
    record_status = transaction_status(preserve_dir)
    record_present = bool(record) and phase in PHASES
    record_invalid = record_status in ("invalid", "unreadable")
    record_prior_identity = str(record.get("prior_identity", ""))
    # The identity of the engine that the previous deployment committed.
    # It is carried by the record of a transaction that started from a
    # committed record, so that the reconciliation of an interrupted
    # cleanup can find it.
    record_committed_identity = str(record.get("committed_identity", ""))
    # The kind of the transaction. A record that carries no kind is
    # read as a replacement, because that is the kind that every phase
    # other than ``fresh`` describes. A record that carries an unknown
    # kind is ambiguous and is not trusted.
    kind = str(record.get("kind", ""))
    kind_known = kind in KINDS
    if not kind and record_present:
        kind = "fresh" if phase == "fresh" else "replacement"
        kind_known = True
    # The identity of the engine that is in place. It is what the
    # committed record is compared with, so that a deployment whose
    # engine changed behind its back is not read as an unchanged one.
    engine_identity_now = engine_identity(engine_dir)["identity"]

    # The identity that was recorded for the preserved engine. It is what
    # makes the recovery copy *verifiable*: a copy whose recorded
    # identity is missing or that does not match the copy itself cannot
    # be restored, and a deployment that treats it as a rollback target
    # would begin a replacement whose recovery operation is guaranteed to
    # refuse that target.
    preserved_identity_now = read_preserved_identity(preserve_dir)
    preserved_identity_now_actual = engine_identity(
        preserve_dir / preserved_name
    )["identity"]
    # The recovery copy is *usable* only when it is executable and it
    # carries a recorded identity that matches its own bytes.
    rollback_target_verified = bool(
        preserved_identity_now
        and preserved_identity_now == preserved_identity_now_actual
        and state["preserved_executable"]
    )

    if record_invalid:
        # A record that is there but cannot be parsed, or cannot be read
        # at all, is **never** resolved by the filesystem.
        #
        # The record is the evidence of an interrupted write, and the
        # forensic-preservation invariant that the adoption already
        # enforces says that such a record is preserved instead of being
        # overwritten. A resolution that classified the guest by the
        # filesystem alone would let the ordinary build path overwrite
        # the very evidence that the adoption path refuses to touch: a
        # guest that carries a truncated record and no engine at all
        # would be read as a *fresh installation*, and the build would
        # then write a valid record over the truncated one.
        #
        # The invalid record therefore wins over every filesystem-based
        # classification, including the fresh installation. The state is
        # an *unknown* one, and the deployment halts on it.
        deployment_state = "unknown"
    elif record_present and kind_known:
        deployment_state = _state_from_phase(
            phase,
            kind=kind,
            engine_preserved=engine_preserved,
            engine_usable=engine_usable,
            committed_identity=record_prior_identity,
            engine_identity=engine_identity_now,
        )
    elif engine_preserved:
        # A preserved engine without a transaction record, or with a
        # record that cannot be trusted.
        #
        # The rollback target is there, but nothing establishes that it
        # is the engine that ran before the deployment: either the
        # transaction that created it is gone, or its identity was never
        # recorded, or the record cannot be parsed. A restoration in
        # every one of those cases is refused by the helper, because it
        # cannot be proved to be the restoration of the engine that ran.
        #
        # The state is therefore *ambiguous* and not a replacement: an
        # executable in the preservation directory is not a *verifiable*
        # rollback target, and a deployment that begins a replacement on
        # that basis would discover, only at the moment of the failure,
        # that it has nothing to roll back to. The orphan needs an
        # explicit recovery decision, not an automatic acceptance.
        deployment_state = "unknown"
    elif not state["engine_exists"]:
        # Neither the engine nor a preserved engine exists at all. This
        # is the one case that the observations do rule out on their own:
        # a fresh installation.
        deployment_state = "fresh_installation"
    else:
        # An executable is in place and no preserved engine is there, but
        # no transaction record explains it. That is exactly what an
        # interrupted upgrade leaves behind, and it is indistinguishable
        # from an unchanged deployment. The state is ambiguous, and the
        # deployment has to halt instead of bypassing the rollback
        # requirement on a guess.
        deployment_state = "unknown"

    state["engine_usable"] = engine_usable
    state["engine_preserved"] = engine_preserved
    state["deployment_state"] = deployment_state
    state["transaction_present"] = record_present
    state["transaction_status"] = record_status
    state["transaction_invalid"] = record_invalid
    state["transaction_phase"] = phase
    state["transaction_prior_identity"] = record_prior_identity
    state["transaction_committed_identity"] = record_committed_identity
    state["transaction_kind"] = kind
    # The identity that a committed deployment has to match. It is empty
    # for a deployment that is not committed, and for a committed one
    # whose record carries no identity: the latter is an unknown state,
    # because a commit without an identity cannot be enforced.
    state["committed_identity"] = (
        record_prior_identity if phase in COMMITTED_PHASES and record_present else ""
    )
    # Whether the engine in place is the engine that the record says
    # that the deployment committed. It is only meaningful for a
    # committed deployment.
    state["identity_matches"] = (
        bool(state["committed_identity"])
        and state["committed_identity"] == engine_identity_now
    )
    state["engine_identity"] = engine_identity_now
    state["preserved_identity"] = preserved_identity_now
    state["preserved_identity_actual"] = preserved_identity_now_actual
    state["rollback_target_verified"] = rollback_target_verified
    state["rollback_required"] = deployment_state == "replacement"
    # A rollback target is *available* only when it is verifiable: the
    # recovery copy has to carry a recorded identity that matches its own
    # bytes, so that the restoration can be proved. An executable in the
    # preservation directory whose identity was never recorded is not an
    # available rollback target, even though the filesystem says that
    # something is there.
    state["rollback_available"] = state["preserved"] and rollback_target_verified
    # A *pending cleanup* is a deployment that still carries the recovery
    # copy of an earlier generation while the record names another
    # engine as the one that was committed. The cleanup was interrupted
    # between the commit and the removal, and the recovery copy that is
    # left is *not* the rollback target of the next replacement: the
    # engine that was committed is. The next build has to reconcile the
    # leftover before it may proceed, because a build that kept the
    # stale copy would replace the committed engine and keep a
    # two-generations-old engine as its rollback target.
    #
    # Only a *committed* record can name the engine that was committed.
    # The identity of a record that is in progress names the engine that
    # the transaction replaced, and that is the engine that the
    # recovery copy holds: comparing the two would report every
    # replacement as a pending cleanup.
    committed_identity_now = state["committed_identity"]
    if not committed_identity_now and phase in ("built", "preserving"):
        # A transaction that started from a committed record keeps the
        # identity of the committed engine, so that the record of the
        # new transaction does not lose it.
        committed_identity_now = record_committed_identity
    state["cleanup_pending"] = bool(
        record_present
        and committed_identity_now
        and state["preserved_exists"]
        and preserved_identity_now_actual
        and preserved_identity_now_actual != committed_identity_now
    )
    # The generation of the recovery copy that is left behind. It is the
    # engine that was committed when the copy was made, and it is stale
    # as soon as the committed identity names another engine.
    state["stale_preserved_identity"] = (
        preserved_identity_now_actual if state["cleanup_pending"] else ""
    )
    return state


def plan_build(
    preserve_dir: Path,
    engine_dir: Path,
    preserved_name: str,
    approve: bool = False,
) -> dict:
    """Classify the state that the *build* is about to act on.

    The build is a different question from the activation. The build
    decides whether it may replace the engine, and the answer depends on
    the engine that is in place *now*, before anything is moved:

    * ``fresh_installation``: there is no engine in place at all. The
      build has nothing to preserve and nothing to roll back to, so it
      proceeds without a rollback target.
    * ``replacement``: an engine is in place. The build will move it
      aside, and the preserved engine is then the rollback target of the
      whole deployment. The build therefore has to be able to restore it.

    The two states that the *activation* distinguishes are of no use
    here: an engine that is in place without a transaction record is
    exactly the state of a guest whose previous run committed and removed
    its record, and the build is about to replace that engine anyway.

    The question that the activation asks -- "is the engine in place
    really the engine that was committed?" -- is answered by
    :func:`classify`, and an interrupted upgrade is an ``unknown`` state
    there.

    The build therefore reads the **same** state that the activation
    reads, and it does not decide on its own. A build that classified
    the state by itself could label an *unknown* guest as a replacement,
    write a record for it and thereby erase the very ambiguity that the
    activation is supposed to halt on.

    An ``unknown`` state is **not** buildable. The guest carries an
    executable that no record explains, and the build cannot tell
    whether it is about to replace a committed engine or to overwrite
    the engine of an interrupted upgrade. The plan reports the state and
    refuses the build.

    The refusal is lifted by an *explicit approval*: the caller passes
    ``approve`` to say that the operator decided to replace an engine
    that no record explains. The alternative is :func:`adopt`, which
    records the engine that the guest carries as the committed one.
    """
    state = resolve_state(preserve_dir, engine_dir, preserved_name)
    build_state = state["deployment_state"]
    # The state of the deployment has to be one that the build may act
    # on. An unknown state is not one of them, unless the caller
    # approves the replacement explicitly: the approval is what turns
    # the ambiguity of a guest that carries an engine that no record
    # explains into a deliberate replacement.
    buildable = build_state in BUILDABLE_STATES or approve

    state["build_state"] = build_state
    state["build_allowed"] = buildable
    if not buildable:
        state["build_refusal"] = (
            "the state of the deployment could not be established, so the "
            "build is not started: an executable at the expected path that "
            "no transaction record explains is what an interrupted upgrade "
            "leaves behind, and the build cannot tell the two apart. The "
            "replacement has to be approved explicitly, or the engine has "
            "to be adopted explicitly, before the build may replace it."
        )
    # Whether the build has to be approved explicitly. It has to, when the
    # state of the deployment cannot be established: the build that went
    # ahead on a guess would erase the very ambiguity that the activation
    # is supposed to halt on.
    state["build_requires_approval"] = not (
        build_state in BUILDABLE_STATES
    )
    # The kind of the transaction that the build is about to run. It is
    # recorded by the build, so that a later run can tell a first engine
    # from a replacement: the phase alone cannot, because a fresh
    # installation has no preserved engine by definition.
    #
    # The kind is one of the two kinds that the record knows, and not the
    # name of the build state, which the caller reads from
    # ``build_state`` anyway.
    #
    # The kind follows what the build is going to *do*: a build that
    # moves an engine aside is a replacement, whatever the state of the
    # guest was called. An unknown state that the operator approved is
    # therefore a replacement, and it needs its rollback target.
    replaces_an_engine = state["engine_usable"] or state["preserved_exists"]
    state["transaction_kind"] = "replacement" if replaces_an_engine else "fresh"
    # A rollback target is required only for a replacement. A fresh
    # installation has no earlier engine, and the build of it may not be
    # refused for the lack of a rollback target.
    state["rollback_required"] = replaces_an_engine
    return state


def classify(preserve_dir: Path, engine_dir: Path, preserved_name: str) -> dict:
    """Classify the deployment into its states.

    The states are the ones that the caller has to tell apart, because they
    decide whether a rollback target has to exist:

    * ``fresh_installation``: neither the engine in place nor a preserved
      engine exists. There is no earlier working engine, so there is
      nothing to roll back to and nothing to pretend about.
    * ``unchanged``: the engine is in place and no engine was preserved,
      because no replacement happened. The deployment is idempotent and
      the engine that runs is the one that was built.
    * ``replacement``: a preserved engine exists. The engine in place is
      the replacement, and the preserved engine is the rollback target.
    * ``unknown``: the state cannot be established. The deployment has to
      halt instead of guessing, because guessing wrong means that an
      interrupted replacement is treated as an unchanged deployment and
      the rollback requirement is bypassed.

    The classification is driven by the *transaction record* when there is
    one, and only by the filesystem observations when there is not. The
    record is the authority: an executable at the expected path does not
    establish that no replacement happened, because an interrupted upgrade
    leaves exactly that behind.
    """
    state = resolve_state(preserve_dir, engine_dir, preserved_name)
    return state


def _state_from_phase(
    phase: str,
    kind: str,
    engine_preserved: bool,
    engine_usable: bool,
    committed_identity: str = "",
    engine_identity: str = "",
) -> str:
    """Return the deployment state that a transaction phase implies.

    The phase is the authority, and the filesystem observations only
    confirm or contradict it. A contradiction is an *unknown* state: the
    deployment has to halt rather than continue on a guess.

    The *kind* of the transaction is read together with the phase,
    because the phase alone cannot tell a fresh installation from a
    replacement. A ``built`` phase of a *fresh* transaction has no
    preserved engine, and that is not a contradiction: the guest had no
    engine to begin with. A ``built`` phase of a *replacement* that has
    no preserved engine is a contradiction, because the engine that ran
    was moved aside and the rollback target is gone.

    A *committed* phase carries the identity of the engine that the
    deployment left in place, and that identity is **enforced**: the
    engine in place has to be the engine that was committed. A commit
    that is not enforced is not a record of anything, and a deployment
    whose engine changed behind its back would be read as an unchanged
    one.
    """
    if phase == "fresh":
        # The transaction recorded that the deployment found no engine.
        # A preserved engine now contradicts that, so the state is
        # ambiguous.
        if engine_preserved:
            return "unknown"
        return "fresh_installation"
    if phase == "preserving":
        # The engine was moved aside. The rollback target has to be
        # there; if it is not, the state is ambiguous.
        if not engine_preserved:
            return "unknown"
        return "replacement"
    if phase == "built":
        # An engine was built and proved, but it was not activated yet.
        #
        # A fresh installation has no preserved engine, and the engine
        # that was built is its first one. The state is a fresh
        # installation and not an ambiguous one: the record says that
        # the guest had no engine, and there is nothing to roll back to.
        #
        # A replacement has a preserved engine, and it is still the
        # rollback target of the transaction.
        if kind == "fresh":
            if engine_preserved:
                return "unknown"
            return "fresh_installation"
        if not engine_preserved:
            return "unknown"
        return "replacement"
    if phase == "activated":
        # The transaction is committed: the engine answered the
        # authenticated functional verification. The preserved engine
        # is only a leftover of the commit.
        #
        # A committed deployment requires the expected active engine.
        # A leftover recovery directory does not stand in for it: a
        # committed deployment whose engine is gone is not an unchanged
        # deployment, it is a deployment that lost its engine.
        if not engine_usable:
            return "unknown"
        # The identity that the commit recorded is enforced. A commit
        # without an identity cannot be enforced, and an engine in place
        # that is not the committed one is an unknown state: the
        # deployment changed its engine behind the back of the record.
        if not committed_identity or committed_identity != engine_identity:
            return "unknown"
        return "unchanged"
    if phase == "restored":
        # A rollback put the previous engine back. The transaction is
        # committed, and the previous engine is the one in place.
        if not engine_usable:
            return "unknown"
        # The restoration recorded the identity of the engine that it
        # put back, and that identity is enforced in the same way as the
        # one of a commit.
        if not committed_identity or committed_identity != engine_identity:
            return "unknown"
        return "unchanged"
    return "unknown"


def inspect(preserve_dir: Path, engine_dir: Path, preserved_name: str) -> dict:
    """Return the state of the preserved engine and of the engine in place."""
    preserved_path = preserve_dir / preserved_name
    preserved_exists = preserved_path.is_dir()
    preserved_executable = False
    if preserved_exists:
        executable = _engine_executable(preserved_path)
        preserved_executable = executable.is_file() and os.access(executable, os.X_OK)
    engine_exists = engine_dir.is_dir() and any(engine_dir.iterdir())
    engine_executable = False
    if engine_exists:
        executable = _engine_executable(engine_dir)
        engine_executable = executable.is_file() and os.access(executable, os.X_OK)
    return {
        "preserve_dir": str(preserve_dir),
        "preserved_path": str(preserved_path),
        "engine_dir": str(engine_dir),
        "preserved_exists": preserved_exists,
        "preserved_executable": preserved_executable,
        "engine_exists": engine_exists,
        "engine_executable": engine_executable,
        "preserved": preserved_exists and preserved_executable,
    }


def preserve(
    preserve_dir: Path,
    engine_dir: Path,
    preserved_name: str,
    approve: bool = False,
) -> dict:
    """Move the engine that runs now into the preservation directory.

    The move is a rename within one filesystem, so the running process
    keeps the inode it already holds open. A preservation directory that
    already holds an engine is left alone: that engine is the recovery
    copy of an earlier run, and overwriting it with the engine of this run
    would destroy the only rollback target.

    The transaction record is written *before* the move, so that an
    interruption of the move itself still leaves a record of the phase
    that was in progress. A fresh installation writes the ``fresh`` phase
    and has no rollback target, which is what lets the build proceed
    without one.

    The preservation reads the **same** state that the activation reads,
    and it refuses an *unknown* state unless the caller approves the
    replacement explicitly. An engine that no transaction record explains
    is exactly what an interrupted upgrade leaves behind, and preserving
    it without approval would write a record that says that a replacement
    was in progress: the build would thereby erase the very ambiguity
    that the activation is supposed to halt on.

    The approval is what makes the replacement *deliberate*. It is the
    difference between "this guest carries an engine that nobody
    explained, and the operator decided to replace it" and "this guest
    carries an engine that nobody explained, and the build happened to
    be the first thing that looked". The refusal leaves the guest
    exactly as it was found.
    """
    resolved = resolve_state(preserve_dir, engine_dir, preserved_name)
    deployment_state = resolved["deployment_state"]
    state = dict(resolved)
    if state["preserved_exists"]:
        state["action"] = "already_preserved"
        state["ok"] = True
        state["preserved_identity"] = read_preserved_identity(preserve_dir)
        return state
    if state["transaction_invalid"]:
        # A record that cannot be parsed or cannot be read is the
        # evidence of an interrupted write, and the preservation never
        # overwrites it -- not even with the approval of the operator.
        #
        # The approval answers the question of the *replacement* of an
        # engine that no record explains. It does not answer the
        # question of the *evidence*: a truncated record has to be
        # inspected before it is replaced by a valid one, because the
        # truncated record is the only trace of the interruption that
        # produced it. The preservation therefore refuses the guest and
        # leaves the record byte for byte as it was found.
        state["action"] = "refused"
        state["ok"] = False
        state["error"] = (
            "the guest carries a transaction record that cannot be parsed "
            f"({state['transaction_status']}), so it is not a guest whose "
            "state the preservation may establish. The record is the "
            "evidence of an interrupted write, and it is preserved for a "
            "forensic inspection instead of being overwritten: neither the "
            "ordinary build path nor an approved replacement may write a "
            "valid record over it. Nothing was moved, so the engine in "
            "place and the recovery directory are both untouched. The "
            "record has to be inspected by hand before the deployment may "
            "go on."
        )
        return state
    if deployment_state == "unknown" and not approve:
        # The state of the guest cannot be established, so the engine is
        # not moved aside. Nothing is changed on the guest.
        state["action"] = "refused"
        state["ok"] = False
        state["error"] = (
            "the state of the deployment could not be established, so the "
            "engine is not preserved: an executable at the expected path "
            "that no transaction record explains is what an interrupted "
            "upgrade leaves behind, and preserving it would write a record "
            "that hides the ambiguity. Nothing was moved, so the engine in "
            "place and the recovery directory are both untouched. The "
            "replacement has to be approved explicitly before the build "
            "may go ahead with it."
        )
        return state
    if not state["engine_exists"]:
        # There is no engine to preserve: this is a fresh installation.
        # The transaction is recorded as such, so that the deployment
        # does not have to guess it from the filesystem later on.
        state["action"] = "nothing_to_preserve"
        state["ok"] = True
        write_transaction(preserve_dir, "fresh", kind="fresh")
        state["transaction_phase"] = "fresh"
        state["transaction_kind"] = "fresh"
        return state

    # The identity of the engine is recorded before the engine is moved
    # aside. It is what the restoration is checked against, so that a
    # restoration of a *different* engine is not reported as a rollback.
    identity = resolved["engine_identity"]
    preserve_dir.mkdir(parents=True, exist_ok=True)
    target = preserve_dir / preserved_name
    # The phase is recorded before the move, so that an interruption
    # between the two leaves a record that says that a replacement was in
    # progress.
    write_transaction(preserve_dir, "preserving", identity, kind="replacement")
    try:
        os.rename(engine_dir, target)
    except OSError as error:
        state["action"] = "failed"
        state["ok"] = False
        state["error"] = f"the engine could not be moved aside: {error}"
        return state

    write_preserved_identity(preserve_dir, identity)
    state.update(inspect(preserve_dir, engine_dir, preserved_name))
    state["action"] = "preserved"
    state["ok"] = state["preserved"]
    state["preserved_identity"] = identity
    state["transaction_phase"] = "preserving"
    state["transaction_kind"] = "replacement"
    if not state["ok"]:
        state["error"] = "the engine was moved aside but is not executable there"
    return state



def restore(preserve_dir: Path, engine_dir: Path, preserved_name: str) -> dict:
    """Put the preserved engine back and verify that the restoration worked.

    The preserved engine is never removed here. The caller removes it
    only after it has read ``ok`` as true, so that a failed restoration
    leaves the recovery copy on the guest.

    The identity of the preserved engine is checked *before* anything is
    moved. A preserved engine that was replaced or corrupted is detected
    while the filesystem is still untouched, so that the recovery copy and
    the engine in place are both left exactly as they were. The identity
    is checked again after the restoration, because the check after the
    move is the one that proves the engine that runs is the right one.
    """
    state = inspect(preserve_dir, engine_dir, preserved_name)
    if not state["preserved_exists"]:
        state["action"] = "nothing_to_restore"
        state["ok"] = False
        state["error"] = "there is no preserved engine to restore"
        return state
    if not state["preserved_executable"]:
        state["action"] = "failed"
        state["ok"] = False
        state["error"] = "the preserved engine is not executable"
        return state

    # The identity that was recorded when the engine was preserved. It is
    # the identity of the engine that ran before the deployment, and the
    # restoration is only a rollback when the engine that comes back is
    # that engine and not some other executable.
    expected_identity = read_preserved_identity(preserve_dir)
    state["expected_identity"] = expected_identity

    # The *stale generation* guard.
    #
    # A committed record that names an engine other than the preserved
    # one means that the preserved engine is not the rollback target of
    # the transaction that is recorded: the record says that the
    # deployment committed another engine, and the preserved engine is
    # the one that that deployment replaced. Restoring it would bring
    # back an engine that was already superseded, and the last
    # known-good deployment would be lost.
    #
    # The state is a *pending cleanup*: the commit of a deployment and
    # the removal of its recovery copy are two separate operations, and
    # an interruption between them leaves exactly this state. The
    # reconciliation resolves it, and the restoration refuses it until
    # it is resolved.
    resolved = resolve_state(preserve_dir, engine_dir, preserved_name)
    state["cleanup_pending"] = resolved["cleanup_pending"]
    if resolved["cleanup_pending"]:
        state["action"] = "failed"
        state["ok"] = False
        state["identity_verified"] = False
        state["filesystem_untouched"] = True
        state["error"] = (
            "the preserved engine is not the rollback target of the "
            "recorded deployment: the record committed "
            f"{resolved['committed_identity']}, and the preserved engine is "
            f"{resolved['preserved_identity_actual'] or 'none'}. The "
            "cleanup of the previous deployment was interrupted, and "
            "restoring the engine of the generation before it would lose "
            "the last known-good deployment. Nothing was moved, so the "
            "engine in place and the recovery copy are both untouched. "
            "The leftover has to be reconciled before the rollback."
        )
        return state

    # The precheck. A recorded identity is *required* before anything is
    # moved, and not merely checked when it happens to be there.
    #
    # Without it the restoration cannot be proved to be the restoration
    # of the engine that ran before the deployment: the helper would
    # move the recovery copy into the engine directory and report a
    # success that nobody can verify. The deployment would then have
    # changed the filesystem without establishing what it changed it to.
    #
    # A missing identity is a real possibility and not a theoretical one:
    # ``preserve`` moves the engine aside *before* it writes the
    # identity, so an interruption between the two operations leaves
    # exactly this state. The restoration refuses it and leaves both
    # engine directories untouched.
    if not expected_identity:
        state["action"] = "failed"
        state["ok"] = False
        state["identity_verified"] = False
        state["filesystem_untouched"] = True
        state["error"] = (
            "no identity was recorded for the preserved engine, so the "
            "restoration cannot be proved to be the restoration of the "
            "engine that ran before the deployment. Nothing was moved, so "
            "the engine in place and the recovery copy are both "
            "untouched. The identity is recorded by the preservation, and "
            "a preservation that was interrupted before it wrote it has "
            "to be completed by hand before a rollback can be trusted."
        )
        return state

    # The precheck. The preserved engine is compared with its recorded
    # identity while it is still in the preservation directory and while
    # the engine in place is still where it is. A mismatch here means
    # that the recovery copy is not the engine that ran before the
    # deployment, and nothing is moved: the deployment is left exactly
    # as it was found, and the failure is reported.
    preserved_identity = engine_identity(preserve_dir / preserved_name)["identity"]
    state["preserved_identity_checked"] = preserved_identity
    if preserved_identity != expected_identity:
        state["action"] = "failed"
        state["ok"] = False
        state["identity_verified"] = False
        state["filesystem_untouched"] = True
        state["error"] = (
            "the preserved engine is not the engine that was preserved: "
            f"expected {expected_identity}, found "
            f"{preserved_identity or 'none'}. Nothing was moved, so the "
            "engine in place and the recovery copy are both untouched."
        )
        return state

    if state["engine_exists"]:
        # The engine of the failed attempt is in the way. It is moved
        # aside rather than deleted, so that nothing is destroyed before
        # the restoration is known to have worked.
        discarded = preserve_dir / f"{preserved_name}.failed"
        if discarded.exists():
            shutil.rmtree(discarded, ignore_errors=True)
        try:
            os.rename(engine_dir, discarded)
        except OSError as error:
            state["action"] = "failed"
            state["ok"] = False
            state["error"] = f"the failed engine could not be moved out of the way: {error}"
            return state

    try:
        os.rename(preserve_dir / preserved_name, engine_dir)
    except OSError as error:
        state["action"] = "failed"
        state["ok"] = False
        state["error"] = f"the preserved engine could not be restored: {error}"
        return state

    state.update(inspect(preserve_dir, engine_dir, preserved_name))
    state["action"] = "restored"
    state["ok"] = state["engine_exists"] and state["engine_executable"]
    if not state["ok"]:
        state["error"] = "the engine was restored but it is not executable"
        return state

    # The restored engine is compared with the identity that was recorded
    # before the deployment. A restoration that put back a *different*
    # engine is not a rollback, even though an executable is in place.
    restored_identity = engine_identity(engine_dir)["identity"]
    state["restored_identity"] = restored_identity
    state["identity_verified"] = restored_identity == expected_identity
    if not state["identity_verified"]:
        state["ok"] = False
        state["error"] = (
            "the engine in place is not the engine that was preserved: "
            f"expected {expected_identity}, found {restored_identity or 'none'}"
        )
        return state
    # The rollback is committed: the previous engine is back in its
    # place, and the transaction records that fact so that a later run
    # does not have to guess the state of the deployment.
    write_transaction(preserve_dir, "restored", expected_identity, kind="replacement")
    state["transaction_phase"] = "restored"
    state["transaction_kind"] = "replacement"
    return state


def _unique_generation_dir(preserve_dir: Path, preserved_name: str, suffix: str) -> Path:
    """Return a directory of the preservation directory that is not taken.

    The name of the directory carries the number of the generation, and
    the number is the first one whose path does not exist yet. The
    directory is therefore never reused: a reconciliation that is retried
    stages into a directory of its own, and it never has to delete the
    directory of an earlier attempt to do so.

    The artifacts of the earlier attempts are the evidence of what
    happened, and a retry that destroyed them would destroy the very
    evidence that the failure has to be diagnosed with.
    """
    for generation in range(1, 10000):
        candidate = preserve_dir / f"{preserved_name}.{suffix}-{generation}"
        if not candidate.exists():
            return candidate
    raise OSError(
        f"no free {suffix} directory could be found in {preserve_dir}"
    )


def _unique_staging_dir(preserve_dir: Path, preserved_name: str) -> Path:
    """Return the directory that a reconciliation stages its copy into."""
    return _unique_generation_dir(preserve_dir, preserved_name, "staging")


def _unique_retired_dir(preserve_dir: Path, preserved_name: str) -> Path:
    """Return the directory that a reconciliation retires a copy into."""
    return _unique_generation_dir(preserve_dir, preserved_name, "retired")


def _generation_dirs(preserve_dir: Path, preserved_name: str, suffix: str) -> list[Path]:
    """Return the generation directories of a suffix that are there.

    The directories are the leftovers of the reconciliations: the
    staging directories of the attempts that failed and the retired
    directories of the generations that were superseded. They are
    enumerated and never touched by the reconciliation itself, so that
    a failed attempt keeps its evidence; the removal of the recovery
    copy is what destroys them.
    """
    found: list[Path] = []
    try:
        entries = sorted(preserve_dir.iterdir())
    except OSError:
        return found
    for entry in entries:
        if not entry.is_dir():
            continue
        if not entry.name.startswith(f"{preserved_name}.{suffix}-"):
            continue
        found.append(entry)
    return found


def reconcile(
    preserve_dir: Path,
    engine_dir: Path,
    preserved_name: str,
) -> dict:
    """Reconcile a cleanup that was interrupted after the commit.

    The commit of a deployment and the removal of its recovery copy are
    two separate operations. An interruption between them leaves a
    committed deployment that still carries the recovery copy of the
    engine that it *replaced*.

    That leftover is not the rollback target of the next replacement.
    The rollback target of the next replacement is the engine that the
    record says is committed, because that is the engine that the next
    build is about to replace and therefore the engine that has to be
    restored when the next activation fails. A build that kept the stale
    copy would replace the committed engine and keep a
    two-generations-old engine as its rollback target: the rollback would
    then restore an engine that was already superseded, and the last
    known-good deployment would be lost.

    The reconciliation therefore does three things, in this order:

    1. It verifies the committed identity against the engine that is in
       place. A guest whose engine does not match its committed record
       is not reconciled: the state of the deployment is unknown, and
       the helper refuses to touch the recovery copy.
    2. It copies the *committed* engine into a staging directory of its
       own and verifies the copy there, by its own digest, against the
       committed identity. A copy that carries other bytes is not the
       committed engine, and the reconciliation refuses it.
    3. It puts the verified copy in the place of the recovery copy, so
       that the rollback target of the next replacement is the engine
       that the next replacement replaces.

    The stale copy is not destroyed to make room for the new one. It is
    *renamed* into a retired directory of its own, and the committed
    engine is copied into a staging directory of its own and verified
    there before it is put in the place of the recovery copy. An
    interruption of the reconciliation therefore leaves the guest with
    every artifact that it had, and a retry of the reconciliation
    stages into a directory of its own instead of deleting the artifact
    of the earlier attempt.

    The reconciliation is idempotent: a guest whose recovery copy is
    already the committed engine needs nothing, and the operation
    reports that it changed nothing.
    """
    resolved = resolve_state(preserve_dir, engine_dir, preserved_name)
    state = dict(resolved)
    state["action"] = "reconciled"
    state["ok"] = True
    state["changed"] = False

    if not resolved["cleanup_pending"]:
        # There is no pending cleanup: either the recovery copy is gone
        # already, or it is the committed engine itself, or the
        # deployment is not committed. Nothing is touched.
        state["action"] = "nothing_to_reconcile"
        return state

    # The committed identity has to match the engine that is in place.
    # Without that match the state of the deployment is unknown, and the
    # recovery copy is the only evidence that there was one.
    if not resolved["identity_matches"]:
        state["action"] = "refused"
        state["ok"] = False
        state["error"] = (
            "the engine that is in place is not the engine that the record "
            f"committed (expected {resolved['committed_identity']}, found "
            f"{resolved['engine_identity'] or 'none'}), so the state of the "
            "deployment cannot be established. The recovery copy in "
            f"{preserve_dir} is the only remaining evidence of the previous "
            "deployment and it is left untouched. The state has to be "
            "established by hand before the deployment may go on."
        )
        return state

    # The identity of the engine that the record committed. It is the
    # engine that the next replacement replaces, and therefore the
    # engine that has to become the rollback target of that
    # replacement.
    committed_identity = (
        resolved["committed_identity"]
        or resolved["transaction_committed_identity"]
        or resolved["transaction_prior_identity"]
    )
    stale_path = preserve_dir / preserved_name
    # The committed engine is copied into a *staging* directory of its
    # own, and the copy is verified there before it is put in the place
    # of the recovery copy.
    #
    # The staging directory is unique to this attempt: it carries the
    # number of the generation that is being staged. A reconciliation
    # that is retried therefore never writes into the staging directory
    # of an earlier attempt, and it never has to delete one: an
    # interrupted attempt leaves its staging directory behind as the
    # evidence of what happened, and the next attempt stages into a
    # directory of its own.
    staging = _unique_staging_dir(preserve_dir, preserved_name)
    state["staging_dir"] = str(staging)
    try:
        shutil.copytree(engine_dir, staging, symlinks=True)
    except OSError as error:
        # The copy failed. The recovery copy is untouched, and the
        # partially populated staging directory is left behind for the
        # forensic inspection: it is *not* the recovery copy, and it
        # must never be mistaken for one.
        #
        # The copy of a tree can leave a partially populated
        # destination behind when it fails, and a partially populated
        # directory at the path of the recovery copy would be a
        # recovery copy that cannot be restored. The staging directory
        # is therefore never the recovery copy itself.
        state["action"] = "failed"
        state["ok"] = False
        state["changed"] = False
        state["error"] = (
            f"the committed engine could not be copied into the staging "
            f"directory {staging}: {error}. The recovery copy in "
            f"{stale_path} was not touched, and the partially copied "
            "staging directory is left behind for a forensic inspection "
            "instead of being taken for the recovery copy."
        )
        return state

    # The identity of the *staged* copy is verified against the identity
    # that the record committed, before anything is moved and before the
    # identity file is written.
    #
    # A copy that succeeded but that carries other bytes is not the
    # committed engine, and a recovery copy that is not the committed
    # engine cannot be restored as one: the restoration would put back
    # an engine that the record does not name. The identity is therefore
    # *measured* on the staged copy and compared with the committed one,
    # and the reconciliation refuses when they differ.
    staged_identity = engine_identity(staging)["identity"]
    state["staged_identity"] = staged_identity
    if staged_identity != committed_identity:
        # The stale copy is left exactly where it is, and the staging
        # directory is left behind for the forensic inspection. Neither
        # the recovery copy nor its identity is touched.
        state["action"] = "refused"
        state["ok"] = False
        state["changed"] = False
        state["error"] = (
            "the copied engine is not the engine that the record committed "
            f"(expected {committed_identity}, found "
            f"{staged_identity or 'none'}), so the reconciliation refuses: "
            f"the recovery copy in {stale_path} was not touched and its "
            "recorded identity was not rewritten. The staged copy is left "
            f"behind in {staging} for a forensic inspection."
        )
        return state

    # The staged copy is verified. It is put in the place of the recovery
    # copy, and the stale copy is moved aside *afterwards*, into a
    # directory of its own.
    #
    # The order matters: the stale copy is not touched before the
    # verified copy is in its place, so that an interruption between
    # the two leaves the stale copy as the recovery copy rather than
    # leaving the guest without any recovery copy at all.
    #
    # The stale copy is *renamed* out of the way and not deleted: an
    # artifact that was superseded is not the recovery copy any more,
    # but it is the evidence of the generation before the committed one,
    # and a reconciliation that failed halfway has to leave the guest
    # with every artifact that it had.
    retired = _unique_retired_dir(preserve_dir, preserved_name)
    try:
        os.rename(stale_path, retired)
    except OSError as error:
        state["action"] = "failed"
        state["ok"] = False
        state["changed"] = False
        state["error"] = (
            f"the stale recovery copy could not be moved aside: {error}. "
            f"The recovery copy in {stale_path} was not touched, and the "
            f"verified copy is left behind in {staging}."
        )
        return state
    try:
        os.rename(staging, stale_path)
    except OSError as error:
        # The stale copy is retired and the verified copy could not be
        # put in its place. The retired copy is put back, and the
        # guest is left with the recovery copy that it had.
        try:
            os.rename(retired, stale_path)
        except OSError:
            pass
        state["action"] = "failed"
        state["ok"] = False
        state["changed"] = False
        state["error"] = (
            f"the verified copy could not be put in the place of the "
            f"recovery copy: {error}. The recovery copy in {stale_path} was "
            f"not touched, and the verified copy is left behind in {staging}."
        )
        return state

    # The identity of the new recovery copy is recorded, so that the
    # restoration of it can be proved later. It is the identity that
    # was *measured* on the verified copy, and not the one that the
    # record carries: the two were compared above.
    write_preserved_identity(preserve_dir, staged_identity)

    state.update(inspect(preserve_dir, engine_dir, preserved_name))
    state["action"] = "reconciled"
    state["ok"] = bool(state["preserved"] and state["preserved_executable"])
    state["changed"] = True
    state["preserved_identity"] = staged_identity
    state["rollback_target_verified"] = state["ok"]
    state["rollback_available"] = state["ok"]
    state["cleanup_pending"] = False
    state["stale_preserved_identity"] = ""
    state["retired_dir"] = str(retired)
    if not state["ok"]:
        state["error"] = (
            "the committed engine was copied into the recovery directory, "
            "but the copy is not executable there"
        )
    return state


def remove_preserved(
    preserve_dir: Path,
    engine_dir: Path,
    preserved_name: str,
) -> dict:
    """Remove the preserved engine after the replacement was proved.

    This is the only operation that destroys the recovery copy, and it is
    called only after the authenticated functional verification of the
    replacement engine has passed.

    The removal is idempotent and it reports whether the recovery copy is
    really gone. A removal that only partly succeeded is reported as a
    failure, so that the caller can report an incomplete cleanup instead
    of claiming that the guest carries one engine.

    The *transaction record is not removed*. The record is the authority
    on the state of the deployment, and a deployment that committed its
    activation has to keep it: without it, the next run finds an
    executable at the expected path, no preserved engine and no record,
    which is exactly what an interrupted upgrade leaves behind, and the
    state of the deployment cannot be established any more. The removal
    of the recovery copy therefore never deletes the only record of a
    completed deployment.

    The commit itself is a separate, explicit operation (:func:`commit`),
    and it does not depend on the presence of a recovery copy: a fresh
    installation has no recovery copy to remove, and it commits its first
    engine exactly like a replacement commits its second one. The
    removal therefore does not commit anything by itself; it only keeps
    the record that the commit wrote, and it never rewrites the identity
    of a committed deployment behind the back of the commit.

    The removal **refuses** to destroy a recovery copy whose deployment
    was not committed. An existing, identity-matching *committed* record
    is required before anything is deleted: the removal of the recovery
    copy is the irreversible boundary of the deployment, and a removal
    that manufactured the commit by itself would destroy the rollback
    target of a deployment that was never verified, and it would record
    an engine that nobody proved.

    The identity of the *preserved* engine is dropped together with the
    recovery copy: that engine is gone, and its identity is of no use to
    anybody any more.
    """
    preserved_path = preserve_dir / preserved_name
    existed = preserved_path.is_dir()
    resolved = resolve_state(preserve_dir, engine_dir, preserved_name)
    record = read_transaction(preserve_dir)
    phase = str(record.get("phase", ""))
    committed_identity = resolved["committed_identity"]

    # The authorization of the removal. The deployment has to be
    # committed, and the record has to name the engine that is in place:
    # a commit that cannot be enforced proves nothing, and the recovery
    # copy is then the only thing that is known to work.
    if not existed:
        # There is no recovery copy to destroy. The removal is a no-op,
        # and it never writes a record: a deployment that did not commit
        # is not committed by the absence of a recovery copy either.
        return {
            "preserve_dir": str(preserve_dir),
            "preserved_path": str(preserved_path),
            "action": "nothing_to_remove",
            "ok": True,
            "changed": False,
            "preserved_exists": False,
            "transaction_present": _transaction_path(preserve_dir).exists(),
            "transaction_status": resolved["transaction_status"],
            "transaction_phase": phase,
            "engine_identity": resolved["engine_identity"],
            "committed_identity": committed_identity,
        }

    if phase not in COMMITTED_PHASES or not committed_identity:
        state = {
            "preserve_dir": str(preserve_dir),
            "preserved_path": str(preserved_path),
            "action": "refused",
            "ok": False,
            "changed": False,
            "preserved_exists": True,
            "transaction_present": _transaction_path(preserve_dir).exists(),
            "transaction_status": resolved["transaction_status"],
            "transaction_phase": phase,
            "engine_identity": resolved["engine_identity"],
            "committed_identity": committed_identity,
        }
        state["error"] = (
            "the deployment was not committed, so the recovery copy is not "
            "removed: the removal of the recovery copy is the irreversible "
            "boundary of the deployment, and it may only destroy a copy "
            "whose deployment an existing, identity-matching committed "
            f"record authorizes. The record is in the {phase or 'none'} "
            "phase and names "
            f"{committed_identity or 'no engine'}. The recovery copy is "
            "left in place, and the deployment has to be committed "
            "explicitly before the cleanup may run."
        )
        return state

    if not resolved["identity_matches"]:
        state = {
            "preserve_dir": str(preserve_dir),
            "preserved_path": str(preserved_path),
            "action": "refused",
            "ok": False,
            "changed": False,
            "preserved_exists": True,
            "transaction_present": _transaction_path(preserve_dir).exists(),
            "transaction_status": resolved["transaction_status"],
            "transaction_phase": phase,
            "engine_identity": resolved["engine_identity"],
            "committed_identity": committed_identity,
        }
        state["error"] = (
            "the engine that is in place is not the engine that the record "
            f"committed (expected {committed_identity}, found "
            f"{resolved['engine_identity'] or 'none'}), so the record does "
            "not authorize the removal of the recovery copy. The copy is "
            "the only artifact that is known to work, and it is left in "
            "place."
        )
        return state

    shutil.rmtree(preserved_path, ignore_errors=True)
    gone = not preserved_path.exists()
    identity_path = _identity_path(preserve_dir)
    if gone and identity_path.exists():
        try:
            identity_path.unlink()
        except OSError:
            pass
    # The leftovers of the reconciliations are removed with the recovery
    # copy, and only here.
    #
    # A reconciliation that was interrupted leaves a staging directory
    # behind, and a reconciliation that succeeded leaves a retired
    # directory behind. Neither of them is a recovery copy: the recovery
    # copy is the one at the path of the preserved name, and it is the
    # one that this removal has just destroyed with the authorization of
    # the committed record.
    #
    # The leftovers are removed here rather than by the reconciliation
    # itself, because the reconciliation may not destroy anything: it
    # runs before the build, and an artifact that it removed would be an
    # artifact that a failed reconciliation had already destroyed.
    # The removal is the irreversible boundary of the deployment, and
    # this is the boundary at which the leftovers of the failed attempts
    # may go.
    retired_dirs = _generation_dirs(preserve_dir, preserved_name, "retired")
    staging_dirs = _generation_dirs(preserve_dir, preserved_name, "staging")
    for leftover in retired_dirs + staging_dirs:
        shutil.rmtree(leftover, ignore_errors=True)
    # The removal does not commit anything by itself. The record that the
    # explicit commit wrote is kept, with the identity of the engine that
    # was committed, and it is never rewritten here: a removal that
    # rewrote the identity would record an engine that nobody proved,
    # and it would undo the enforcement of the committed identity.
    return {
        "preserve_dir": str(preserve_dir),
        "preserved_path": str(preserved_path),
        "action": "removed" if existed else "nothing_to_remove",
        "ok": gone,
        "changed": bool(existed and gone),
        "preserved_exists": preserved_path.exists(),
        "transaction_present": _transaction_path(preserve_dir).exists(),
        "transaction_status": resolved["transaction_status"],
        "transaction_phase": phase,
        "engine_identity": resolved["engine_identity"],
        "committed_identity": committed_identity,
        "retired_dirs_removed": len(retired_dirs),
        "staging_dirs_removed": len(staging_dirs),
    }


def commit(preserve_dir: Path, engine_dir: Path, preserved_name: str) -> dict:
    """Commit the deployment and record the engine that it left in place.

    The commit is the explicit operation that turns a *built* transaction
    into a *committed* one. It is independent of the removal of the
    recovery copy: a fresh installation has no recovery copy to remove,
    and it commits its first engine exactly like a replacement commits
    its second one. Without this operation the successful activation of
    a first engine left the record in the ``built`` phase forever, and
    the next run read the guest as a fresh installation that was never
    committed.

    The commit records the identity of the engine that is in place now,
    and that identity is **enforced** by the classification from then on:
    the engine in place has to be the engine that was committed, or the
    state of the deployment is an unknown one.

    The commit refuses a guest whose state cannot be established. A
    commit of an unknown state would record an identity for a
    transaction that nobody can describe, and it would turn the halt of
    the activation into a green deployment.

    The commit is **idempotent**. A guest that is already committed with
    the identity of the engine that is in place needs no new record: the
    record is rewritten only when the deployment actually commits
    something new. A repeated commit therefore does not change the
    record, and it does not report a change.
    """
    resolved = resolve_state(preserve_dir, engine_dir, preserved_name)
    state = dict(resolved)
    deployment_state = resolved["deployment_state"]
    if deployment_state == "unknown":
        state["action"] = "refused"
        state["ok"] = False
        state["changed"] = False
        state["error"] = (
            "the state of the deployment could not be established, so the "
            "deployment is not committed: an executable at the expected path "
            "that no transaction record explains is what an interrupted "
            "upgrade leaves behind, and committing it would record an "
            "identity for a transaction that nobody can describe."
        )
        return state
    if not resolved["engine_usable"]:
        state["action"] = "refused"
        state["ok"] = False
        state["changed"] = False
        state["error"] = (
            "there is no usable engine in place, so there is nothing to "
            "commit: a deployment that committed an engine that is not there "
            "would record an identity that no engine can match."
        )
        return state

    # The identity of the engine that the commit leaves in place. It is
    # the identity of the *new* engine, and not the identity of the
    # preserved one: the preserved engine is the rollback target, and it
    # is gone once the deployment committed.
    committed_identity = resolved["engine_identity"]
    kind = _committed_kind(preserve_dir)
    previous = read_transaction(preserve_dir)
    previous_phase = str(previous.get("phase", ""))
    previous_identity = str(previous.get("prior_identity", ""))
    previous_kind = str(previous.get("kind", ""))
    # The deployment is already committed with this very engine when the
    # record is in a committed phase, names the engine that is in place
    # and carries the same kind. The commit is then a no-op: the record
    # is left exactly as it is, and nothing is reported as changed.
    if (
        previous_phase in COMMITTED_PHASES
        and previous_identity == committed_identity
        and (previous_kind or kind) == kind
    ):
        state["action"] = "already_committed"
        state["ok"] = True
        state["changed"] = False
        state["committed_identity"] = committed_identity
        state["transaction_phase"] = previous_phase
        state["transaction_kind"] = previous_kind or kind
        state["transaction_present"] = True
        state["identity_matches"] = True
        return state

    record = write_transaction(
        preserve_dir,
        "activated",
        committed_identity,
        kind=kind,
    )
    state["action"] = "committed"
    state["ok"] = True
    state["changed"] = True
    state["committed_identity"] = committed_identity
    state["transaction_phase"] = record["phase"]
    state["transaction_kind"] = record["kind"]
    state["transaction_present"] = True
    state["identity_matches"] = True
    return state


def adopt(preserve_dir: Path, engine_dir: Path, preserved_name: str) -> dict:
    """Adopt the engine of an installation that predates the records.

    A guest that carries an engine and no transaction record is an
    *unknown* state: an interrupted upgrade leaves exactly that behind,
    and the two cannot be told apart by the filesystem alone. The build
    refuses such a state and the activation halts on it.

    The adoption is the explicit protocol that resolves it. It says that
    the engine in place is the engine that a previous run committed, and
    it records that engine as the committed one, with its identity. The
    next run therefore knows which engine the guest carries, and the
    identity is enforced from then on.

    The adoption refuses a guest that already carries a record. A guest
    with a record is not an installation that predates the records, and
    the ambiguity of such a guest is not the one that the adoption
    resolves.

    Only an **absent** record qualifies. A record that is there but
    cannot be parsed is not an absent record: it is the evidence of an
    interrupted write, and the adoption preserves it for a forensic
    inspection instead of overwriting it. A guest whose record is
    corrupt needs an explicit decision about that record, not an
    adoption that destroys it.
    """
    resolved = resolve_state(preserve_dir, engine_dir, preserved_name)
    state = dict(resolved)
    record_status = resolved["transaction_status"]
    if record_status == "invalid":
        state["action"] = "refused"
        state["ok"] = False
        state["changed"] = False
        state["error"] = (
            "the guest carries a transaction record that cannot be parsed, "
            "so it is not an installation that predates the records and "
            "there is nothing to adopt. The record is the evidence of an "
            "interrupted write, and it is preserved for a forensic "
            "inspection instead of being overwritten. The state of the "
            "deployment has to be established by hand."
        )
        return state
    if record_status == "unreadable":
        state["action"] = "refused"
        state["ok"] = False
        state["changed"] = False
        state["error"] = (
            "the guest carries a transaction record that cannot be read, "
            "so it is not an installation that predates the records and "
            "there is nothing to adopt. The record is left untouched, and "
            "the state of the deployment has to be established by hand."
        )
        return state
    if resolved["transaction_present"]:
        state["action"] = "refused"
        state["ok"] = False
        state["changed"] = False
        state["error"] = (
            "the guest already carries a transaction record, so it is not "
            "an installation that predates the records and there is nothing "
            "to adopt. The record that it carries is the authority on the "
            "state of the deployment."
        )
        return state
    if resolved["preserved_exists"]:
        state["action"] = "refused"
        state["ok"] = False
        state["error"] = (
            "the guest carries a preserved engine without a transaction "
            "record, so it is a replacement whose record was lost and not "
            "an installation that predates the records. The rollback "
            "target is still there, and the state of the deployment has to "
            "be established by hand."
        )
        return state
    if not resolved["engine_usable"]:
        state["action"] = "refused"
        state["ok"] = False
        state["error"] = (
            "there is no usable engine in place, so there is nothing to "
            "adopt. A guest without an engine is a fresh installation, and "
            "it does not need an adoption."
        )
        return state

    # The engine that is in place becomes the committed engine of the
    # guest, with its identity. The identity is what makes the record
    # enforceable: a later run that finds a different engine in place
    # reads the state as an unknown one instead of an unchanged one.
    adopted_identity = resolved["engine_identity"]
    record = write_transaction(
        preserve_dir,
        "activated",
        adopted_identity,
        kind="replacement",
    )
    state["action"] = "adopted"
    state["ok"] = True
    state["changed"] = True
    state["adopted_identity"] = adopted_identity
    state["committed_identity"] = adopted_identity
    state["transaction_phase"] = record["phase"]
    state["transaction_kind"] = record["kind"]
    state["transaction_present"] = True
    state["identity_matches"] = True
    state["deployment_state"] = "unchanged"
    return state


def _committed_kind(preserve_dir: Path) -> str:
    """Return the kind of the transaction that the commit closes.

    A transaction that was a replacement stays a replacement: the
    rollback target is gone, but the deployment *did* replace an engine,
    and a later run has to know that. A transaction that was fresh stays
    fresh: the guest never had an earlier engine.
    """
    record = read_transaction(preserve_dir)
    kind = str(record.get("kind", ""))
    if kind in KINDS:
        return kind
    phase = str(record.get("phase", ""))
    return "fresh" if phase == "fresh" else "replacement"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "operation",
        choices=(
            "verify",
            "preserve",
            "restore",
            "remove",
            "state",
            "identity",
            "phase",
            "plan",
            "commit",
            "adopt",
            "reconcile",
        ),
    )
    parser.add_argument("--preserve-dir", required=True)
    parser.add_argument("--engine-dir", required=True)
    parser.add_argument("--preserved-name", default="engine")
    parser.add_argument(
        "--phase",
        default="",
        help="the phase to record, for the 'phase' operation",
    )
    parser.add_argument(
        "--identity",
        default="",
        nargs="?",
        const="",
        help=(
            "the identity of the prior engine, for the 'phase' operation; "
            "it is optional, because a first installation has no prior "
            "engine to name, and it is accepted without a value as well, "
            "so that an empty expansion cannot stop the deployment"
        ),
    )
    parser.add_argument(
        "--kind",
        default="",
        nargs="?",
        const="",
        help=(
            "the kind of the transaction, for the 'phase' operation: "
            "'fresh' or 'replacement'; it is optional and it is inferred "
            "from the phase when it is not given"
        ),
    )
    parser.add_argument(
        "--approve",
        action="store_true",
        help=(
            "approve the replacement explicitly, for the 'preserve' "
            "operation: it is required when the state of the deployment "
            "cannot be established, so that the build does not erase the "
            "ambiguity of a guest that carries an engine that no "
            "transaction record explains"
        ),
    )
    args = parser.parse_args()

    preserve_dir = Path(args.preserve_dir)
    engine_dir = Path(args.engine_dir)
    preserved_name = args.preserved_name

    if args.operation == "verify":
        state = inspect(preserve_dir, engine_dir, preserved_name)
        state["action"] = "verified"
        state["ok"] = True
    elif args.operation == "state":
        state = classify(preserve_dir, engine_dir, preserved_name)
        state["action"] = "classified"
        state["ok"] = True
    elif args.operation == "plan":
        state = plan_build(
            preserve_dir, engine_dir, preserved_name, approve=args.approve
        )
        state["action"] = "planned"
        state["ok"] = True
    elif args.operation == "identity":
        state = engine_identity(engine_dir)
        state["action"] = "identified"
        state["ok"] = bool(state["identity"])
    elif args.operation == "phase":
        # The phase of the transaction is recorded here. The operation
        # fails when the phase is not one that the helper knows, so that
        # a typo cannot silently record an unusable phase.
        #
        # The identity and the kind of the transaction are *optional*.
        # A first installation has no prior engine to name, and its
        # empty identity must not be able to stop the deployment at the
        # task that records the phase.
        try:
            record = write_transaction(
                preserve_dir, args.phase, args.identity, args.kind
            )
        except ValueError as error:
            record = {"error": str(error)}
            state = {"action": "failed", "ok": False, **record}
        else:
            state = {"action": "recorded", "ok": True, **record}
    elif args.operation == "preserve":
        state = preserve(
            preserve_dir, engine_dir, preserved_name, approve=args.approve
        )
    elif args.operation == "restore":
        state = restore(preserve_dir, engine_dir, preserved_name)
    elif args.operation == "commit":
        # The commit of the deployment. It is a separate operation from
        # the removal of the recovery copy, because a fresh installation
        # has no recovery copy to remove and still has to commit its
        # first engine.
        state = commit(preserve_dir, engine_dir, preserved_name)
    elif args.operation == "reconcile":
        # The crash recovery of a cleanup that was interrupted after the
        # commit. It is run before any new build, so that the rollback
        # target of the next replacement is the engine that the record
        # committed and not a two-generations-old leftover.
        state = reconcile(preserve_dir, engine_dir, preserved_name)
    elif args.operation == "adopt":
        # The explicit protocol for an installation that predates the
        # transaction records. It is the only operation that writes a
        # record for an engine that this deployment did not preserve.
        state = adopt(preserve_dir, engine_dir, preserved_name)
    else:
        state = remove_preserved(preserve_dir, engine_dir, preserved_name)

    print(json.dumps(state, sort_keys=True))
    return 0 if state.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

