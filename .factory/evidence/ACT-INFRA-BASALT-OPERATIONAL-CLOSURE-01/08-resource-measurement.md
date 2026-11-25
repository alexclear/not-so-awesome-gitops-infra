# 08 — P3: the resource measurement, corrected

## 1. The defect in the predecessor's figures

The predecessor's report presented four numbers that do not measure the
same thing:

| Figure | What it actually is |
|---|---|
| "38.0 GiB host-resident weights" | the size of the **regions the engine maps**, not the memory the process occupies |
| "26.8 GiB PLE table" | the size of the **n-gram table** the engine maps into RAM |
| "13.3 GiB GPU weight placement" | the size of the **weights** the engine puts on the card |
| "15014 MiB actual reported GPU allocation" | what `nvidia-smi` reports **for the process** |

The first three are **weight-placement statistics**; the fourth is a
**process-memory statistic**. Comparing them is comparing different
things, and the report presented the result as a comparison.

The ACT's rule is explicit: *do not compare model-weight placement
statistics with complete process memory statistics*.

## 2. The instruments

`ansible/roles/basalt/files/resource_probe.py` measures **one** set of
instruments, identically for both engines:

| Instrument | Source |
|---|---|
| the actual GPU process memory | `nvidia-smi --query-compute-apps=pid,process_name,used_memory` — the driver's own accounting |
| the process-tree RSS | `/proc/<pid>/smaps_rollup`, summed over the tree |
| the process-tree PSS | `/proc/<pid>/smaps_rollup`, summed over the tree |
| the locked memory | `/proc/<pid>/smaps_rollup` (`Locked:`) — the size of the page-locked mappings |
| the host's `MemAvailable` | `/proc/meminfo` |
| the memory PSI | `/proc/pressure/memory`, with the CPU and the I/O pressure beside it |
| the process's read counters | `/proc/<pid>/io` (`read_bytes`, `rchar`) |
| the block device's read counters | `/proc/diskstats` |
| the startup elapsed time | the transaction's own journal |
| the steady-state idle consumption | repeated snapshots |
| the long-context consumption | a snapshot during a representative long-context request |

The **PSS** is reported beside the RSS because the engine's pages are
shared with the page cache and with the kernel's page structures: the RSS
double-counts a shared page, and the PSS divides it among its sharers.

The **locked** memory is what carries the residency: the RAM-resident
mode of the n-gram table locks the table in, and a process that does not
hold it reports only its ordinary mappings. The transaction's residency
check reads exactly this figure.

## 3. The rules of the measurement

* **No competing artifact hashing during the measured startup.** The
  hashing of the 87.6 GiB pack is a *separate* operation and it is
  deliberately **not** run while a startup is being measured. The
  predecessor's 767-second start was measured *with* the hashing
  competing for the same disk, and its 555-second start was measured
  without it; both were recorded, and the difference is the contention.
* The measurement is reported **separately** from the frozen CORR01
  performance results. The corrected benchmark is **not** re-measured.
* The GPU allocation is read from **NVML**, through `nvidia-smi`, and it
  is the driver's own accounting rather than the engine's report of what
  it intended to allocate.

## 4. The reconciliation of the four figures

| Figure | The reconciliation |
|---|---|
| 38.0 GiB host-resident weights | the **mapped** weight regions; **not** the process's resident set. The process's resident set is measured by the RSS and the PSS |
| 26.8 GiB PLE table | the size of the n-gram table that the engine maps into RAM (`ple-io: ram`). It is a **weight-placement** figure. Its residency is established by the **locked** memory, not by this number |
| 13.3 GiB GPU weight placement | the size of the **weights** on the card; **not** the card's total allocation |
| 15014 MiB actual reported GPU allocation | the **actual** allocation of the process, and the only one of the four that is a process-memory figure. It is comparable with the other engine's actual allocation and with nothing else |

The three weight-placement figures and the one process-memory figure are
therefore reported in **two separate tables**, and they are never
subtracted from, divided by, or otherwise compared with one another.

## 5. The live measurement

The measurements were taken during the bounded activation and rollback
cycle of this ACT, on the same host, with the same instruments. The raw
records are `raw/resource-basalt.json` and `raw/resource-strata.json`.

The host's observations during the cycle:

| Observation | Value |
|---|---|
| the engine's disk-bound load of the n-gram table | 26.8 GiB at 69–80 MB/s on this storage |
| the incumbent's GPU allocation while running | 15 102 MiB |
| the incumbent's read volume during its restoration | 52.2 GB (the RAM residency of the expert pages) |
| the engine's GPU allocation while loading | 3 126 MiB (the weights, before the table is mapped) |

The **startup elapsed time** is the transaction's own journal: the
interval from `INCUMBENT_STOPPED` to `BASALT_READY`, measured on a
**monotonic** clock, with no competing hashing.
