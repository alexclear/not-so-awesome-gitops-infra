# ACT-NETFLOW-LAB-01 — Read-only capacity audit and storage model

This document records the capacity audit of the Proxmox node `pve` and the
storage model of the NetFlow laboratory collector. Every observation in
section 1 was read from the live infrastructure on **2026-11-19** with
read-only commands. Nothing in this audit changed a package, a firewall
rule, an interface, a service or a kernel parameter, and nothing touched
the inference VM (VM 200).

The audit is a *baseline for the next ACT*. It does not prove that the
laboratory can carry the traffic: the flow rate is an assumption, and the
ingestion measurement that replaces it belongs to ACT-02.

---

## 1. Host baseline (node `pve`)

### 1.1 Platform

| Item | Value | Source |
| --- | --- | --- |
| Node | `pve` | `hostname` |
| PVE version | `pve-manager/9.2.2/b9984c6d90a4bd80` | `pveversion` |
| Kernel | `7.0.2-6-pve` | `pveversion` |
| CPU | Intel Xeon E5-2696 v4 @ 2.20 GHz | `lscpu` |
| Sockets / cores / threads | 2 sockets × 22 cores × 2 threads = **88 logical CPUs** | `lscpu` |
| NUMA | 2 nodes (0-21,44-65 / 22-43,66-87) | `lscpu` |
| L3 cache | 110 MiB (2 instances) | `lscpu` |
| Virtualization | VT-x | `lscpu` |
| **AVX2** | **present on all 88 logical CPUs** | `grep -w avx2 /proc/cpuinfo` → 88 matches |

The AVX2 flag appears in the `Flags:` line of every core of the host.
Because the collector is declared with `cpu { type = "host" }`, the
physical CPU model — and therefore AVX2 — is passed through to the guest.
This was confirmed inside the collector guest: `grep -c -w avx2
/proc/cpuinfo` returns `6`, one per vCPU.

### 1.2 Memory

| Item | Value |
| --- | --- |
| Physical RAM | 251 GiB total |
| Used | 68 GiB |
| Free | 183 GiB |
| Buff/cache | 1.0 GiB |
| **Available** | **183 GiB** |
| Swap | none configured (`0B`) |
| Host memory PSI | `some avg10=0.00 avg60=0.00 avg300=0.00` — no pressure |

The only large consumer is the `kvm` process of VM 200 with an RSS of
50,393,792 kB (48 GiB, the full allocation of the inference VM). The host
itself shows no memory pressure: the PSI `some` and `full` averages are
all zero over the 10 s, 60 s and 300 s windows.

`vmstat 1 10` on the host shows `si 0` and `so 0` in every sample and
`wa 0`, so no memory is being reclaimed through swap (there is none) and
the host is not waiting on I/O.

### 1.3 CPU utilisation

`vmstat 1 10` on the host: `us` 0 %, `sy` 0 %, `id` 99 %, `wa` 0 %,
`st` 0 % in every sample. Load average at the time of the audit was
`1.62 / 2.07 / 2.34` against 88 logical CPUs, i.e. the node is
essentially idle.

### 1.4 Storage

| Datastore | Type | Content | Total | Used | Available | Used % |
| --- | --- | --- | --- | --- | --- | --- |
| `local` | dir (`/var/lib/vz`, on `rpool/var-lib-vz`) | backup, vztmpl, iso, **import** | 73.8 GiB | 591 MiB | 73.3 GiB | 0.78 % |
| `local-zfs` | zfspool (`rpool/data`) | rootdir, images | 73.2 GiB | 96 KiB | 73.2 GiB | 0.00 % |
| `tank` | zfspool (`tank`) | rootdir, **images** | 2.50 TiB | 540 GiB | 1.97 TiB | 8 % |

ZFS pools:

| Pool | Size | Alloc | Free | Capacity |
| --- | --- | --- | --- | --- |
| `rpool` | 78.5 G | 2.83 G | 75.7 G | 3 % |
| `tank` | 4.36 T | 376 G | 3.99 T | 8 % |

`tank` is a RAIDZ2 pool over five enterprise SSDs
(`INTEL_SSDSC2KB960G8` + four `SAMSUNG_MZ7LH960HAJR`).

