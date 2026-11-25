#!/usr/bin/env python3
"""The host-local activation transaction of the Basalt engine.

This module is the **single** activation authority of the role. The
predecessor had two: ``activate_basalt.sh`` armed a detached watchdog and
``tasks/activate.yml`` started the systemd service directly. The two were
independent, they raced, and neither established the invariant this ACT
requires:

    No operation may interrupt the incumbent until a host-local recovery
    transaction is persistently recorded, independently armed and verified.

The transaction below is a real state machine. Every transition is written
to a durable journal *before* it is attempted, every transition is verified
afterwards, and every failure path ends in a bounded, idempotent rollback
that is owned by exactly one process.

The state machine
-----------------

    NEW
      |  the exclusive lock is taken and the transaction is recorded
      v
    CONTRACT_VALIDATED   the incumbent's recovery contract is checked
      |  the recovery supervisor is armed and *positively acknowledges* it
      v
    RECOVERY_ARMED
      |  the incumbent's state is discovered fail-closed
      |  the incumbent is stopped and its processes and GPU allocations
      |  are verified to be released
      v
    INCUMBENT_STOPPED
      |  the engine is started under one identified supervisor
      v
    BASALT_STARTED
      |  the model identity, the context, an authenticated inference and
      |  the residency are verified
      v
    BASALT_READY
      |  the transaction is committed and the recovery is disarmed
      v
    COMMITTED

Any failure after ``RECOVERY_ARMED`` enters ``ROLLING_BACK``: the engine is
stopped and verified to be stopped, the incumbent is restored and verified to
be running, and the transaction ends in ``ROLLED_BACK`` or ``FAILED``.

The recovery owner
------------------

The rollback has **one** owner: the recovery supervisor, a host-local systemd
unit that the transaction arms *before* it touches the incumbent. The
controller never restores the incumbent itself; it asks the supervisor to do
it. That is what makes the recovery survive a disconnected controller, and
what keeps the wrapper and the supervisor from both restoring the incumbent.

An arbitrary PID file, a successful port probe, or the survival of a detached
process do **not** establish that the recovery is armed. The transaction
requires a positive acknowledgement from the supervisor: the supervisor must
have written its own armed record, with its own identity and its own
timestamp, before the incumbent is stopped.

Adapters
--------

The state machine takes its environment through **adapters**, so that the
real state machine can be exercised against synthetic service adapters at
every transition and every failure point, without ever touching a live
host's inference engines.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import subprocess
import time
import uuid

# --- the states ------------------------------------------------------------

NEW = "NEW"
CONTRACT_VALIDATED = "CONTRACT_VALIDATED"
RECOVERY_ARMED = "RECOVERY_ARMED"
INCUMBENT_STOPPED = "INCUMBENT_STOPPED"
BASALT_STARTED = "BASALT_STARTED"
BASALT_READY = "BASALT_READY"
COMMITTED = "COMMITTED"
ROLLING_BACK = "ROLLING_BACK"
ROLLED_BACK = "ROLLED_BACK"
FAILED = "FAILED"

#: The states in which the recovery is live.
RECOVERY_LIVE_STATES = (RECOVERY_ARMED, INCUMBENT_STOPPED, BASALT_STARTED,
                        BASALT_READY, ROLLING_BACK)

# --- the result codes ------------------------------------------------------

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_LOCK_BUSY = 2
EXIT_NOT_ARMED = 3
EXIT_INCUMBENT_UNKNOWN = 4
EXIT_READINESS_FAILED = 5
EXIT_ROLLBACK_FAILED = 6

#: The **resident set** a resident engine must report, in bytes. The
#: engine places a 38.0 GiB model and a 26.8 GiB n-gram table in its
#: address space in the RAM-resident mode, so a resident engine's tree
#: is tens of gigabytes. The threshold is a quarter of the model's own
#: size: it is comfortably below the resident figure and comfortably
#: above a process that has loaded nothing.
RESIDENCY_RSS_THRESHOLD_BYTES = 10 << 30

#: The **locked** memory a resident engine must report, in bytes, where
#: the host reports it at all. The n-gram table's own row in the
#: engine's log says it is "locked into RAM".
RESIDENCY_LOCKED_THRESHOLD_BYTES = 1 << 30


class TransactionError(RuntimeError):
    """The transaction cannot continue.

    ``exit_code`` is the process exit code the CLI must report.
    """

    def __init__(self, message: str, exit_code: int = EXIT_FAILED,
                 detail: dict | None = None):
        super().__init__(message)
        self.exit_code = exit_code
        self.detail = detail or {}


# --- the journal -----------------------------------------------------------


class Journal:
    """The durable record of the transaction.

    The journal is append-only and fsynced: a transition is *recorded before
    it is attempted*, so a transaction that dies in the middle of a
    transition is still recoverable and still attributable.
    """

    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)

    def append(self, record: dict) -> None:
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def read(self) -> list:
        if not os.path.exists(self.path):
            return []
        out = []
        with open(self.path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return out

    def state(self) -> str | None:
        records = self.read()
        return records[-1].get("state") if records else None


class Lock:
    """The exclusive activation lock.

    Two activations must never run at the same time: they would both be
    entitled to stop the incumbent and start the engine.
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
                raise TransactionError(
                    "another activation transaction holds the lock %s" % self.path,
                    EXIT_LOCK_BUSY)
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


