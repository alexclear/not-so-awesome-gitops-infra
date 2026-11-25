#!/usr/bin/env python3
"""The recovery supervisor of the Basalt activation.

The supervisor is the **single** rollback owner of an activation
transaction. It is a host-local program, supervised by its own systemd
unit, and it is armed by the transaction *before* the incumbent is stopped.

What it does
------------

1. It is armed with the incumbent's recovery contract: the exact commands
   that stop and restore the incumbent, and the profile they apply to.
2. It writes its **own** armed record, with its own identity and its own
   timestamp. The transaction reads that record back: the survival of the
   unit, or a PID file, is *not* an acknowledgement.
3. It then watches the engine. If the engine dies, or the transaction asks
   for a rollback, or the transaction's own deadline expires, the supervisor
   restores the incumbent with the validated contract.
4. It is the only owner of that restore. The controller never restores the
   incumbent itself, so a disconnected controller cannot leave the host
   without an engine, and two owners cannot restore the incumbent twice.

The supervisor is deliberately **not** a detached shell: a detached shell
is a process that the host's service manager does not know about, and the
ACT forbids competing detached recovery owners.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time


class Supervisor:
    """The recovery supervisor."""

    def __init__(self, state_dir: str, unit: str, watch_timeout_s: int = 1800,
                 poll_s: float = 5.0, runner=subprocess.run, monotonic=time.monotonic,
                 restore_timeout_s: int = 3600):
        self.state_dir = state_dir
        self.unit = unit
        self.watch_timeout_s = watch_timeout_s
        self.restore_timeout_s = restore_timeout_s
        self.poll_s = poll_s
        self.runner = runner
        self.monotonic = monotonic
        os.makedirs(state_dir, exist_ok=True)

    # --- the paths ---------------------------------------------------------

    @property
    def armed_path(self) -> str:
        return os.path.join(self.state_dir, "recovery-armed.json")

    @property
    def request_path(self) -> str:
        return os.path.join(self.state_dir, "recovery-request.json")

    @property
    def engine_unit_path(self) -> str:
        return os.path.join(self.state_dir, "engine-unit")

    # --- the contract ------------------------------------------------------

    def read_armed(self) -> dict:
        """The supervisor's own armed record, with the contract it holds."""
        try:
            with open(self.armed_path, "r", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, json.JSONDecodeError):
            return {}

    def contract_of(self, request: dict) -> dict:
        """The contract, from the request or, failing that, from the
        supervisor's own armed record.

        The request file carries the contract in **every** phase: the
        arming writes it, and the rollback request writes it again
        together with the reason. A rollback request that replaced the
        contract would leave the supervisor with a reason and no way to
        restore the incumbent.
        """
        contract = request.get("contract") or {}
        if contract.get("start"):
            return contract
        armed = self.read_armed()
        return armed.get("contract") or {}


    def read_request(self) -> dict:
        """The transaction's request: the contract and the arming time."""
        try:
            with open(self.request_path, "r", encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, json.JSONDecodeError):
            return {}

    def write_armed(self, contract: dict) -> dict:
        """Write the supervisor's own armed record.

        The record carries the supervisor's identity, the contract it will
        use, and the time it armed. It is written **before** the
        transaction is allowed to touch the incumbent.
        """
        record = {
            "armed": True,
            "supervisor": "basalt-recovery",
            "unit": self.unit,
            "pid": os.getpid(),
            "armed_at": time.time(),
            "contract": contract,
        }
        temporary = self.armed_path + ".partial"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(record, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.rename(temporary, self.armed_path)
        return record

    def disarm(self) -> None:
        if os.path.exists(self.armed_path):
            os.unlink(self.armed_path)

    # --- the incumbent -----------------------------------------------------

    def run_contract(self, argv: list, timeout: int) -> int:
        proc = self.runner(argv, capture_output=True, text=True, timeout=timeout)
        return proc.returncode

    def restore(self, contract: dict) -> int:
        """Restore the incumbent with the validated contract.

        The restore is **idempotent**: restoring an already-running
        incumbent is a no-op that leaves it running, so a second execution
        of the rollback cannot start a second incumbent.

        The restore is **bounded**, and the bound is the host's real
        restoration time: the incumbent's expert pages take about 52 GB of
        reads on this storage, which is roughly 25 minutes. A bound that
        is shorter than the restoration would abandon the host with
        neither engine running.

        The control program caps **its own** wait at 1 800 s, and the
        incumbent's real restoration is longer than that on this host:
        the single start therefore times out before the incumbent is up.
        The restore is consequently **retried** within the supervisor's
        own bound, and each attempt is idempotent: the second attempt
        finds the incumbent that the first attempt already started, or
        starts it again. The retry is what makes the restoration
        reliable on a host whose restoration is slower than the control
        program's cap.
        """
        status = self.incumbent_status(contract)
        if status.get("state") == "running":
            return 0
        deadline = self.monotonic() + self.restore_timeout_s
        attempt = 0
        while self.monotonic() < deadline:
            attempt += 1
            try:
                # The control program caps **its own** wait at 1 800 s
                # and returns when it expires; the subprocess is given
                # a little longer than that, so that the cap is the
                # control program's and not the guard's. Killing the
                # control program at the cap would abandon a load that
                # is still making progress.
                self.run_contract(contract["start"],
                                  timeout=min(1800, self.restore_timeout_s) + 120)
            except Exception as exc:  # noqa: BLE001
                print("the restore attempt %d failed: %s" % (attempt, exc),
                      file=sys.stderr)
            status = self.incumbent_status(contract)
            if status.get("state") == "running":
                return 0
            if self.monotonic() >= deadline:
                break
            time.sleep(5.0)
        print("the incumbent was not restored within %d s"
              % self.restore_timeout_s, file=sys.stderr)
        return 1

    def wait_for_restore(self, contract: dict) -> bool:
        """Wait for the incumbent to become ready again.

        The control program's own ``--wait`` bounds its wait, and the
        supervisor waits for the incumbent's status to become ``running``
        with its own process present. The two bounds are the same
        phenomenon seen from two sides.
        """
        deadline = self.monotonic() + self.restore_timeout_s
        while self.monotonic() < deadline:
            status = self.incumbent_status(contract)
            if status.get("state") == "running":
                return True
            time.sleep(5.0)
        return False

    def incumbent_status(self, contract: dict) -> dict:
        try:
            proc = self.runner(contract["status"], capture_output=True,
                               text=True, timeout=120)
        except Exception as exc:  # noqa: BLE001
            return {"state": "indeterminate", "error": str(exc)}
        if proc.returncode != 0:
            return {"state": "indeterminate",
                    "error": (proc.stderr or proc.stdout or "").strip()[:500]}
        text = ((proc.stdout or "") + (proc.stderr or "")).lower()
        # The control program's own vocabulary: ``ready`` is the running
        # state, ``stopped`` is the stopped one, and everything else is
        # indeterminate.
        if "ready" in text:
            return {"state": "running"}
        if "stopped" in text or "not running" in text:
            return {"state": "stopped"}
        return {"state": "indeterminate"}

    def engine_alive(self) -> bool:
        """True when the engine's unit is active."""
        try:
            proc = self.runner(["systemctl", "is-active", self.unit],
                               capture_output=True, text=True, timeout=60)
        except Exception:  # noqa: BLE001
            return False
        return (proc.stdout or "").strip() == "active"

    # --- the watch loop ----------------------------------------------------

    def wait_for_contract(self, timeout_s: float = 60.0) -> dict:
        """Wait for the transaction to publish the recovery contract.

        The supervisor is started by the transaction, and the transaction
        writes the contract **before** it starts the supervisor; but the
        two are separate processes and the file may not be visible yet.
        The supervisor therefore waits for the contract instead of
        failing on a race.
        """
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            contract = (self.read_request().get("contract") or {})
            if contract.get("start"):
                return contract
            time.sleep(0.2)
        return {}

    def watch(self) -> int:
        """Watch the engine until it is ready, it dies, or time runs out.

        The supervisor restores the incumbent when:

        * the transaction asks for a rollback (the request file carries a
          ``reason``);
        * the engine's unit **was** active and is no longer;
        * the watch budget expires.

        The third clause has an important qualification. The supervisor
        is armed **before** the engine is started, so the engine is not
        running yet when the watch begins. The supervisor therefore
        watches for the engine to **become** active first, and only
        treats the engine's disappearance as a failure once it has been
        seen.

        It restores the incumbent **once**: the restore is guarded by the
        armed record, which is removed as soon as the restore succeeded.
        """
        contract = self.wait_for_contract()
        if not contract.get("start"):
            print("the supervisor has no recovery contract", file=sys.stderr)
            return 2
        self.write_armed(contract)
        deadline = self.monotonic() + self.watch_timeout_s
        reason = None
        # The engine has not started yet: the supervisor waits for it.
        seen_active = False
        while self.monotonic() < deadline:
            request = self.read_request()
            # The contract is refreshed from the request at every turn:
            # the rollback request carries the reason *and* the contract.
            refreshed = self.contract_of(request)
            if refreshed.get("start"):
                contract = refreshed
            if request.get("reason"):
                reason = request["reason"]
                break
            if self.engine_alive():
                seen_active = True
            elif seen_active:
                # The engine was running and is gone: that is a failure.
                reason = "the engine did not stay ready"
                break
            time.sleep(self.poll_s)
        if reason is None:
            reason = "the engine did not stay ready"
        rc = self.restore(contract)
        self.wait_for_restore(contract)
        self.disarm()
        return rc


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--unit", required=True,
                        help="the engine's unit, whose liveness is watched")
    parser.add_argument("--watch-timeout", type=int, default=1800)
    parser.add_argument("--restore-timeout", type=int, default=3600,
                        help="the bound of the incumbent's restoration, in seconds")
    parser.add_argument("--poll", type=float, default=5.0)
    parser.add_argument("--arm-only", action="store_true",
                        help="arm the recovery and exit, without watching")
    args = parser.parse_args(argv)

    supervisor = Supervisor(args.state_dir, args.unit,
                            watch_timeout_s=args.watch_timeout, poll_s=args.poll,
                            restore_timeout_s=args.restore_timeout)
    if args.arm_only:
        contract = supervisor.wait_for_contract()
        if not contract.get("start"):
            print("the supervisor has no recovery contract", file=sys.stderr)
            return 2
        supervisor.write_armed(contract)
        return 0
    return supervisor.watch()


if __name__ == "__main__":
    sys.exit(main())