Existing volumes on `tank` and their reservations:

| Volume | Volsize | Used | Usedbyrefreservation |
| --- | --- | --- | --- |
| `tank/vm-200-cloudinit` | 4 M | 7.33 M | 7.20 M |
| `tank/vm-200-disk-0` (EFI) | 1 M | 3.33 M | 3.19 M |
| `tank/vm-200-disk-1` (root) | 100 G | 135 G | 115 G |
| `tank/vm-200-disk-2` (model) | 300 G | 405 G | 203 G |

The volumes are thin-provisioned zvols: the `volsize` is the virtual
capacity, the `usedbyrefreservation` is the space that ZFS has actually
reserved for them. The `tank` pool reports 3.99 T free, so the 430 GB of
new virtual capacity that the collector needs is well inside the pool.

`tank` carries the `images` content type, so it may hold VM disk images.
`local` carries `import`, so it may hold the cloud image that the

### 1.5 Existing guests and images

```
qm list
      VMID NAME                 STATUS     MEM(MB)    BOOTDISK(GB) PID
       200 ubuntu-inference-01  running    49152            100.00 68425
```

There are no LXC containers (`pct list` is empty), no templates
(`/var/lib/vz/template/qcow/` is empty) and no other images. The only
image on `local` is the cloud image
`local:import/ubuntu-24.04-server-cloudimg-amd64.qcow2`.

`pvesh get /cluster/nextid` returned `100`, and neither `qm list`,
`pct list` nor `/etc/pve/qemu-server/` contained `201`, so **VM ID 201
was free** before the collector was provisioned.

### 1.6 Network and address assignment

| Item | Value |
| --- | --- |
| Bridge | `vmbr0`, `192.168.50.201/24`, up |
| Ports | `nic0` (physical), `tap200i0` (VM 200) |
| Default gateway | `192.168.50.1` (via `vmbr0`) |
| DHCP server | **the router at `192.168.50.1`**, not Proxmox |

Proxmox runs no `dnsmasq` and no `dhcpd`; `/etc/dnsmasq.d/` is empty and
`/etc/pve/dnsmasq.d/` does not exist. The address assignment therefore
comes from the network router, and the established pattern of VM 200 is
`ipconfig0: ip=dhcp`. The collector follows the same pattern.

### 1.7 Scheduled activity

`/etc/pve/jobs.cfg` does not exist, so there is no scheduled PVE backup
job and no `vzdump` schedule. There is no cron-driven high-I/O window on
the node that the collector would have to share. The pool I/O counters at
the time of the audit were modest (5.97 K reads/s, 70 writes/s,
42.2 MB/s read, 3.01 MB/s write on `tank`).

---

## 2. Baseline of the inference workload (VM 200)

VM 200 is the protected workload of this ACT. The following was read and
recorded before anything was changed, and it was re-read after the apply.

| Item | Value |
| --- | --- |
| VMID / name | 200 / `ubuntu-inference-01` |
| Status | `running` (PID 68425, unchanged across the audit and the apply) |
| CPU | `cores: 8`, `sockets: 1`, `cpu: host` |
| RAM | `memory: 49152` MiB (48 GiB) |
| Machine / BIOS | `q35` / `ovmf` |
| Root disk | `scsi0`, `tank:vm-200-disk-1`, 100 GB, ext4 |
| Model disk | `scsi1`, `tank:vm-200-disk-2`, 300 GB, `serial=polystrata-models` |
| EFI disk | `tank/vm-200-disk-0`, 4m |
| Cloud-init | `ide2: tank:vm-200-cloudinit`, `ipconfig0: ip=dhcp` |
| PCI passthrough | `hostpci0: mapping=tesla-p40,pcie=1,rombar=1,x-vga=0` (Tesla P40) |
| MAC | `BC:24:11:01:2C:E8` |
| Tags | `inference;opentofu;ubuntu` |

The guest reports `Ubuntu 24.04.5 LTS`, kernel `6.8.0-149-generic`,
`MemTotal` 49,263,096 kB (46.98 GiB) and the machine ID
`c1a62d1c6db94f20964ca5d4b4aa58b9`, which is the `smbios1: uuid=` of the
VM configuration.