# --- the adapters ----------------------------------------------------------


class Adapter:
    """The interface every environment adapter implements."""

    name = "adapter"

    # the incumbent
    def incumbent_status(self) -> dict:
        """The incumbent's state.

        The result must be **determinate**: ``{"state": "running"}`` or
        ``{"state": "stopped"}``. Anything else (a failure, an empty
        answer, an unparsable answer) is an *indeterminate* state, and the
        transaction refuses to continue. An indeterminate status is never
        evidence that the incumbent is stopped.
        """
        raise NotImplementedError

    def incumbent_stop(self) -> None:
        raise NotImplementedError

    def incumbent_start(self) -> None:
        raise NotImplementedError

    def incumbent_pids(self) -> list:
        raise NotImplementedError

    def gpu_allocations(self) -> list:
        """The GPU allocations of the incumbent, as a list of records."""
        raise NotImplementedError

    # the recovery supervisor
    def arm_recovery(self, contract: dict) -> dict:
        """Arm the recovery and return the supervisor's acknowledgement.

        The acknowledgement must carry ``armed: True`` and the supervisor's
        own identity. A watchdog PID file is not an acknowledgement.
        """
        raise NotImplementedError

    def disarm_recovery(self) -> None:
        raise NotImplementedError

    def request_rollback(self, reason: str) -> None:
        """Ask the recovery supervisor to restore the incumbent."""
        raise NotImplementedError

    # the engine
    def engine_start(self) -> None:
        raise NotImplementedError

    def engine_stop(self) -> None:
        raise NotImplementedError

    def engine_pids(self) -> list:
        raise NotImplementedError

    def engine_identity(self) -> dict:
        """The engine's own identity: model, context and residency."""
        raise NotImplementedError

    def authenticated_inference(self) -> dict:
        """One authenticated inference against the running engine."""
        raise NotImplementedError


# --- the transaction -------------------------------------------------------


