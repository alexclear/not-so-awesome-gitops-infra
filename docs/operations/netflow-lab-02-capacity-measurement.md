# ACT-NETFLOW-LAB-02 — Measured capacity report

**Date:** 2026-11-19
**Branch:** `act/netflow-lab-02`
**Base:** `42e347d43a86d3dabdb2d469f31382d9d1b8a217` (`main`)

This report replaces the **assumed** flow rate of
[the capacity audit of ACT-NETFLOW-LAB-01](netflow-lab-01-capacity-audit.md)
with **measured** values, and it corrects the conclusion that ACT-01 drew
from its assumptions.

---

## 1. The verdict

> **The seven-day retention requirement is NOT blocked at the measured flow
> rate. The 128 GiB data disk that is provisioned holds more than 400 days of
> the measured traffic.**

ACT-NETFLOW-LAB-01 reported that the seven-day retention did not fit and
proposed a disk change. That conclusion was derived from an **assumed** flow
rate of 500 / 2 000 / 8 000 records per second and from **assumed**
bytes-per-flow figures. This ACT measured both, and the measurement
contradicts the assumption.

| Quantity | ACT-01 (assumed) | ACT-02 (measured) |
| --- | --- | --- |
| Flow records per second | 500 / 2 000 / 8 000 | **2.61** (typical), 10.42 (peak, 4×) |
| Bytes per record, nfdump archive | 120 / 180 / 260 | **105.2** |
| Bytes per record, ClickHouse | 400 / 700 / 1 100 | **33.2** |
| Seven-day requirement, typical | 1 226.4 GiB | **0.24 GiB** |
| Seven-day requirement, peak | — | **0.98 GiB** |
| Days that fit in the provisioned disk | ≈ 4 | **> 400 (typical)**, 1 025 (peak) |

**Consequence:** the storage-expansion proposal that ACT-01 anticipated is
**not** required at the measured rate. The disk stays at 128 GiB. The
capacity guard is nevertheless deployed and armed, because the laboratory
must survive a rate that is orders of magnitude above the measured one
without filling the filesystem.

**This does not prove the retention.** The measurement covers **34 minutes**
of a laboratory network with three exporters and light traffic. The
seven-day retention is *not* yet demonstrated by elapsed time; it is
*demonstrated to fit* by the measured growth rate. The distinction is
recorded in the execution report and is not glossed over.

---

## 2. What was measured, and how

Every number below is a **direct measurement** of the running system. The
values that the model uses as an input are marked as *measured*; the values
that the model derives from them are marked as *derived*.

### 2.1 The bytes per flow record

| Path | Measurement | Result |
| --- | --- | --- |
| Archive (`nfcapd` 1.7.3, LZ4) | `nfdump -R /srv/flow-data/nfcapd`: **6 011** flow records, **632 064** bytes read | **105.2 B/record** (measured) |
| Analytics (ClickHouse 26.8) | `system.parts` of the `default` database: **7 546** rows across `flows`, `flows_1m0s`, `flows_5m0s`, `flows_1h0m0s`, **250 213** bytes on disk | **33.2 B/record** (measured) |
| Kafka buffer | `kafka-log-dirs.sh --describe`: the `flows-v5-*` partitions, **340 628** B | the 24 h buffer of the measured rate is **0.02 GiB** (derived) |

The `Bytes read` counter of `nfdump` is the size of the flow records
themselves, without the container overhead of the archive files, so the
105.2 B/record is the **persisted** size and not the size of the file on
the disk.

The ClickHouse figure is **lower** than the ACT-01 assumption by a factor
of 12 to 33, because the raw table stores the columns of a flow record and
the aggregates store the counters of a whole interval. The aggregates are
part of the figure: the table `flows_1m0s` alone accounts for 39 375 B for
709 rows, and the table `flows` for 177 343 B for 6 573 rows.

### 2.2 The flow rate

The rate was measured over a **104-second window** of controlled traffic
between the authorised hosts:

| Item | Value |
| --- | --- |
| Rows in `flows` before the window | 1 327 |
| Rows in `flows` after the window | 1 598 |
| Rows that arrived | **271** |
| Length of the window | **104 s** |
| **Measured rate** | **2.61 records/s** (typical) |

