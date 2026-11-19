# The NetFlow laboratory — architecture and deployment

This document describes the architecture of the network-flow recording
laboratory and the state of its deployment after **ACT-NETFLOW-LAB-01**.

The laboratory has two **independent** collection paths. They receive the
same flows, they store the flows separately, and either one can be
rebuilt, re-ingested or discarded without touching the other. The
independence is the point: it is what makes the archive a usable
fallback for the interactive analytics, and it is what keeps a failure in
one path from taking the other path with it.

> **This document describes the architecture.** The state of the
> deployment after **ACT-NETFLOW-LAB-02** is recorded in
> [the execution report of that ACT](netflow-lab-02-execution-report.md).
> The laboratory is functional: both collection paths ingest, and the
> three exporters export. The measured values are in
> [the measured capacity report](netflow-lab-02-capacity-measurement.md).

---

## 1. The two independent collection paths

```
            ┌──────────────────────────────────────────────────────┐
            │                exporters (NetFlow v9)                │
            │  ubuntu-inference-01  ·  pve  ·  ubuntu-flow-collector-01
            └───────────────────────┬──────────────────────────────┘
                                    │
                    NetFlow v9, two independent destinations
                                    │
             ┌──────────────────────┴──────────────────────┐
             │                                             │
             ▼                                             ▼
   ┌───────────────────────┐                 ┌─────────────────────────┐
   │  PATH A — the archive │                 │  PATH B — the analytics │
   │                       │                 │                         │
   │  9995/udp             │                 │  2055/udp               │
   │  → nfcapd             │                 │  → Akvorado             │
   │  → nfdump files       │                 │  → Kafka                │
   │  → /srv/flow-data/nfcapd                 │  → ClickHouse           │
   │                       │                 │  → /srv/flow-data/clickhouse │
   │  7-day retention      │                 │  → /srv/flow-data/kafka │
   │  authoritative        │                 │  interactive analytics  │
   │  archive, re-readable │                 │  (Grafana/Superset)     │
   └───────────────────────┘                 └─────────────────────────┘
```

| | Path A | Path B |
| --- | --- | --- |
| Destination port | `9995/udp` | `2055/udp` |
| Receiver | `nfcapd` | Akvorado (FlowCollector) |
| Storage | nfdump files on the dedicated data disk | Kafka → ClickHouse |
| Retention | **7 days**, by rotation of the nfdump files | Kafka 24 h; ClickHouse per its own policy |
| Purpose | the authoritative archive, re-readable with `nfdump` | interactive analytics |
| Independence | its own directory, its own format | its own directory, its own database |

The two paths share the **collector host** and the **data disk**, and
nothing else. The archive is not a view of the ClickHouse data and the
ClickHouse data is not derived from the archive: both are written
directly by their own receiver, from the same wire protocol.

---

## 2. The requirements that this architecture carries forward

These requirements are the agreed design of the laboratory. They are
recorded here because they constrain every following ACT.

### 2.1 NetFlow v9, two independent destinations

The exporters speak **NetFlow v9** (not sFlow, not IPFIX) and send to
**two** independent destinations. The two destinations are configured
separately in every exporter, so that the failure of one receiver — or
the deliberate removal of one path — does not stop the other.

A single destination would make the archive and the analytics two views
of one pipeline: a broken `nfcapd` would also stop the ClickHouse
ingestion. Two destinations remove that coupling.

### 2.2 The ports

| Port | Protocol | Receiver |
| --- | --- | --- |
| `9995/udp` | NetFlow v9 | `nfcapd` (Path A, the archive) |
| `2055/udp` | NetFlow v9 | Akvorado (Path B, the analytics) |

Both ports are UDP and both are unprivileged, so no exporter needs a
privileged port to send.

### 2.3 Static exporter and interface metadata

The metadata of every exporter — its name, its address, and the
**interface** whose traffic it exports — is **static and declared**, not
discovered. It is written once, in the configuration of the exporter,
and it is recorded in the repository.

The reason is that a flow record has to be attributable to a source
*and* to an interface. When the interface is discovered at runtime, the
attribution changes when the routing changes, and the archive becomes
ambiguous: the same 5-tuple can be attributed to two different
interfaces over the retention window.

The declaration for this laboratory:

| Exporter | Address | Exported interface | Index | Note |
| --- | --- | --- | --- | --- |
| `ubuntu-inference-01` | `192.168.50.239` | the guest's `eth0` | 2 | the inference VM |
| `ubuntu-flow-collector-01` | `192.168.50.69` | the guest's `eth0` | 2 | the collector itself |
| `pve` | `192.168.50.201` | `vmbr0` | 4 | the Proxmox host; observes the virtual network |

Since ACT-NETFLOW-LAB-02 the three exporters are **real Ansible
targets**. The `flow_exporter_softflowd` role manages them, with the
exporter identity, the exported interface, its index and the sampling
policy declared in `ansible/inventory/host_vars/`. The role verifies
the index against the live facts of the host before it installs
anything.

### 2.4 Seven-day retention

The archive keeps **seven days** of flows. This is a hard requirement of
the laboratory and it is not reduced silently: see
[the capacity report](netflow-lab-01-capacity-audit.md) for the
consequence that the currently provisioned 128 GiB data disk does **not**
hold seven days at the expected flow rate, and for the disk change that
the next ACT has to approve.


### 2.5 Explicit sampling assumptions

The sampling rate of every exporter is **declared and explicit**. A
sampling factor of 1 (every packet) and a sampling factor of 512 (every
512th packet) produce flow records that differ by two and a half orders
of magnitude in volume.

An exporter that samples is declared with its factor, and the factor is
recorded next to the exporter. The size of the archive is computed from
the declared factor, and a query over the archive has to state the
factor, because a sampled archive does not carry the true flow count.