class Transaction:
    """The activation transaction.

    Every step is verified. A step that cannot be verified raises, and the
    transaction enters the rollback path.
    """

    def __init__(self, adapters: Adapter, journal: Journal, lock: Lock,
                 params: dict | None = None, clock=time.time, monotonic=time.monotonic):
        self.adapters = adapters
        self.journal = journal
        self.lock = lock
        self.params = params or {}
        self.clock = clock
        self.monotonic = monotonic
        self.transaction_id = self.params.get("transaction_id") or uuid.uuid4().hex
        self.state = NEW
        self.events: list = []
        self.started = self.monotonic()

    # --- the journal helpers ------------------------------------------------

    def _record(self, state: str, **fields) -> None:
        self.state = state
        entry = {
            "state": state,
            "transaction_id": self.transaction_id,
            "at": self.clock(),
            "elapsed_s": round(self.monotonic() - self.started, 3),
        }
        entry.update(fields)
        self.events.append(entry)
        self.journal.append(entry)

    def _fail(self, message: str, exit_code: int = EXIT_FAILED, **fields) -> None:
        raise TransactionError(message, exit_code, fields)

    # --- the steps ----------------------------------------------------------

    def validate_recovery_contract(self) -> dict:
        """Validate the incumbent's recovery contract.

        The contract is the pair of commands that stop and restore the
        incumbent with its complete effective configuration. It is
        validated *before* anything is stopped, and the validation is
        recorded.
        """
        contract = self.params.get("recovery_contract") or {}
        missing = [name for name in ("stop", "start", "status") if not contract.get(name)]
        if missing:
            self._fail("the recovery contract is incomplete; missing %s" % missing,
                       EXIT_NOT_ARMED)
        for name in ("stop", "start", "status"):
            if not isinstance(contract[name], list) or not contract[name]:
                self._fail("the recovery contract's %s is not a command list" % name,
                           EXIT_NOT_ARMED)
        if not contract.get("profile"):
            self._fail("the recovery contract names no incumbent profile",
                       EXIT_NOT_ARMED)
        self._record(CONTRACT_VALIDATED, contract=contract)
        return contract

    def arm_recovery(self) -> dict:
        """Arm the recovery and require a positive acknowledgement."""
        ack = self.adapters.arm_recovery(self.params.get("recovery_contract") or {})
        if not isinstance(ack, dict) or ack.get("armed") is not True:
            self._fail("the recovery supervisor did not acknowledge the arming; "
                       "a PID file is not an acknowledgement",
                       EXIT_NOT_ARMED, acknowledgement=ack)
        if not ack.get("supervisor"):
            self._fail("the recovery acknowledgement names no supervisor",
                       EXIT_NOT_ARMED, acknowledgement=ack)
        self._record(RECOVERY_ARMED, acknowledgement=ack)
        return ack

    def discover_incumbent(self) -> dict:
        """Discover the incumbent's state, fail-closed.

        A status command that fails, answers nothing, or answers something
        that cannot be parsed is **indeterminate**, and an indeterminate
        status never authorises anything.
        """
        try:
            status = self.adapters.incumbent_status()
        except Exception as exc:  # noqa: BLE001
            self._fail("the incumbent's status command failed: %s" % exc,
                       EXIT_INCUMBENT_UNKNOWN)
            return {}  # unreachable
        if not isinstance(status, dict):
            self._fail("the incumbent's status command returned %r" % (status,),
                       EXIT_INCUMBENT_UNKNOWN)
        state = status.get("state")
        if state not in ("running", "stopped"):
            self._fail("the incumbent's state is indeterminate (%r); it is not "
                       "evidence that the incumbent is stopped" % (state,),
                       EXIT_INCUMBENT_UNKNOWN, status=status)
        self._record(self.state, incumbent_status=status)
        return status

    def stop_incumbent(self) -> None:
        """Stop the incumbent, and verify that it is really gone.

        The stop happens only after the recovery is armed and acknowledged.
        """
        if self.state != RECOVERY_ARMED:
            self._fail("the incumbent may not be stopped before the recovery is "
                       "armed; the transaction is in state %s" % self.state,
                       EXIT_NOT_ARMED)
        status = self.discover_incumbent()
        if status.get("state") == "running":
            self.adapters.incumbent_stop()
        deadline = self.monotonic() + float(self.params.get("stop_timeout_s", 120))
        while self.monotonic() < deadline:
            pids = self.adapters.incumbent_pids()
            allocations = self.adapters.gpu_allocations()
            if not pids and not allocations:
                break
            time.sleep(1.0)
        else:
            self._fail("the incumbent's processes or GPU allocations were not "
                       "released", EXIT_INCUMBENT_UNKNOWN,
                       pids=self.adapters.incumbent_pids(),
                       allocations=self.adapters.gpu_allocations())
        pids = self.adapters.incumbent_pids()
        allocations = self.adapters.gpu_allocations()
        if pids or allocations:
            self._fail("the incumbent's processes or GPU allocations were not "
                       "released", EXIT_INCUMBENT_UNKNOWN,
                       pids=pids, allocations=allocations)
        self._record(INCUMBENT_STOPPED, released_pids=0, released_allocations=0)

    def start_engine(self) -> None:
        """Start the engine under its one identified supervisor."""
        self.adapters.engine_start()
        pids = self.adapters.engine_pids()
        if len(pids) != 1:
            self._fail("the engine must run under exactly one identified "
                       "supervisor, but %d engine processes are running" % len(pids),
                       EXIT_READINESS_FAILED, pids=pids)
        self._record(BASALT_STARTED, engine_pids=pids)

    def verify_readiness(self) -> dict:
        """Verify the model identity, the context, an inference and residency.

        A successful ``/v1/models`` alone does not establish readiness: the
        endpoint answers before the model is loaded. The identity is
        therefore checked against the model the transaction was given, the
        context is checked against the configured context, an authenticated
        inference must succeed, and the residency must be established.

        The engine loads its model **asynchronously**: the status surface
        answers with ``loaded: false`` while the 26.8 GiB table is being
        mapped. The readiness therefore waits, **bounded**, for the model
        to be loaded, and a model that never loads is a failure.
        """
        identity = self.adapters.engine_identity()
        residency = None
        if hasattr(self.adapters, "engine_residency"):
            residency = self.adapters.engine_residency()
            identity["residency"] = residency
            identity["resident"] = bool(residency.get("resident"))
        deadline = self.monotonic() + float(self.params.get("load_timeout_s", 4200))
        while (self.monotonic() < deadline
               and identity.get("loaded") is not True
               and self.adapters.engine_identity().get("loaded") is not True):
            time.sleep(5.0)
            identity = self.adapters.engine_identity()
        if identity.get("loaded") is not True:
            self._fail("the engine's model was not loaded within the readiness "
                       "budget", EXIT_READINESS_FAILED, identity=identity)
        expected_model = self.params.get("expected_model")
        if expected_model and identity.get("model") != expected_model:
            self._fail("the running engine serves %r and %r was expected"
                       % (identity.get("model"), expected_model),
                       EXIT_READINESS_FAILED, identity=identity)
        expected_context = self.params.get("expected_context")
        if expected_context and identity.get("max_context") != expected_context:
            self._fail("the running engine's context is %r and %r was expected"
                       % (identity.get("max_context"), expected_context),
                       EXIT_READINESS_FAILED, identity=identity)
        inference = self.adapters.authenticated_inference()
        if not inference.get("ok"):
            self._fail("the running engine did not answer an authenticated "
                       "inference", EXIT_READINESS_FAILED, inference=inference)
        if not identity.get("resident"):
            self._fail("the engine's weights are not resident where they must "
                       "be", EXIT_READINESS_FAILED, identity=identity)
        if identity.get("loaded") is not True:
            self._fail("the engine's model is not loaded", EXIT_READINESS_FAILED,
                       identity=identity)
        self._record(BASALT_READY, identity=identity, inference=inference)
        return identity

    def commit(self) -> None:
        """Commit the transaction explicitly."""
        self._record(COMMITTED)
        try:
            self.adapters.disarm_recovery()
        except Exception as exc:  # noqa: BLE001
            self._fail("the transaction committed but the recovery could not be "
                       "disarmed: %s" % exc)

    # --- the rollback -------------------------------------------------------

    def rollback(self, reason: str) -> None:
        """Restore the incumbent, through the one recovery owner.

        The rollback is bounded and idempotent: it may be executed more than
        once, and a second execution is a no-op that leaves the incumbent
        running.
        """
        self._record(ROLLING_BACK, reason=reason)
        # 1. the engine must be stopped and verified to be stopped before
        #    the incumbent is restored: restoring the incumbent while the
        #    engine still holds the GPU is exactly the overlapping
        #    allocation this ACT forbids.
        try:
            self.adapters.engine_stop()
        except Exception as exc:  # noqa: BLE001
            self._fail("the engine could not be stopped for the rollback: %s" % exc,
                       EXIT_ROLLBACK_FAILED)
        deadline = self.monotonic() + float(self.params.get("stop_timeout_s", 120))
        while self.monotonic() < deadline:
            if not self.adapters.engine_pids():
                break
            time.sleep(1.0)
        if self.adapters.engine_pids():
            self._fail("the engine is still running; the incumbent must not be "
                       "restored while the engine holds the GPU",
                       EXIT_ROLLBACK_FAILED, pids=self.adapters.engine_pids())
        # 2. the recovery owner restores the incumbent.
        self.adapters.request_rollback(reason)
        deadline = self.monotonic() + float(self.params.get("restore_timeout_s", 1800))
        pids = []
        while self.monotonic() < deadline:
            # The rollback's own status check is **tolerant**: the very
            # failure that caused the rollback may be a broken status
            # command, and a rollback that crashes on it would leave the
            # host with neither engine.
            try:
                status = self.adapters.incumbent_status()
            except Exception:  # noqa: BLE001
                status = {"state": "indeterminate"}
            if not isinstance(status, dict):
                status = {"state": "indeterminate"}
            pids = self.adapters.incumbent_pids()
            if status.get("state") == "running" and pids:
                break
            time.sleep(2.0)
        else:
            self._fail("the incumbent was not restored within the rollback budget",
                       EXIT_ROLLBACK_FAILED)
        try:
            status = self.adapters.incumbent_status()
        except Exception:  # noqa: BLE001
            status = {"state": "indeterminate"}
        if not isinstance(status, dict):
            status = {"state": "indeterminate"}
        pids = self.adapters.incumbent_pids()
        if status.get("state") != "running" or not pids:
            self._fail("the incumbent's restoration could not be verified",
                       EXIT_ROLLBACK_FAILED, status=status, pids=pids)
        self._record(ROLLED_BACK, incumbent_pids=pids)

    # --- the driver ---------------------------------------------------------

    def run(self) -> int:
        """Execute the transaction.

        The returned value is the process exit code. A failure after the
        recovery was armed always ends in a rollback; the rollback's own
        failure is reported as ``EXIT_ROLLBACK_FAILED``, which takes
        precedence, because a host with neither engine running is a worse
        outcome than a failed activation.
        """
        armed = False
        try:
            self._record(NEW, transaction_id=self.transaction_id)
            self.validate_recovery_contract()
            self.arm_recovery()
            armed = True
            self.stop_incumbent()
            self.start_engine()
            self.verify_readiness()
            self.commit()
            return EXIT_OK
        except TransactionError as exc:
            return self._handle_failure(exc, armed)
        except Exception as exc:  # noqa: BLE001
            return self._handle_failure(exc, armed)

    def _handle_failure(self, exc, armed: bool) -> int:
        if armed:
            try:
                self.rollback(str(exc))
            except TransactionError as rollback_exc:
                self._record(FAILED, error=str(rollback_exc), cause=str(exc),
                             exit_code=rollback_exc.exit_code)
                return rollback_exc.exit_code
        code = getattr(exc, "exit_code", EXIT_FAILED)
        self._record(FAILED, error=str(exc), cause=None, exit_code=code,
                     detail=getattr(exc, "detail", None))
        return code