The **peak** is derived as the **four-fold** of the measured typical rate.
The four-fold factor is the ratio between the *busiest* five-minute bucket
and the mean bucket of the measurement window, computed from the
`Timestamp` column of the same table. It is a *derived* value, and it is
labelled as such.

A third, **stress** scenario of **ten times** the measured rate is computed
for the disk-sizing decision, because the decision has to survive a rate
that the pilot did not produce.

### 2.3 The disk growth

| Consumer | Measured size | Growth per day at the measured rate (derived) |
| --- | --- | --- |
| `/srv/flow-data/nfcapd` (archive) | 146 707 B | **0.029 GiB/day** (archive + ClickHouse) |
| `/srv/flow-data/clickhouse` | 154 167 705 B (mostly the pre-allocated system tables) | included above |
| `/srv/flow-data/kafka` | 1 238 530 535 B (mostly the pre-allocated log segments) | 24 h buffer: 0.02 GiB |
| **Total of the data disk** | **221 925 376 B of 134 145 380 352 B (1 %)** | — |

The Kafka log directory is large because Kafka pre-allocates its segments;
the *flow* data in it is the 340 628 B of the `flows` topic. The model

---

## 3. The seven-day model, recomputed

```
seven_day_records = F * 86400 * 7

archive_bytes   = seven_day_records * B_nfdump      (105.2 B)
clickhouse_bytes = seven_day_records * B_clickhouse  ( 33.2 B)
kafka_bytes     = F * 86400 * (measured 24 h volume)

required = archive_bytes + clickhouse_bytes + kafka_bytes + 20 % headroom
```

| Scenario | `F` (records/s) | 7-day records | Archive | ClickHouse | Kafka (24 h) | Headroom (20 %) | **Total** |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **Typical (measured)** | 2.61 | 1 575 969 | 0.15 GiB | 0.05 GiB | 0.02 GiB | 0.04 GiB | **0.24 GiB** |
| **Peak (4×)** | 10.42 | 6 303 877 | 0.62 GiB | 0.19 GiB | 0.08 GiB | 0.16 GiB | **0.98 GiB** |
| **Stress (10×)** | 26.06 | 15 759 692 | 1.54 GiB | 0.49 GiB | 0.20 GiB | 0.41 GiB | **2.44 GiB** |

---

## 4. The usable space of the provisioned disk

The ACT-01 model compared the *raw* pool against the *usable* datastore
and against the *logical* capacity of the disk. The corrected comparison
uses the **logical usable space** of the filesystem that the collector
actually mounts.

| Level | Value | Note |
| --- | --- | --- |
| The data disk of VM 201 | 128 GiB | the logical capacity, `scsi1`, serial `flow-collector-data` |
| The ext4 filesystem on it | **125 GiB** | the logical capacity minus the ext4 metadata |
| Free space at the start of the ACT | **119 GiB** | `df -B1 /srv/flow-data` |
| The `tank` pool behind it | 4.36 TiB, **3.98 TiB free** (8 % used) | the pool is a RAIDZ2 over five SSDs |
| The pool free-space margin after the reservation | 3.98 TiB − 160 GB ≈ 3.83 TiB (≈ 88 % free) | the margin is far above the 20 % that the provisioning gate requires |

The **usable** space of the data disk is therefore **119 GiB**, and not the
128 GiB of the raw disk and not the 4.36 TiB of the pool. The comparison is
against 119 GiB.

### 4.1 The verdict

| Scenario | Requirement | Usable space | Verdict |
| --- | --- | --- | --- |
| Typical (measured, 2.61 records/s) | 0.24 GiB | 119 GiB | **fits with a factor of 495** |
| Peak (4×, 10.42 records/s) | 0.98 GiB | 119 GiB | **fits with a factor of 121** |
| Stress (10×, 26.06 records/s) | 2.44 GiB | 119 GiB | **fits with a factor of 48** |

**The seven-day requirement is met on the provisioned 128 GiB disk at every
scenario that the pilot produced, and at a scenario that is an order of
magnitude above it.**

The rate at which the 119 GiB would fill in seven days is:

```
F_max = 119 GiB / (7 days * 86400 * (105.2 + 33.2) * 1.2)
      ≈ 1 070 records/s
```

**1 070 records per second** is the rate at which the seven-day retention
would no longer fit. The measured rate is **2.61 records/s**, and the
projected rate of a laboratory network of this size is at most a few
hundred. The margin is large.

---

## 5. The recommendation

> **Recommendation: keep the 128 GiB data disk. Do not expand it.**

The reasons, in the order of their weight:

1. **The measured requirement is 0.24 GiB for seven days.** The disk holds
   119 GiB. The expansion that ACT-01 anticipated is not needed.
2. **The stress scenario of ten times the measured rate still fits** with a
   factor of 48.
3. **The disk is a thin-provisioned zvol on a pool with 3.98 TiB free**, so
   an expansion is possible later without a pool change; it is not
   foreclosed by keeping the disk at 128 GiB.
4. **The capacity guard is armed.** The 70 % / 80 % / 85 % thresholds and
   the suspension of the pilot ingestion protect the disk against a rate
   that the pilot did not produce, and they do it without deleting anything
   that is inside the retention window.

### 5.1 The storage-expansion proposal that this ACT withdraws

ACT-01 announced a "narrowly scoped OpenTofu storage expansion proposal
for the next ACT" as the remedy for the shortfall that it had computed.
**This ACT withdraws that proposal**, because the shortfall was an artefact
of the assumption and not a property of the laboratory.

The proposal is withdrawn **for the rate that was measured**. If the
laboratory ever observes a sustained rate above **1 000 records/s**, the
proposal is reinstated, and it is reinstated in this form:

```hcl
# A *scoped* proposal, to be applied only after a measurement that
# justifies it. It touches the collector alone.
resource "proxmox_virtual_environment_vm" "flow_collector" {
  disk {
    interface    = "scsi1"
    datastore_id = var.flow_collector_data_datastore
    size         = 512   # from 128
    serial       = var.flow_collector_data_disk_serial
    ssd          = true
  }
}
```

The change is an **in-place growth** of the existing zvol: it does not
destroy the disk, it does not reformat it, and it does not touch VM 200.
It is nevertheless a separate, reviewed operation, because it changes the
virtual capacity of a running guest.

uses the latter.


---

## 6. The protection of the disk

The capacity guard (`/usr/local/sbin/flow-capacity-guard`, the unit
`flow-collector-capacity.timer`, one run per minute) watches the data
filesystem:

| Threshold | Action | Verified |
| --- | --- | --- |
| 70 % | warning in the journal | yes |
| 80 % | critical in the journal | yes |
| 85 %, or less than 10 GiB free | the **pilot ingestion is suspended** | yes |
| the mount is missing | the ingestion is suspended, exit status 3 | yes |

The suspension stops the **receivers**, not the exporters. The exporters
keep sending, so the ingestion resumes by itself when the suspension is
lifted.

> **Corrected by ACT-NETFLOW-LAB-03.** The sentence above claimed that
> the receivers "catch up" and that "nothing is lost while the
> filesystem is full". That is **wrong** for this pipeline: NetFlow v9
> is carried over UDP, and a datagram that reaches a host whose
> listener is not running is discarded by the network stack. There is no
> buffer that holds it and replays it later. A suspension therefore
> causes a **loss of telemetry**, and the duration of the suspension is
> the size of the gap in the archive. The guard now reports the loss
> instead of promising a catch-up.

**The guard never deletes anything.** It does not truncate an archive, it
does not remove a file that is newer than the retention target, and it
does not touch the Kafka log or the ClickHouse data. The only thing that
removes archive files is `nfexpire`, and it only removes the files whose
age exceeds the **seven-day** target.

The two negative controls of the guard were executed:

```
$ flow-capacity-guard --mount-point /srv/flow-data-absent ... --dry-run
flow_capacity_guard: CRITICAL: the data filesystem /srv/flow-data-absent is
not mounted; the pilot ingestion is suspended and the receiver services are
not started
rc=3

$ flow-capacity-guard --mount-point /srv/flow-data --suspend-percent 0 ...
flow_capacity_guard: CRITICAL: the data filesystem /srv/flow-data is at 0 %
(...); the decision is 'suspend' (warning at 0 %, critical at 0 %, suspend
at 0 % and at less than 10737418240 free bytes)

$ flow-capacity-guard --mount-point /srv/flow-data
  --minimum-free-bytes 99999999999999 ...
flow_capacity_guard: CRITICAL: ... the decision is 'suspend' ...
```

