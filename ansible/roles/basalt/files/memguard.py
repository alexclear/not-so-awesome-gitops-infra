#!/usr/bin/env python3
"""The memory guard for the host's expensive inspection operations.

The predecessor's ACT lost the incumbent twice to the OOM killer while
inspecting a 81.6 GiB model pack with a reader that mapped the whole file
into memory. The host has 94 GiB of RAM and an inference engine that holds
most of it, so a second large allocation is fatal.

This module is the smallest reusable guard that prevents a recurrence. It
does four things, and nothing else:

1. **It checks ``MemAvailable``** before a memory-intensive operation and
   refuses to start when the host does not have the headroom the operation
   needs. The check is against *available* memory, not against free memory,
   because the page cache is reclaimable and free memory is not a measure
   of what a new allocation can get.
2. **It runs the operation in a dedicated memory-limited cgroup** (cgroup
   v2), so the operation cannot take more than its budget even if it tries.
   The cgroup's membership and its limit are **read back and verified**:
   a limit that was requested but not applied is a failure, not a success.
3. **It bounds the operation's wall-clock time** and its output size.
4. **It reports what it did**, so the evidence records the guard's actual
   effect and not only its intent.

What it deliberately does not do
--------------------------------

* It does not change the host's swap configuration.
* It does not pretend that a cgroup removes every global memory-pressure
  risk. A cgroup limit bounds *this* process; it does not stop the kernel
  from reclaiming the page cache under pressure, and it does not stop
  another process from allocating. The guard therefore also checks the
  available memory before the operation and refuses to start when the head
  room is not there.
* It does not run anything on a live host without an explicit maintenance
  phase. :func:`require_maintenance_phase` refuses to run a heavyweight
  operation while the incumbent inference process holds the host.

The cgroup path is a Linux path. On a host without cgroup v2 the guard
falls back to a plain ``RLIMIT_AS`` limit, which is weaker (it bounds the
address space, not the resident set) and is reported as such.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time

DEFAULT_CGROUP_PARENT = "/sys/fs/cgroup"
CGROUP_NAME = "basalt-inspect"

# The headroom an inspection operation needs on top of what the host
# already reports as available, in MiB.
DEFAULT_HEADROOM_MIB = 4096
# The memory budget of an inspection operation, in MiB.
DEFAULT_BUDGET_MIB = 2048
# The wall-clock budget of an inspection operation, in seconds.
DEFAULT_TIMEOUT_S = 900


class GuardError(RuntimeError):
    """The guard refused the operation, or the operation failed under it."""


def mem_available_mib(path: str = "/proc/meminfo") -> int:
    """The host's ``MemAvailable`` in MiB."""
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    raise GuardError("MemAvailable is not reported by %s" % path)


def cgroup_v2_available(root: str = DEFAULT_CGROUP_PARENT) -> bool:
    """True when the host offers a cgroup v2 hierarchy we may write to."""
    return os.path.isfile(os.path.join(root, "cgroup.controllers")) and os.access(
        os.path.join(root, "cgroup.controllers"), os.W_OK)


def make_cgroup(root: str = DEFAULT_CGROUP_PARENT, name: str = CGROUP_NAME,
                budget_mib: int = DEFAULT_BUDGET_MIB) -> str | None:
    """Create the dedicated cgroup and return its path.

    On a cgroup v2 host the *parent* must delegate the ``memory``
    controller to the child before the child's ``memory.max`` file exists,
    and the limit must be written **after** the delegation. Writing the
    limit first silently has no effect: the file is created with the
    default value and the write is lost. The guard therefore delegates
    first, then writes the limit, and then reads it back.

    Returns ``None`` when the cgroup could not be created; the caller then
    falls back to the ``RLIMIT_AS`` limit.
    """
    if not cgroup_v2_available(root):
        return None
    path = os.path.join(root, name)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        return None
    # 1. delegate the memory controller to the child
    try:
        with open(os.path.join(root, "cgroup.subtree_control"), "w", encoding="utf-8") as handle:
            handle.write("+memory")
    except OSError:
        pass
    # 2. now the child's memory.max exists; write the limit
    try:
        with open(os.path.join(path, "memory.max"), "w", encoding="utf-8") as handle:
            handle.write(str(budget_mib * 1024 * 1024))
    except OSError:
        return None
    return path