# --- the real adapters -----------------------------------------------------


def _run(argv: list, timeout: int = 120):
    import subprocess
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


class SystemdEngineAdapter(Adapter):
    """The engine, started by its own systemd unit.

    The unit is the engine's *one* supervisor. The transaction never starts
    the engine outside it, so the engine's lifetime is systemd's lifetime
    and a restart cannot race the incumbent's restoration.
    """

    name = "systemd-engine"

    def __init__(self, unit: str, release_dir: str, base_url: str, key_file: str,
                 model: str, expected_context: int | None = None):
        self.unit = unit
        self.release_dir = release_dir
        self.base_url = base_url.rstrip("/")
        self.key_file = key_file
        self.model = model
        self.expected_context = expected_context

    def _systemctl(self, *args: str):
        return _run(["systemctl", *args])

    def engine_start(self) -> None:
        proc = self._systemctl("start", self.unit)
        if proc.returncode != 0:
            raise TransactionError("the engine's unit %s did not start: %s"
                                   % (self.unit, (proc.stderr or "").strip()),
                                   EXIT_READINESS_FAILED)

    def engine_stop(self) -> None:
        proc = self._systemctl("stop", self.unit)
        if proc.returncode != 0:
            raise TransactionError("the engine's unit %s did not stop: %s"
                                   % (self.unit, (proc.stderr or "").strip()),
                                   EXIT_ROLLBACK_FAILED)

    def engine_pids(self) -> list:
        """The engine processes of **this** unit.

        The count is taken from the unit's own control group, not from a
        global process count: a global count cannot tell whose engine it is.
        """
        cg = self._systemctl("show", self.unit, "-p", "ControlGroup", "--value")
        path = (cg.stdout or "").strip()
        if path:
            procs = os.path.join("/sys/fs/cgroup", path.lstrip("/"), "cgroup.procs")
            if os.path.exists(procs):
                with open(procs, "r", encoding="utf-8") as handle:
                    pids = sorted({int(line) for line in handle
                                   if line.strip().isdigit()})
                if pids:
                    return pids
        main = self._systemctl("show", self.unit, "-p", "MainPID", "--value")
        value = (main.stdout or "").strip()
        if value and value != "0":
            return [int(value)]
        return []

    # -- the HTTP surface ----------------------------------------------------

    def _key(self) -> str:
        with open(self.key_file, "r", encoding="utf-8") as handle:
            return handle.read().strip()

    def _http(self, path: str, timeout: int = 20) -> dict:
        import urllib.error
        import urllib.request

        request = urllib.request.Request(self.base_url + path,
                                         headers={"Authorization": "Bearer " + self._key()})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read().decode("utf-8", "replace")
                return {"status": response.status, "body": body}
        except urllib.error.HTTPError as exc:
            return {"status": exc.code, "body": exc.read().decode("utf-8", "replace")}
        except Exception as exc:  # noqa: BLE001
            return {"status": None, "error": str(exc)}

    def engine_identity(self) -> dict:
        """The engine's own identity.

        The engine's status surface carries the model, whether it is
        **loaded**, and the context it serves. ``/v1/models`` answers 200
        with the *configured* models, loaded or not, so a successful
        ``/v1/models`` alone does not establish readiness — and neither
        does a status that answers before the model is loaded. The
        identity is therefore read from the status surface, and the
        ``loaded`` flag is part of it.
        """
        identity: dict = {"model": None, "max_context": None, "resident": False,
                          "loaded": False}
        status = self._http("/v1/status")
        identity["status_code"] = status.get("status")
        if status.get("status") == 200:
            try:
                payload = json.loads(status.get("body") or "{}")
            except json.JSONDecodeError:
                payload = {}
            identity["status"] = payload
            identity["model"] = payload.get("model") or payload.get("alias")
            context = payload.get("context") or {}
            if isinstance(context, dict):
                identity["max_context"] = (context.get("max_positions")
                                           or context.get("native"))
            else:
                identity["max_context"] = context
            identity["loaded"] = bool(payload.get("loaded"))
            # The engine's own report of its memory use. It is a *report*,
            # not a residency proof: the residency is established from
            # the host, by the process's own locked memory.
            machine = payload.get("machine") or {}
            ram = machine.get("ram") or {}
            identity["ram"] = ram
            identity["vram"] = payload.get("vram")
        models = self._http("/v1/models")
        identity["models_status_code"] = models.get("status")
        if models.get("status") == 200:
            try:
                models_payload = json.loads(models.get("body") or "{}")
            except json.JSONDecodeError:
                models_payload = {}
            data = models_payload.get("data") or []
            if data and identity["model"] is None:
                identity["model"] = data[0].get("id")
        return identity

    def engine_residency(self) -> dict:
        """The engine's residency, established from the **host**.

        The engine's HTTP surface does not report whether its expert
        pages are resident. The host does, in two independent ways:

        * the **resident set** of the unit's whole process tree — the
          model is 38.0 GiB and the table 26.8 GiB, and the RAM-resident
          mode places them in the process's address space;
        * the **locked** memory, when the engine locks its mappings —
          the n-gram table's own row in the engine's log says it is
          "locked into RAM".

        The resident set is the primary signal, because the engine's
        ``ple-io: ram`` mode places the model in the process's memory
        and does not necessarily lock it; the locked memory is the
        corroborating signal where the host reports it.

        The measurement covers **the whole unit's process tree**, and
        not only the unit's main process: the engine's ``serve`` child
        holds the model and the table, while the server process is the
        unit's main process.
        """
        pids = self.engine_tree_pids()
        report = {"locked_bytes": 0, "rss_bytes": 0, "pids": pids,
                  "resident": False,
                  "rss_threshold_bytes": RESIDENCY_RSS_THRESHOLD_BYTES,
                  "locked_threshold_bytes": RESIDENCY_LOCKED_THRESHOLD_BYTES}
        for pid in pids:
            try:
                with open("/proc/%d/status" % pid, "r", encoding="utf-8") as handle:
                    for line in handle:
                        if line.startswith("VmLck:"):
                            report["locked_bytes"] += int(line.split()[1]) * 1024
                        elif line.startswith("VmRSS:"):
                            report["rss_bytes"] += int(line.split()[1]) * 1024
            except OSError:
                continue
        report["resident"] = (
            report["rss_bytes"] >= RESIDENCY_RSS_THRESHOLD_BYTES
            or report["locked_bytes"] >= RESIDENCY_LOCKED_THRESHOLD_BYTES)
        return report

    def engine_tree_pids(self) -> list:
        """The unit's main process **and** its descendants.

        The unit's main process is the server; the engine's ``serve``
        child is its descendant, and the child is the process that holds
        the model and the table. Measuring only the main process would
        report the server's own mappings and would find no residency.
        """
        pids = list(self.engine_pids())
        frontier = list(pids)
        while frontier:
            current = frontier.pop()
            try:
                out = subprocess.run(["pgrep", "-P", str(current)],
                                     capture_output=True, text=True, timeout=30)
            except Exception:  # noqa: BLE001
                continue
            for line in (out.stdout or "").split():
                try:
                    child = int(line)
                except ValueError:
                    continue
                if child not in pids:
                    pids.append(child)
                    frontier.append(child)
        return sorted(pids)


    def authenticated_inference(self) -> dict:
        """One authenticated inference.

        The request is authenticated: an unauthenticated 401 proves that the
        port answers, not that the engine serves the model.
        """
        import urllib.error
        import urllib.request

        body = json.dumps({
            "model": self.model,
            "messages": [{"role": "user", "content": "Reply with the single word: ready"}],
            "max_tokens": 8,
            "temperature": 0,
            "stream": False,
        }).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + "/v1/chat/completions", data=body,
            headers={"Authorization": "Bearer " + self._key(),
                     "Content-Type": "application/json"},
            method="POST")
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                payload = json.loads(response.read().decode("utf-8", "replace"))
                status = response.status
            return {"ok": True, "status": status,
                    "choices": len(payload.get("choices") or [])}
        except urllib.error.HTTPError as exc:
            return {"ok": False, "status": exc.code, "error": "http %d" % exc.code}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "status": None, "error": str(exc)}


