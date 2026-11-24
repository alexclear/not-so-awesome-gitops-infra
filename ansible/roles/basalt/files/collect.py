#!/usr/bin/env python3
"""The resource telemetry collector for the Basalt-vs-Strata comparison.

One file samples both engines' resource use on the same host, at the same
rate, so that the samples can be compared without a second collector
being a source of difference.

What is sampled, once per interval
----------------------------------

* ``nvidia-smi --query-gpu=...`` for the GPU: utilisation, VRAM, power,
  temperature, SM clock, memory clock. The GPU UUID is recorded with
  every sample, so a host with several cards is unambiguous.
* ``/proc/<pid>/status`` and ``/proc/<pid>/io`` for every process of the
  engine's tree (the HTTP server *and* the engine child), so the RSS and
  the read counters of the real worker are included, not only the
  listener's.
* ``/proc/meminfo`` for the host's available memory.
* ``/proc/stat`` for the CPU utilisation.
* ``/proc/vmstat`` for the swap counters.
* ``/proc/diskstats`` for the block-device read bytes.

Classification
--------------

Every sample carries a ``phase`` label supplied by the caller through the
``--phase`` argument (model initialization, warm-up, fresh prefill,
generation, prefix reuse, idle). The collector itself does not guess a
phase from the numbers, because that would be an inference presented as a
measurement.

What is *not* done here
-----------------------

No page-cache eviction, no synthetic disk benchmark, no external
monitoring stack. Only the kernel's own counters are read.

Run
---

    sudo python3 collect.py --interval 1 --duration 600 \\
        --pid 1234 --pid 5678 --label strata --phase generation \\
        --output telemetry.csv
"""

from __future__ import annotations

import argparse
import csv
import subprocess
import time

GPU_FIELDS = [
    "uuid",
    "utilization.gpu",
    "memory.used",
    "power.draw",
    "temperature.gpu",
    "clocks.sm",
    "clocks.mem",
]

FIELDS = [
    "timestamp",
    "wall",
    "label",
    "phase",
    "gpu_uuid",
    "gpu_utilization",
    "gpu_memory_used_mib",
    "gpu_power_w",
    "gpu_temperature_c",
    "gpu_sm_clock_mhz",
    "gpu_memory_clock_mhz",
    "process_rss_bytes",
    "process_read_bytes",
    "major_page_faults",
    "mem_available_bytes",
    "swap_in",
    "swap_out",
    "cpu_utilization",
    "block_device_read_bytes",
    "pids",
]


def gpu_samples() -> list:
    """One row per visible GPU, from a single ``nvidia-smi`` call."""
    command = [
        "nvidia-smi",
        "--query-gpu=" + ",".join(GPU_FIELDS),
        "--format=csv,noheader,nounits",
    ]
    try:
        out = subprocess.run(command, capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return []
    rows = []
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) != len(GPU_FIELDS):
            continue
        rows.append(dict(zip(GPU_FIELDS, parts)))
    return rows


def process_totals(pids: list) -> dict:
    """RSS, read bytes and major faults of the whole process tree."""
    rss = 0
    read_bytes = 0
    faults = 0
    alive = 0
    for pid in pids:
        try:
            with open(f"/proc/{pid}/status", "r", encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("VmRSS:"):
                        rss += int(line.split()[1]) * 1024
                        break
            with open(f"/proc/{pid}/io", "r", encoding="utf-8") as handle:
                for line in handle:
                    if line.startswith("rchar:"):
                        read_bytes += int(line.split()[1])
                    elif line.startswith("read_bytes:"):
                        read_bytes += int(line.split()[1])
                    elif line.startswith("majflt:"):
                        faults += int(line.split()[1])
            alive += 1
        except (OSError, ValueError):
            continue
    return {"rss": rss, "read_bytes": read_bytes, "majflt": faults, "alive": alive}


def meminfo() -> dict:
    out = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                out[key] = int(rest.split()[0]) * 1024
    except OSError:
        pass
    return out


def vmstat() -> dict:
    out = {}
    try:
        with open("/proc/vmstat", "r", encoding="utf-8") as handle:
            for line in handle:
                key, _, value = line.partition(" ")
                out[key] = int(value)
    except (OSError, ValueError):
        pass
    return out


def cpu_utilization(previous: tuple) -> tuple:
    """CPU busy fraction since the previous sample, from ``/proc/stat``."""
    try:
        with open("/proc/stat", "r", encoding="utf-8") as handle:
            fields = handle.readline().split()
    except OSError:
        return previous, None
    values = [int(v) for v in fields[1:]]
    total = sum(values)
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    now = (total, idle)
    if previous[0] is None:
        return now, None
    d_total = total - previous[0]
    d_idle = idle - previous[1]
    if d_total <= 0:
        return now, None
    return now, round(100.0 * (d_total - d_idle) / d_total, 2)


def block_read_bytes() -> int:
    """Bytes read from the block devices, from ``/proc/diskstats``."""
    total = 0
    try:
        with open("/proc/diskstats", "r", encoding="utf-8") as handle:
            for line in handle:
                fields = line.split()
                if len(fields) < 10:
                    continue
                name = fields[2]
                if name.startswith(("sd", "nvme", "vd", "dm-", "bcache")):
                    total += int(fields[5]) * 512
    except OSError:
        pass
    return total


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--duration", type=float, default=600.0)
    parser.add_argument("--pid", action="append", default=[], type=int)
    parser.add_argument("--label", required=True)
    parser.add_argument("--phase", default="unclassified")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    previous_cpu = (None, None)
    deadline = time.time() + args.duration
    with open(args.output, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        while time.time() < deadline:
            now = time.time()
            gpus = gpu_samples()
            totals = process_totals(args.pid)
            mem = meminfo()
            vm = vmstat()
            previous_cpu, cpu = cpu_utilization(previous_cpu)
            block = block_read_bytes()
            for gpu in gpus:
                writer.writerow(
                    {
                        "timestamp": round(now, 3),
                        "wall": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                        "label": args.label,
                        "phase": args.phase,
                        "gpu_uuid": gpu.get("uuid", ""),
                        "gpu_utilization": gpu.get("utilization.gpu", ""),
                        "gpu_memory_used_mib": gpu.get("memory.used", ""),
                        "gpu_power_w": gpu.get("power.draw", ""),
                        "gpu_temperature_c": gpu.get("temperature.gpu", ""),
                        "gpu_sm_clock_mhz": gpu.get("clocks.sm", ""),
                        "gpu_memory_clock_mhz": gpu.get("clocks.mem", ""),
                        "process_rss_bytes": totals["rss"],
                        "process_read_bytes": totals["read_bytes"],
                        "major_page_faults": totals["majflt"],
                        "mem_available_bytes": mem.get("MemAvailable", ""),
                        "swap_in": vm.get("pswpin", 0),
                        "swap_out": vm.get("pswpout", 0),
                        "cpu_utilization": cpu if cpu is not None else "",
                        "block_device_read_bytes": block,
                        "pids": totals["alive"],
                    }
                )
            handle.flush()
            time.sleep(args.interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