### 2.6 Source exporter identity and double-counting safeguards

Two hosts that observe the same communication produce **distinct flow
observations**. The laboratory has three exporters, and the collector is
one of them, so a communication between two exporters can be observed up
to three times.

The safeguards:

1. **Every record carries the identity of its source.** The exporter
   name and the exported interface are part of the record, and the
   collector is configured with one listener and one source identity per
   exporter. The records of two exporters are never merged into one
   stream.
2. **The analyses are grouped by source.** A query over the archive or
   over ClickHouse states the source exporter, and the reports that
   compare exporters use the same source on both sides.
3. **The double-counting factor is part of the storage model.** It is
   the `D` of the capacity report, and it is declared per scenario
   instead of being assumed away.
4. **The total across exporters is never presented as a total of the
   network.** The number of distinct communications is derived as
   `F / D` per scenario, not as `F`.

### 2.7 Controlled access to the operational telemetry

The operational telemetry of the laboratory — the receiver's own counters,
the exporter's packet and flow counters, the disk usage of the archive
and the Kafka log — is **controlled**:

* It is not published on a public endpoint.
* It is read through the management path, with the same SSH access that
  the rest of the infrastructure uses, and it is not a separate service
  with its own authentication.
* The ClickHouse and Kafka data of the collector are not exposed to the
  laboratory network.

The reason is that the counters carry the internal structure of the
network: which hosts talk to which, how much, and when. That is the
same information that the flows themselves carry, and it deserves the
same protection.

### 2.8 The later measurement of throughput, loss and collector utilisation

Three quantities are **not** known today and have to be measured in the
next ACT:

---

## 3. The deployment

### 3.1 The collector

| Item | Value |
| --- | --- |
| VM ID | 201 |
| Name | `ubuntu-flow-collector-01` |
| Node | `pve` |
| Address | `192.168.50.69` (DHCP, from the router at `192.168.50.1`) |
| MAC | `BC:24:11:91:C5:8A` |
| OS | Ubuntu Server 24.04.5 LTS (Canonical cloud image) |
| CPU | 6 vCPU, `type = host` (AVX2 exposed) |
| RAM | 16 GiB |
| OS disk | 32 GiB, `scsi0`, `tank` |
| Data disk | 128 GiB, `scsi1`, `tank`, serial `flow-collector-data` |
| GPU | none |
| Machine / BIOS | `q35` / `ovmf` |
| Network | `vmbr0`, VirtIO |

The machine ID of the guest is
`b9f899878d7348528b23eae821685657`, which is the SMBIOS UUID that
Proxmox assigned to VM 201. It is the identity that the Ansible role
proves before it touches anything.

### 3.2 The declaration

| Artefact | Path |
| --- | --- |
| OpenTofu configuration | `pve-opentofu-ubuntu/collector.tf` |
| OpenTofu variables | `pve-opentofu-ubuntu/variables.tf` |
| Plan gate | `pve-opentofu-ubuntu/plan_gate.sh` |
| Ansible inventory | `ansible/inventory/homelab.ini` |
| Ansible group variables | `ansible/inventory/group_vars/flow_collectors.yml` |
| Ansible playbook | `ansible/playbooks/flow_collector.yml` |
| Storage role | `ansible/roles/flow_collector_storage/` |
| Base role | `ansible/roles/flow_collector_base/` |
| Capacity audit | `docs/operations/netflow-lab-01-capacity-audit.md` |
| Execution report | `docs/operations/netflow-lab-01-execution-report.md` |

### 3.3 The storage layout on the collector

The data disk is mounted at `/srv/flow-data` **by its filesystem UUID**,
because the device name of a virtio disk is a function of the
enumeration order and is not stable across reboots.

| Directory | Owner | Purpose |
| --- | --- | --- |
| `/srv/flow-data/nfcapd` | `flow:flow` | the nfdump archive (Path A) |
| `/srv/flow-data/kafka` | `flow:flow` | the Kafka log (Path B) |
| `/srv/flow-data/clickhouse` | `flow:flow` | the ClickHouse data (Path B) |
| `/srv/flow-data/akvorado` | `flow:flow` | the Akvorado state (Path B) |
| `/srv/flow-data/log` | `flow:flow` | the logs of the receivers |

The service account `flow` exists and owns the directories, but runs no
service yet.

---

## 4. What the next ACT has to do

The infrastructure is ready. The next ACT installs the stack and starts
the ingestion:

1. Install `softflowd` on the three exporters, with the **static**
   source identity, the **static** exported interface and the **declared**
   sampling factor of section 2.3 and 2.5.
2. Install `nfcapd`/`nfdump` on the collector and open `9995/udp`.
3. Install Akvorado, Kafka and ClickHouse on the collector and open
   `2055/udp`.
4. **Measure** the throughput, the loss and the collector utilisation
   (section 2.8) and replace the assumed `F` and the assumed bytes per
   flow with the measured values.
5. Re-derive the disk requirement from the measured values and **approve
   a disk change** if seven days of retention does not fit (section 2.4).
6. Set the retention of the archive to seven days and of the Kafka log to
   24 hours, and add the monitoring on the disk usage.


| Quantity | What it answers |
| --- | --- |
| **Throughput** | how many flow records per second the collectors actually receive, against the assumed `F` |
| **Loss** | how many packets and flows the exporters drop, between the exporter's counter and the collector's counter |
| **Collector utilisation** | how much CPU, memory and I/O the collectors use at that throughput |

These three measurements are the calibration of the storage model. Until
they exist, the disk sizing rests on assumptions, and this is recorded
as an explicit open item rather than as a solved question.