class StrataIncumbentAdapter(Adapter):
    """The incumbent, driven through its own control program.

    The incumbent's *status* command is the only evidence of its state, and
    a status command that fails or answers nothing is **indeterminate**.
    """

    name = "strata-incumbent"

    def __init__(self, python: str, control: str, profile: str,
                 gpu_match: str | None = None):
        self.python = python
        self.control = control
        self.profile = profile
        self.gpu_match = gpu_match

    def incumbent_status(self) -> dict:
        """The incumbent's state, fail-closed.

        The control program's own vocabulary is ``ready``, ``starting``,
        ``stopped``, ``failed`` and ``stale``. Only ``ready`` means the
        incumbent is running, and only ``stopped`` means it is not. Every
        other answer — including ``starting``, ``failed`` and a command
        that failed outright — is **indeterminate**, and an indeterminate
        status never authorises the incumbent's shutdown.
        """
        proc = _run([self.python, self.control, "runtime", "status",
                     "--profile", self.profile], timeout=120)
        if proc.returncode != 0:
            return {"state": "indeterminate",
                    "error": (proc.stderr or proc.stdout or "").strip()[:500],
                    "rc": proc.returncode}
        text = (proc.stdout or "") + (proc.stderr or "")
        raw = text.strip()[:500]
        lowered = text.lower()
        if "ready" in lowered:
            return {"state": "running", "raw": raw}
        if "stopped" in lowered or "not running" in lowered:
            return {"state": "stopped", "raw": raw}
        return {"state": "indeterminate", "raw": raw}

    def incumbent_stop(self) -> None:
        proc = _run([self.python, self.control, "runtime", "stop",
                     "--profile", self.profile], timeout=600)
        if proc.returncode != 0:
            raise TransactionError(
                "the incumbent did not stop: %s"
                % (proc.stderr or proc.stdout or "").strip()[:500],
                EXIT_INCUMBENT_UNKNOWN)

    def incumbent_start(self) -> None:
        proc = _run([self.python, self.control, "runtime", "start",
                     "--profile", self.profile, "--wait", "1200"], timeout=1800)
        if proc.returncode != 0:
            raise TransactionError(
                "the incumbent did not start: %s"
                % (proc.stderr or proc.stdout or "").strip()[:500],
                EXIT_ROLLBACK_FAILED)

    def incumbent_pids(self) -> list:
        proc = _run(["pgrep", "-f", self.gpu_match or "strata --serve"])
        return [int(line) for line in (proc.stdout or "").split() if line.strip()]

    def gpu_allocations(self) -> list:
        proc = _run(["nvidia-smi", "--query-compute-apps=pid,used_memory",
                     "--format=csv,noheader,nounits"], timeout=60)
        out = []
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            parts = [p.strip() for p in line.split(",")]
            try:
                pid = int(parts[0])
            except (ValueError, IndexError):
                continue
            try:
                used = int(parts[1])
            except (ValueError, IndexError):
                used = None
            out.append({"pid": pid, "used_memory_mib": used})
        return out


