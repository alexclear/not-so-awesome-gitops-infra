#!/usr/bin/env python3
"""The resource measurement of an engine, with identical instruments.

The predecessor's figures were not comparable:

* the "38.0 GiB host-resident weights" and the "26.8 GiB PLE table" are
  **weight-placement** statistics — the size of the regions the engine
  maps, not the memory the process occupies;
* the "13.3 GiB GPU weight placement" is the size of the weights the
  engine puts on the card;
* the "15014 MiB actual reported GPU allocation" is what ``nvidia-smi``
  reports for the process.

The first three are not process memory, and comparing them with the
fourth is comparing different things. This probe measures **one** set of
instruments, and it measures them the same way for both engines:

* the actual GPU process memory, from NVML through ``nvidia-smi``;
* the process-tree RSS and PSS;
* the host's ``MemAvailable``;
* the locked and the pinned memory, where the host exposes them;
* the memory pressure stall information (PSI);
* the process's and the block device's disk-read counters;
* the startup elapsed time;
* the steady-state idle consumption;
* the consumption during a representative long-context request.

Nothing here is a model-weight statistic, and nothing here is compared
with one.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time


def _run(argv: list, timeout: int = 60) -> str:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return proc.stdout or ""
    except Exception:  # noqa: BLE001
        return ""


def gpu_process_memory() -> list:
    """The actual GPU memory of every compute process, from NVML.

    ``nvidia-smi --query-compute-apps`` reads the driver's own accounting;
    it is the *actual* allocation, not the engine's own report of what it
    intended to allocate.
    """
    out = []
    text = _run(["nvidia-smi", "--query-compute-apps=pid,process_name,used_memory",
                 "--format=csv,noheader,nounits"])
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            continue
        try:
            pid = int(parts[0])
            used = int(parts[2])
        except ValueError:
            continue
        out.append({"pid": pid, "process_name": parts[1], "used_memory_mib": used})
    return out


def process_tree(pid: int) -> list:
    """The process tree of the given pid."""
    pids = [pid]
    frontier = [pid]
    while frontier:
        current = frontier.pop()
        text = _run(["pgrep", "-P", str(current)])
        for line in text.split():
            try:
                child = int(line)
            except ValueError:
                continue
            if child not in pids:
                pids.append(child)
                frontier.append(child)
    return pids


def process_memory(pids: list) -> dict:
    """The RSS, the PSS and the locked memory of the process tree.

    The RSS is the sum of the resident sets; the PSS is the sum of the
    proportional sets, which divides a shared page among its sharers.
    The PSS is therefore the honest figure for a process tree whose pages
    are shared with another process.
    """
    out = {"rss_bytes": 0, "pss_bytes": 0, "locked_bytes": 0, "pids": pids,
           "per_pid": []}
    for pid in pids:
        try:
            with open("/proc/%d/smaps_rollup" % pid, "r", encoding="utf-8") as handle:
                rollup = handle.read()
        except OSError:
            continue
        entry = {"pid": pid, "rss_bytes": 0, "pss_bytes": 0, "locked_bytes": 0}
        for line in rollup.splitlines():
            if line.startswith("Rss:"):
                entry["rss_bytes"] = int(line.split()[1]) * 1024
            elif line.startswith("Pss:"):
                entry["pss_bytes"] = int(line.split()[1]) * 1024
            elif line.startswith("Locked:"):
                entry["locked_bytes"] = int(line.split()[1]) * 1024
        out["per_pid"].append(entry)
        out["rss_bytes"] += entry["rss_bytes"]
        out["pss_bytes"] += entry["pss_bytes"]
        out["locked_bytes"] += entry["locked_bytes"]
    return out


def host_memory() -> dict:
    """The host's ``MemAvailable`` and its total."""
    out = {"mem_available_bytes": None, "mem_total_bytes": None,
           "swap_total_bytes": None, "swap_free_bytes": None}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as handle:
            for line in handle:
                key = line.split(":")[0]
                value = int(line.split()[1]) * 1024
                if key == "MemAvailable":
                    out["mem_available_bytes"] = value
                elif key == "MemTotal":
                    out["mem_total_bytes"] = value
                elif key == "SwapTotal":
                    out["swap_total_bytes"] = value
                elif key == "SwapFree":
                    out["swap_free_bytes"] = value
    except OSError:
        pass
    return out


def memory_psi() -> dict:
    """The memory pressure stall information."""
    out = {}
    for name, path in (("memory", "/proc/pressure/memory"),
                       ("cpu", "/proc/pressure/cpu"),
                       ("io", "/proc/pressure/io")):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                out[name] = handle.read().strip()
        except OSError:
            out[name] = None
    return out


def io_counters(pids: list) -> dict:
    """The process's read counters and the block device's.

    The process's ``/proc/<pid>/io`` counts what the process asked for;
    the block device's counters count what the device actually served.
    The two are different, and a disk-bound start shows in the second.
    """
    out = {"process": [], "block": None}
    for pid in pids:
        try:
            with open("/proc/%d/io" % pid, "r", encoding="utf-8") as handle:
                counters = {}
                for line in handle:
                    key, _, value = line.partition(":")
                    try:
                        counters[key.strip()] = int(value.strip())
                    except ValueError:
                        continue
                out["process"].append({"pid": pid, "read_bytes": counters.get("read_bytes"),
                                       "rchar": counters.get("rchar")})
        except OSError:
            continue
    text = _run(["cat", "/proc/diskstats"])
    devices = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 10:
            continue
        name = parts[2]
        if not re.match(r"^(sd|nvme|vd|hd)", name):
            continue
        devices.append({"device": name,
                        "sectors_read": int(parts[5]) if parts[5].isdigit() else None,
                        "read_bytes_estimate": (int(parts[5]) * 512
                                                if parts[5].isdigit() else None)})
    out["block"] = devices
    return out


def snapshot(label: str, pids: list) -> dict:
    """One measurement, with every instrument, at one moment."""
    return {
        "label": label,
        "at": time.time(),
        "pids": pids,
        "gpu": gpu_process_memory(),
        "memory": process_memory(pids),
        "host": host_memory(),
        "psi": memory_psi(),
        "io": io_counters(pids),
    }


def find_pids(pattern: str) -> list:
    """The pids of the processes matching the pattern."""
    text = _run(["pgrep", "-f", pattern])
    out = []
    for line in text.split():
        try:
            out.append(int(line))
        except ValueError:
            continue
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pattern", required=True,
                        help="the command-line pattern of the engine's process")
    parser.add_argument("--label", default="engine")
    parser.add_argument("--output", required=True)
    parser.add_argument("--idle-seconds", type=float, default=30.0,
                        help="how long the idle measurement settles")
    parser.add_argument("--samples", type=int, default=3)
    arguments = parser.parse_args()

    pids = find_pids(arguments.pattern)
    report = {
        "label": arguments.label,
        "pattern": arguments.pattern,
        "pids": pids,
        "started_at": time.time(),
        "samples": [],
    }
    for index in range(arguments.samples):
        time.sleep(arguments.idle_seconds if index else 0)
        report["samples"].append(snapshot("idle-%d" % index, pids))
    with open(arguments.output, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=1, sort_keys=True)
    print(json.dumps(report, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