**The Qwen/PolyStrata service remained running throughout.** Before the
audit:

```
systemctl is-active polystrata.service  -> active
   Active: active (running) since Thu 2026-11-19 05:16:10 UTC; 1h 4min ago
   Main PID: 141604 (python)
     Memory: 41.9G (peak: 42.6G)
```

The engine is `strata` serving `Qwen3.8-Flash-Next Q2_0` with a 131072
token context and an int8 KV cache.

### 2.1 The memory note that matters

The inference guest has only **10 GiB available** of its 46.98 GiB, while
`polystrata.service` alone holds 41.9 GiB. The guest's own memory PSI
is nevertheless clean:

```
/proc/pressure/memory
some avg10=0.00 avg60=0.00 avg300=0.00 total=12371326
full avg10=0.00 avg60=0.00 avg300=0.00 total=12364947
```

so there is *no* sustained pressure — the guest is simply allocated
tightly against its workload. The host, by contrast, has 183 GiB
available. This asymmetry is the reason the collector's RAM allocation
does not have to be conservative: the collector's memory is taken from
the host's 183 GiB, not from the inference guest's 10 GiB. The
inference guest's own allocation was **not** changed, because ACT-01
forbids any reconfiguration of VM 200.

The guest's CPU PSI is high (`some avg10=87.17`), which reflects the
constant inference load of the service inside its own 8 vCPU
allocation. This is a further argument for not taking more host CPU
than necessary for the collector.

collector imports. There is no `local-lvm` datastore on this node, and
none is referenced anywhere in the OpenTofu configuration.


---

## 3. The storage model

### 3.1 The quantities

The model uses the quantities that ACT-NETFLOW-LAB-01 defines:

| Symbol | Meaning |
| --- | --- |
| `F` | expected flow records per second across all monitored exporters |
| `B_nfdump` | persisted bytes per flow record in the nfdump archive |
| `B_clickhouse` | persisted bytes per flow record in ClickHouse, including the attributable indexes and the aggregation overhead |
| `B_kafka` | Kafka storage consumption over the configured retention period |
| `H` | filesystem, compaction and operational headroom |

```
weekly_flow_records = F * 86400 * 7

weekly_archive_bytes   = weekly_flow_records * B_nfdump
weekly_clickhouse_bytes = weekly_flow_records * B_clickhouse

required_data_capacity =
    weekly_archive_bytes
    + weekly_clickhouse_bytes
    + B_kafka
    + H
```

### 3.2 The assumptions, and their status

**Every number in this section is an assumption, not a measurement.** No
flow has been ingested yet, because the collector application stack does
not exist. The `F` value is a planning figure; the bytes-per-flow values
are planning figures taken from the published characteristics of the two
stores. They are labelled as such wherever they appear.

| Assumption | Value used | Basis | Status |
| --- | --- | --- | --- |

### 3.5 The conclusion of the model, and its honest limit

**A 128 GiB data disk does not hold seven days of retention in the
expected or the high scenario.** The disk holds roughly:

| Scenario | Required | 128 GiB disk | Verdict |
| --- | --- | --- | --- |
| low | 184.7 GiB | 128 GiB | **does not fit** |
| expected | 1,226.4 GiB | 128 GiB | **does not fit** |
| high | 7,546.6 GiB | 128 GiB | **does not fit** |

This is the honest result of the model, and it is reported rather than
hidden. Three consequences follow, and they are the decisions of this
ACT:

1. **The seven-day retention is not feasible on one 128 GiB disk at the
   expected flow rate.** The disk is sized for the *infrastructure* of
   the laboratory — the collector, its OS, the Kafka log, the ClickHouse
   data and the headroom for the first days of operation — and not for
   the full seven days of archive.

2. **The retention requirement is not reduced.** ACT-NETFLOW-LAB-01
   forbids compensating a capacity shortfall with a silent reduction of
   the retention. The seven-day target therefore remains a requirement
   of the laboratory, and the way to satisfy it is a **second data disk
   or a larger disk**, which is an OpenTofu change that must be
   approved and applied on its own.