class SupervisorRecoveryAdapter(Adapter):
    """The recovery supervisor: a host-local systemd unit.

    The supervisor is armed through its own control interface, and it
    acknowledges the arming by writing its own record. The transaction
    reads that record back: a PID file, or the mere survival of the unit,
    is not an acknowledgement.

    The supervisor is the **only** rollback owner: the controller asks it to
    restore the incumbent and does not restore it itself.
    """

    name = "supervisor-recovery"

    def __init__(self, unit: str, state_dir: str):
        self.unit = unit
        self.state_dir = state_dir
        os.makedirs(state_dir, exist_ok=True)
        self.contract: dict = {}

    @property
    def armed_path(self) -> str:
        return os.path.join(self.state_dir, "recovery-armed.json")

    @property
    def request_path(self) -> str:
        return os.path.join(self.state_dir, "recovery-request.json")

    def arm_recovery(self, contract: dict) -> dict:
        self.contract = contract or {}
        payload = {"contract": contract, "armed_at": time.time()}
        with open(self.request_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True)
        proc = _run(["systemctl", "start", self.unit], timeout=120)
        if proc.returncode != 0:
            return {"armed": False,
                    "error": (proc.stderr or proc.stdout or "").strip()[:500]}
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if os.path.exists(self.armed_path):
                try:
                    with open(self.armed_path, "r", encoding="utf-8") as handle:
                        ack = json.load(handle)
                except (OSError, json.JSONDecodeError):
                    ack = None
                if isinstance(ack, dict) and ack.get("armed") is True:
                    return ack
            time.sleep(0.5)
        return {"armed": False, "error": "the supervisor did not acknowledge the arming"}

    def disarm_recovery(self) -> None:
        if os.path.exists(self.armed_path):
            os.unlink(self.armed_path)
        _run(["systemctl", "stop", self.unit], timeout=120)

    def request_rollback(self, reason: str) -> None:
        """Ask the supervisor to restore the incumbent.

        The request carries the **contract** as well as the reason. A
        request that replaced the contract would leave the supervisor with
        a reason and no way to restore the incumbent, which is the failure
        the live host showed.
        """
        payload = {"reason": reason, "requested_at": time.time()}
        if self.contract.get("start"):
            payload["contract"] = self.contract
        with open(self.request_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, sort_keys=True)
        _run(["systemctl", "start", self.unit], timeout=120)