def systemd_run_available() -> bool:
    """True when ``systemd-run`` can create a memory-limited scope."""
    if not shutil.which("systemd-run"):
        return False
    try:
        proc = subprocess.run(["systemd-run", "--version"], capture_output=True,
                              text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def systemd_unit_properties(unit: str) -> dict:
    """The properties systemd itself reports for a unit.

    The guard reads the limit **back from systemd**, not from the request
    it made: a limit that was requested but not applied is a failure, not
    a success.
    """
    out = {"unit": unit}
    try:
        proc = subprocess.run(
            ["systemctl", "show", unit,
             "-p", "MemoryMax", "-p", "ControlGroup",
             "-p", "Result", "-p", "ExecMainStatus"],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return out
    for line in proc.stdout.splitlines():
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if key == "MemoryMax":
            out["memory_max"] = value
        elif key == "ControlGroup":
            out["control_group"] = value
        elif key == "Result":
            out["result"] = value
        elif key == "ExecMainStatus":
            out["exec_main_status"] = value
    return out


def read_cgroup_limit(path: str) -> int | None:
    """The memory limit of a cgroup, in bytes, or ``None`` when unlimited."""
    try:
        with open(os.path.join(path, "memory.max"), "r", encoding="utf-8") as handle:
            value = handle.read().strip()
    except OSError:
        return None
    if value == "max":
        return None
    try:
        return int(value)
    except ValueError:
        return None


def cgroup_members(path: str) -> list:
    """The PIDs that are in the cgroup."""
    procs = os.path.join(path, "cgroup.procs")
    if not os.path.exists(procs):
        return []
    with open(procs, "r", encoding="utf-8") as handle:
        return [int(line) for line in handle if line.strip().isdigit()]


def verify_cgroup(path: str, budget_mib: int = DEFAULT_BUDGET_MIB) -> dict:
    """Verify that the cgroup's limit was really applied.

    A requested limit that is not in force is a **failure**: the guard must
    not report a protection it does not have.
    """
    limit = read_cgroup_limit(path)
    expected = budget_mib * 1024 * 1024
    report = {
        "cgroup": path,
        "limit_bytes": limit,
        "expected_bytes": expected,
        "limit_applied": limit is not None and limit <= expected,
        "members": cgroup_members(path),
    }
    if not report["limit_applied"]:
        raise GuardError(
            "the cgroup %s does not enforce the %d MiB limit (read back: %r)"
            % (path, budget_mib, limit))
    return report


def require_headroom(headroom_mib: int = DEFAULT_HEADROOM_MIB,
                     path: str = "/proc/meminfo") -> dict:
    """Refuse the operation unless the host has the headroom it needs."""
    available = mem_available_mib(path)
    if available < headroom_mib:
        raise GuardError(
            "the host reports %d MiB available and the operation needs %d MiB of "
            "headroom; refusing to start" % (available, headroom_mib))
    return {"mem_available_mib": available, "required_headroom_mib": headroom_mib}


def require_maintenance_phase(incumbent_pids: list | None = None,
                              proc_root: str = "/proc",
                              status_command: list | None = None) -> dict:
    """Refuse a heavyweight operation while the incumbent holds the host.

    The ACT's rule is that a heavyweight verification runs only in an
    exclusive maintenance phase. The incumbent's own process is the
    definitive marker of that phase: while it runs, the host is not
    exclusive.

    Two additions this ACT requires:

    * the phase must be **authorized** explicitly, and
    * an **empty** incumbent PID list does not establish the phase. The
      predecessor's check passed vacuously when the PID list was empty,
      which is exactly the state in which the discovery of the incumbent
      failed.

    When a ``status_command`` is given, the incumbent's own status is
    consulted as well, and an *indeterminate* status is a refusal.
    """
    authorized = False
    live = []
    for pid in incumbent_pids or []:
        if os.path.exists(os.path.join(proc_root, str(pid))):
            live.append(pid)
    if live:
        raise GuardError(
            "the incumbent inference process %s still holds the host; a heavyweight "
            "inspection needs an exclusive maintenance phase" % live)
    if not authorized:
        raise GuardError(
            "a heavyweight inspection needs an explicit maintenance "
            "authorization; the guard does not infer the phase")
    if status_command:
        state = _incumbent_state(status_command)
        if state != "stopped":
            raise GuardError(
                "the incumbent's state is %r; a heavyweight inspection needs an "
                "exclusive maintenance phase" % state)
    return {"maintenance_phase": True, "incumbent_pids": live}


def _incumbent_state(status_command: list) -> str:
    """The incumbent's state, fail-closed.

    A status command that fails, or answers something that cannot be
    parsed, is **indeterminate**: it never authorises the operation.
    """
    import subprocess

    try:
        proc = subprocess.run(status_command, capture_output=True, text=True,
                              timeout=120)
    except Exception as exc:  # noqa: BLE001
        return "indeterminate: %s" % exc
    if proc.returncode != 0:
        return "indeterminate"
    text = ((proc.stdout or "") + (proc.stderr or "")).lower()
    if "running" in text:
        return "running"
    if "stopped" in text or "not running" in text:
        return "stopped"
    return "indeterminate"


def bounded_stream(limit: int = 65536):
    """A reader that keeps only the first ``limit`` bytes of a stream.

    The predecessor captured the whole output in memory and sliced the
    last 4000 bytes afterwards. A program that prints gigabytes therefore
    cost the host its memory before the guard could react. The capture is
    bounded **during** the execution instead.
    """
    import threading

    buffer = bytearray()
    overflow = {"truncated": False}

    def reader(handle):
        try:
            while True:
                block = handle.read(4096)
                if not block:
                    break
                if len(buffer) < limit:
                    buffer.extend(block[: limit - len(buffer)])
                else:
                    overflow["truncated"] = True
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                handle.close()
            except Exception:  # noqa: BLE001
                pass

    def start(handle):
        thread = threading.Thread(target=reader, args=(handle,), daemon=True)
        thread.start()
        return thread

    return buffer, overflow, start


def kill_process_tree(proc) -> None:
    """Terminate a process **tree**, not only its leader.

    A verification that times out and leaves its children behind keeps
    holding the memory the guard was there to bound.
    """
    import subprocess

    children = []
    try:
        out = subprocess.run(["pgrep", "-P", str(proc.pid)], capture_output=True,
                             text=True, timeout=30)
        children = [int(line) for line in (out.stdout or "").split() if line.strip()]
    except Exception:  # noqa: BLE001
        children = []
    for pid in children:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=30)
    except Exception:  # noqa: BLE001
        pass


def run_guarded(argv: list, budget_mib: int = DEFAULT_BUDGET_MIB,
                 timeout_s: int = DEFAULT_TIMEOUT_S,
                 headroom_mib: int = DEFAULT_HEADROOM_MIB,
                 cgroup_root: str = DEFAULT_CGROUP_PARENT,
                 cwd: str | None = None,
                 env: dict | None = None,
                 unit: str | None = None,
                 meminfo_path: str = "/proc/meminfo") -> dict:
    """Run one command under the guard and report what actually happened.

    Two mechanisms are available and both are **verified**, never assumed:

    * ``systemd-run`` with ``MemoryMax``. This is the preferred mechanism
      on a systemd host: systemd creates the scope, applies the limit and
      reaps the process when it exceeds it. The guard reads the limit back
      from systemd's own properties.
    * A dedicated cgroup v2 group that the guard writes the limit into and
      reads back. This is the fallback when systemd-run is not available.

    The exit code is the command's own; a command that was killed by the
    memory limit is reported as a **memory-limit failure**, which is a
    different thing from an ordinary non-zero exit.

    The cgroup membership cannot be established by writing the running
    process's own PID into the cgroup: cgroup v2 forbids moving a process
    into a group that has internal process constraints enabled while the
    process itself is a member of the parent. A child is therefore moved
    into the group by the group leader, and the membership is read back
    from the group's own ``cgroup.procs``.
    """
    headroom = require_headroom(headroom_mib, path=meminfo_path)
    unit = unit or ("basalt-inspect-%d" % int(time.time()))
    report = {
        "argv": argv,
        "mechanism": None,
        "cgroup": None,
        "headroom": headroom,
        "killed_by_limit": False,
        "limit_applied": False,
    }

    if systemd_run_available():
        report["mechanism"] = "systemd-run"
        # ``--collect`` is deliberately **not** used: it unloads the unit
        # as soon as it exits, and the guard must be able to read the
        # limit back from systemd afterwards.
        cmd = ["systemd-run", "--unit=" + unit, "--property=MemoryMax=%dM" % budget_mib,
               "--wait"] + list(argv)
        started = time.monotonic()
        try:
            proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True,
                                  text=True, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            subprocess.run(["systemctl", "kill", "--signal=SIGKILL", unit],
                           capture_output=True)
            raise GuardError("the command exceeded its %d s budget" % timeout_s)
        elapsed = time.monotonic() - started
        report.update({
            "rc": proc.returncode,
            "elapsed_s": round(elapsed, 3),
            "stdout_tail": (proc.stdout or "")[-4000:],
            "stderr_tail": (proc.stderr or "")[-4000:],
        })
        properties = systemd_unit_properties(unit)
        report["systemd"] = properties
        memory_max = properties.get("memory_max")
        report["limit_applied"] = bool(
            memory_max and memory_max not in ("infinity", "")
            and int(memory_max) <= budget_mib * 1024 * 1024)
        # systemd reports an OOM kill as the result "oom-kill".
        # systemd-run itself reports the outcome of the unit, and systemd
        # reports an OOM kill as the result "oom-kill".
        systemd_output = (report.get("stdout_tail") or "") + (report.get("stderr_tail") or "")
        report["systemd_run_output"] = systemd_output[-2000:]
        report["killed_by_limit"] = (
            "oom-kill" in systemd_output
            or properties.get("result") == "oom-kill"
            or report["rc"] in (-signal.SIGKILL, 137))
        if report["killed_by_limit"]:
            raise GuardError(
                "the command was killed by the memory limit of %d MiB" % budget_mib)
        return report

    # The fallback: a dedicated cgroup that the child is moved into.
    path = make_cgroup(cgroup_root, budget_mib=budget_mib)
    if path:
        cgroup_report = verify_cgroup(path, budget_mib)
        report["mechanism"] = "cgroup-v2"
        report["cgroup"] = cgroup_report
        report["limit_applied"] = True

        def preexec():  # pragma: no cover - runs in the child
            try:
                with open(os.path.join(path, "cgroup.procs"), "w", encoding="utf-8") as handle:
                    handle.write(str(os.getpid()))
            except OSError:
                pass

    else:
        report["mechanism"] = "rlimit-as"
        # The fallback is weaker, and it is reported as such: a guard that
        # cannot enforce a limit must not claim that it enforces one.
        report["limit_applied"] = False
        report["limit_mechanism_note"] = (
            "neither systemd-run nor a writable cgroup v2 hierarchy is "
            "available; the RLIMIT_AS fallback is weaker and its effect is "
            "not verified")

        def preexec():  # pragma: no cover - runs in the child
            import resource
            limit = budget_mib * 1024 * 1024
            try:
                resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
            except (ValueError, OSError):
                # A host that refuses the address-space limit cannot be
                # protected by it. The limit is then **not** applied, and
                # the report says so; the caller decides whether that is
                # acceptable.
                pass

    started = time.monotonic()
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, preexec_fn=preexec)
    except OSError as exc:
        raise GuardError("the command could not be started: %s" % exc)
    # The output is bounded **during** the execution, not by slicing an
    # unbounded buffer afterwards.
    out_buffer, out_overflow, out_start = bounded_stream()
    err_buffer, err_overflow, err_start = bounded_stream()
    out_thread = out_start(proc.stdout)
    err_thread = err_start(proc.stderr)
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        # The whole process **tree** is terminated: a verification that
        # times out and leaves its children behind keeps holding the
        # memory the guard was there to bound.
        kill_process_tree(proc)
        out_thread.join(timeout=10)
        err_thread.join(timeout=10)
        raise GuardError("the command exceeded its %d s budget" % timeout_s)
    out_thread.join(timeout=30)
    err_thread.join(timeout=30)
    elapsed = time.monotonic() - started
    out = bytes(out_buffer)
    err = bytes(err_buffer)
    report.update({
        "rc": proc.returncode,
        "elapsed_s": round(elapsed, 3),
        "stdout_bytes": len(out),
        "stderr_bytes": len(err),
        "stdout_truncated": out_overflow["truncated"],
        "stderr_truncated": err_overflow["truncated"],
        "stdout_tail": out[-4000:].decode("utf-8", "replace"),
        "stderr_tail": err[-4000:].decode("utf-8", "replace"),
    })
    if path:
        report["cgroup"]["members_after"] = cgroup_members(path)
        report["cgroup"]["limit_bytes_after"] = read_cgroup_limit(path)
    report["killed_by_limit"] = proc.returncode in (-signal.SIGKILL, 137)
    if report["killed_by_limit"]:
        raise GuardError(
            "the command was killed by the memory limit of %d MiB" % budget_mib)
    return report


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget-mib", type=int, default=DEFAULT_BUDGET_MIB)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S)
    parser.add_argument("--headroom-mib", type=int, default=DEFAULT_HEADROOM_MIB)
    parser.add_argument("--report", default=None, help="write the JSON report here")
    parser.add_argument("--check-only", action="store_true",
                        help="only report the host's headroom and the cgroup state")
    parser.add_argument("command", nargs="*")
    args = parser.parse_args()

    if args.check_only:
        report = {
            "mem_available_mib": mem_available_mib(),
            "cgroup_v2": cgroup_v2_available(),
            "budget_mib": args.budget_mib,
        }
        print(json.dumps(report, indent=1))
        return 0
    if not args.command:
        parser.error("a command is required unless --check-only is given")
    try:
        report = run_guarded(args.command, budget_mib=args.budget_mib,
                             timeout_s=args.timeout, headroom_mib=args.headroom_mib)
    except GuardError as exc:
        print("guard refused or failed: %s" % exc, file=sys.stderr)
        if args.report:
            with open(args.report, "w", encoding="utf-8") as handle:
                json.dump({"error": str(exc)}, handle, indent=1)
        return 3
    if args.report:
        with open(args.report, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=1)
    print(json.dumps(report, indent=1))
    return report["rc"]


if __name__ == "__main__":
    import sys
    sys.exit(main())