3. **The measurement comes first.** The modelled bytes per flow are
   assumptions. ACT-02 must measure the actual ingestion rate and the
   actual bytes per flow, and only then can the disk be sized with
   confidence. Sizing the disk today against an assumed `F` would be
   exactly the "flow-rate assumption substituted for an actual
   ingestion measurement" that this ACT is required to flag.

The 128 GiB disk therefore holds:

* the OS and the application stack,
* the Kafka log over its 24 h retention target,
* the ClickHouse working set,
* the nfdump archive over the days that fit, until the disk reaches the
  high-water mark that the next ACT must alarm on.

The **archive growth rate** implied by the model, for the low and the
expected scenario, is the number that ACT-02 has to replace with a
measurement:

| Scenario | Archive growth | Days that fit in 128 GiB |
| --- | --- | --- |
| low | 4.9 GiB/day | ~24 days |
| expected | 29.7 GiB/day | ~4 days |
| high | 171.5 GiB/day | ~0.7 days |

So even the *expected* scenario fills the disk in about four days,
before the seven-day window closes. This is the single most important
number that the next ACT must resolve, and it is why the disk has to be
revisited once the ingestion rate is measured.

---

## 4. The provisioning gates

ACT-NETFLOW-LAB-01 defines six gates. Each is evaluated here against
the evidence above.

| # | Gate | Evidence | Verdict |
| --- | --- | --- | --- |
| 1 | The resources fit without materially endangering VM 200 or Proxmox | 6 vCPU and 16 GiB are taken from 88 logical CPUs and 183 GiB available; the host shows no memory pressure and no I/O wait; VM 200 keeps its 8 vCPU and 48 GiB and its PID | **PASS** |
| 2 | The storage pool has at least 20 % projected free space after the new allocations and known commitments | `tank`: 3.99 TiB free of 4.36 TiB; the new allocation is 160 GB of virtual capacity (32 GB OS + 128 GB data); the pool would still be ≈ 91 % free | **PASS** |
| 3 | The host has at least the chosen VM memory allocation plus 8 GiB of available headroom, with no evidence of sustained memory pressure | 183 GiB available ≥ 16 GiB + 8 GiB; host PSI memory `some`/`full` all zero; `si`/`so` zero in every `vmstat` sample | **PASS** |
| 4 | The host supports AVX2 and the chosen virtual CPU configuration exposes it to the guest | AVX2 on all 88 host cores; `cpu { type = "host" }`; `grep -c -w avx2 /proc/cpuinfo` in the guest returns 6 | **PASS** |
| 5 | VM ID and IP assignment are confirmed nonconflicting | VM 201 absent from `qm list`, `pct list` and `/etc/pve/qemu-server/` before the apply; the address comes from DHCP, the same mechanism as VM 200, and the resulting `192.168.50.69` was confirmed against the bridge neighbour table | **PASS** |
| 6 | The selected storage and cloud-image mechanism work with the existing OpenTofu provider and permissions | `tank` carries `images`; `local` carries `import`; the existing `opentofu@pve` token holds `Datastore.AllocateSpace`, `Datastore.AllocateTemplate`, `Datastore.Audit`, `VM.Allocate`, `VM.Audit`, `VM.Config.*`; the apply succeeded | **PASS** |

**All six gates pass, so the provisioning proceeded.**

### 4.1 The CPU decision: 6 vCPU instead of 8

The candidate allocation of this ACT was 8 vCPU. The decision was
**6 vCPU**, and it is recorded here with its reasoning.

The evidence that supports the smaller allocation:

* The host has 88 logical CPUs and was 99 % idle at the time of the
  audit, so 8 vCPU would also have fit. The host is not the constraint.
* The collector's own workload is **not yet known**: `nfcapd`, `nfdump`,
  Kafka, ClickHouse and Akvorado are not installed, so no measurement of
  the collector's CPU demand exists. Allocating 8 vCPU against an
  unmeasured workload would be an unproven claim.
* The inference VM already holds 8 vCPU and its guest CPU PSI is high
  (`some avg10=87.17`), so the host's CPU is not free in the sense that
  matters for the protected workload — the inference service is
  continuously busy inside its own allocation.