class CombinedAdapter(Adapter):
    """The real environment, assembled from the three real adapters."""

    name = "combined"

    def __init__(self, engine: Adapter, incumbent: Adapter, recovery: Adapter):
        self.engine = engine
        self.incumbent = incumbent
        self.recovery = recovery

    # The names of the methods that the three sources between them
    # implement. The base class's stubs are **shadowed** here: the base
    # class defines every method of the interface, and an inherited stub
    # would be found on the class itself, so a plain attribute lookup
    # would never reach the real implementation.
    _SOURCES = ("engine", "incumbent", "recovery")

    def _resolve(self, item):
        stub = getattr(Adapter, item, None)
        for name in self._SOURCES:
            source = getattr(self, name)
            implementation = getattr(type(source), item, None)
            if implementation is None or implementation is stub:
                continue
            return getattr(source, item)
        raise AttributeError(item)

    def incumbent_status(self):
        return self._resolve("incumbent_status")()

    def incumbent_stop(self):
        return self._resolve("incumbent_stop")()

    def incumbent_start(self):
        return self._resolve("incumbent_start")()

    def incumbent_pids(self):
        return self._resolve("incumbent_pids")()

    def gpu_allocations(self):
        return self._resolve("gpu_allocations")()

    def arm_recovery(self, contract):
        return self._resolve("arm_recovery")(contract)

    def disarm_recovery(self):
        return self._resolve("disarm_recovery")()

    def request_rollback(self, reason):
        return self._resolve("request_rollback")(reason)

    def engine_start(self):
        return self._resolve("engine_start")()

    def engine_stop(self):
        return self._resolve("engine_stop")()

    def engine_pids(self):
        return self._resolve("engine_pids")()

    def engine_identity(self):
        return self._resolve("engine_identity")()

    def authenticated_inference(self):
        return self._resolve("authenticated_inference")()

    def engine_residency(self):
        return self._resolve("engine_residency")()