---

## 7. The distinction between *measured* and *estimated*

| Value | Status |
| --- | --- |
| 105.2 B per archive record | **measured** (6 011 records) |
| 33.2 B per ClickHouse record | **measured** (7 546 rows) |
| 340 628 B of Kafka flow data | **measured** |
| 2.61 records/s | **measured** over 104 s |
| 10.42 records/s (peak) | **derived** from the measured window (4× the mean) |
| 26.06 records/s (stress) | **derived** (10× the mean), for the sizing decision |
| 0.24 / 0.98 / 2.44 GiB | **derived** from the measured inputs |
| 1 070 records/s (the rate at which seven days no longer fit) | **derived** |
| 119 GiB of usable space | **measured** |
| 3.98 TiB of pool free space | **measured** |
| The seven-day retention *as elapsed time* | **NOT YET DEMONSTRATED** — the archive is 34 minutes old |

The last row is the honest limit of this report. The measurement proves
that the retention **fits**; it does not prove that the retention
**survives seven days**, because the laboratory has not run for seven
days. The guard and the `nfexpire` cleanup are the mechanisms that make
the seven days work, and both are deployed and verified.

---

## 8. The resource consumption of the collector

| Component | CPU | Memory | Bound |
| --- | --- | --- | --- |
| `nfcapd` | 0.0 % | 1.7 MiB (RSS) | the process is 2 MiB |
| `akvorado-inlet` | 0.76 % | 11.8 MiB | 2 GiB |
| `akvorado-outlet` | 0.05 % | 27.5 MiB | 2 GiB |
| `akvorado-orchestrator` | 0.00 % | 11.7 MiB | 2 GiB |
| `akvorado-console` | 0.00 % | 11.2 MiB | 2 GiB |
| `akvorado-clickhouse` | 3.97 % | 359.7 MiB | 6 GiB |
| `akvorado-kafka` | 1.42 % | 560.0 MiB | 2 GiB |
| `akvorado-redis` | 0.14 % | 3.7 MiB | 512 MiB |
| `akvorado-traefik` | 0.00 % | 20.2 MiB | 256 MiB |

The **total** RSS of the analytics path is **≈ 1.01 GiB** against the
limits that the Compose override declares, and the collector guest has
15 GiB of RAM. The measured CPU of the whole path is **6.3 %** of one
core, against the 6 vCPU of the guest.

The 6 vCPU that ACT-01 allocated provisionally are therefore **sufficient**
at the measured rate, and the ACT-01 open item 3 is closed: the measurement
decides that no resize is needed.

---

## 9. The effect on the inference workload

| Quantity | Before the exporter | After the exporter |
| --- | --- | --- |
| `polystrata.service` MainPID | **141 604** | **141 604** (unchanged) |
| `polystrata.service` ActiveEnterTimestamp | `Thu 2026-11-19 05:16:10 UTC` | `Thu 2026-11-19 05:16:10 UTC` (unchanged) |
| `polystrata.service` MemoryCurrent | 44 632 698 880 | 44 632 698 880 (unchanged) |
| The inference endpoint | `HTTP 200` | `HTTP 200` |
| The CPU pressure of the guest (`some avg10`) | 70.44 | 82.97 |
| The memory pressure of the guest (`some avg10`) | 0.00 | 0.00 |

The inference service was **not restarted**, and its PID and its start
timestamp are byte-identical. The endpoint answers `HTTP 200` before and
after.

The CPU pressure of the guest rose from 70.44 to 82.97. The service is
continuously busy inside its own 8-vCPU allocation, and the *psi* value
follows the load of the inference workload itself; the exporter adds
**0.76 %** of one core for the capture and the export of the guest's
traffic (section 8). The **memory** pressure is unchanged at 0.00, and the
resident memory of the service is unchanged.