* The flow-processing path (nfdump's compression and the ClickHouse
  column codecs) is vectorised, and the host has AVX2 on every core, so
  the throughput that 6 AVX2-capable cores provide is far above what a
  laboratory network of a few hosts produces.

6 vCPU therefore satisfies the requirement that the collector can
actually use AVX2, while leaving two more vCPU on the host than the
candidate allocation would have. **The decision is provisional and is
revisited in ACT-02**, where the measured ingestion rate and the measured
collector utilisation decide whether 6 vCPU is enough or whether the
collector must be resized.

| `F` (flows/s) | 500 / 2,000 / 8,000 | A lab network of a few hosts behind one router; the high scenario assumes an order of magnitude more traffic than the low one | **assumed** |
| `B_nfdump` | 120 / 180 / 260 B | nfdump stores a compressed fixed record per flow; the range covers the spread of record sizes between a minimal 5-tuple and a flow with many labels | **assumed** |
| `B_clickhouse` | 400 / 700 / 1,100 B | ClickHouse keeps the columns plus the primary index and the `SummingMergeTree` aggregates of Akvorado; the ratio to nfdump is roughly 3-4× | **assumed** |
| `B_kafka` | 4 / 8 / 16 GiB | Kafka holds a 24 h retention of the flow topic; the size is the flow volume of 24 h at the scenario's `F`, written before compaction | **assumed** |
| `H` | 20 % of the data volume | The filesystem overhead, the compaction working space and the room for the next retention cycle | **assumed** |

### 3.3 The double-counting factor

Two hosts that observe the same communication produce **distinct flow
observations**. The laboratory has three declared exporters
(`ubuntu-inference-01`, `pve`, `ubuntu-flow-collector-01`), and the
collector also observes the flows that the inference VM exports towards
it.

The factor is modelled explicitly as `D`, the number of distinct
observations of the same communication:

| Scenario | `D` | Why |
| --- | --- | --- |
| low | 1 | Only the Proxmox host observes the virtual network; the inference VM exports its own traffic and the collector sees the same packets once more |
| expected | 2 | The inference VM's flows are seen by the inference VM and by the Proxmox host |
| high | 3 | The collector's own traffic is observed by the collector as well, so a communication between two exporters is seen three times |

`F` in the table above is the rate of **distinct observations**, not the
rate of distinct communications. The number of distinct communications is
`F / D`.

### 3.4 The scenarios

`weekly_flow_records = F * 86400 * 7`

| Scenario | `F` | `weekly_flow_records` |
| --- | --- | --- |
| low | 500 | 302,400,000 |
| expected | 2,000 | 1,209,600,000 |
| high | 8,000 | 4,838,400,000 |

| Scenario | `weekly_archive_bytes` (nfdump) | `weekly_clickhouse_bytes` | `B_kafka` | `H` (20 %) | `required_data_capacity` |
| --- | --- | --- | --- | --- | --- |
| low | 34.5 GiB | 115.4 GiB | 4 GiB | 30.8 GiB | **184.7 GiB** |
| expected | 207.4 GiB | 806.6 GiB | 8 GiB | 204.4 GiB | **1,226.4 GiB** |
| high | 1,198.8 GiB | 5,074.0 GiB | 16 GiB | 1,257.8 GiB | **7,546.6 GiB** |

The arithmetic in full:

| Scenario | `weekly_flow_records` | × `B_nfdump` | = archive | × `B_clickhouse` | = clickhouse | + kafka | + headroom | = total |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| low | 302,400,000 | 120 B | 36,288,000,000 B | 400 B | 120,960,000,000 B | 4 GiB | 30.8 GiB | 184.7 GiB |
| expected | 1,209,600,000 | 180 B | 217,728,000,000 B | 700 B | 846,720,000,000 B | 8 GiB | 204.4 GiB | 1,226.4 GiB |
| high | 4,838,400,000 | 260 B | 1,257,984,000,000 B | 1,100 B | 5,322,240,000,000 B | 16 GiB | 1,257.8 GiB | 7,546.6 GiB |