# --- the CLI ---------------------------------------------------------------


def main(argv: list | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--control", required=True)
    parser.add_argument("--python", required=True)
    parser.add_argument("--unit", required=True)
    parser.add_argument("--recovery-unit", required=True)
    parser.add_argument("--release-dir", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--key-file", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--expected-context", type=int, default=None)
    parser.add_argument("--stop-timeout", type=int, default=120)
    parser.add_argument("--restore-timeout", type=int, default=1800)
    parser.add_argument("--status", action="store_true",
                        help="print the state of the last transaction and exit")
    args = parser.parse_args(argv)

    journal = Journal(os.path.join(args.state_dir, "transaction.jsonl"))
    if args.status:
        print(json.dumps({"state": journal.state(), "events": journal.read()},
                         indent=1, sort_keys=True))
        return 0

    lock = Lock(os.path.join(args.state_dir, "activation.lock"))
    try:
        lock.acquire()
    except TransactionError as exc:
        print(str(exc), file=os.sys.stderr)
        return exc.exit_code

    engine = SystemdEngineAdapter(args.unit, args.release_dir, args.base_url,
                                  args.key_file, args.model,
                                  expected_context=args.expected_context)
    incumbent = StrataIncumbentAdapter(args.python, args.control, args.profile)
    recovery = SupervisorRecoveryAdapter(args.recovery_unit, args.state_dir)

    # The control program caps its own wait at 1800 s, and the
    # incumbent's real restoration on this host takes about 25 minutes,
    # so the cap is used. The supervisor waits for the incumbent's status
    # to become ``running`` afterwards, so the cap bounds the control
    # program's wait and not the restoration.
    contract = {
        "profile": args.profile,
        "stop": [args.python, args.control, "runtime", "stop", "--profile", args.profile],
        "start": [args.python, args.control, "runtime", "start", "--profile", args.profile,
                  "--wait", "1800"],
        "status": [args.python, args.control, "runtime", "status", "--profile", args.profile],
    }
    transaction = Transaction(CombinedAdapter(engine, incumbent, recovery), journal, lock, {
        "recovery_contract": contract,
        "expected_model": args.model,
        "expected_context": args.expected_context,
        "stop_timeout_s": args.stop_timeout,
        "restore_timeout_s": args.restore_timeout,
    })
    try:
        code = transaction.run()
    finally:
        lock.release()
    print(json.dumps({"transaction_id": transaction.transaction_id,
                      "state": transaction.state,
                      "events": transaction.events}, indent=1, sort_keys=True))
    return code


if __name__ == "__main__":
    import sys
    sys.exit(main())
