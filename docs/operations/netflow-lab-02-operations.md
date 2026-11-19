# The NetFlow laboratory — operations

**ACT:** ACT-NETFLOW-LAB-02
**Date:** 2026-11-19

This document is the operating manual of the NetFlow laboratory. It covers
the daily operation, the retention, the monitoring, the rollback and the
known limitations of the deployment.

The measurements and the capacity model are in
[the measured capacity report](netflow-lab-02-capacity-measurement.md);
the record of what was executed is in
[the execution report](netflow-lab-02-execution-report.md).

---

## 1. What the laboratory is

```
              ┌──────────────────────────────────────────────────────┐
              │                exporters (NetFlow v9)                │
              │  ubuntu-inference-01  ·  pve  ·  ubuntu-flow-collector-01
              └───────────────────────┬──────────────────────────────┘
                                      │
                  NetFlow v9, two independent destinations
                                      │
               ┌──────────────────────┴──────────────────────┐
               ▼                                             ▼
     ┌───────────────────────┐                 ┌─────────────────────────┐
     │  PATH A — the archive │                 │  PATH B — the analytics │
     │  9995/udp → nfcapd    │                 │  2055/udp → Akvorado     │
     │  /srv/flow-data/nfcapd│                 │  → Kafka → ClickHouse   │
     │  7-day retention      │                 │  Kafka 24 h, CH 7 days  │
     └───────────────────────┘                 └─────────────────────────┘
```

| Component | Version | Where |
| --- | --- | --- |
| `nfcapd` / `nfdump` / `nfexpire` | **1.7.3-1build2** (Ubuntu `noble/universe`) | `ubuntu-flow-collector-01` |
| Akvorado | **2026.10.1** (`quay.io/akvorado/akvorado@sha256:6454527f…`) | `ubuntu-flow-collector-01` |
| Apache Kafka | **4.3.1** (`apache/kafka@sha256:77e3df90…`) | `ubuntu-flow-collector-01` |
| ClickHouse | **26.8.40.7** (`clickhouse/clickhouse-server@sha256:6d462904…`) | `ubuntu-flow-collector-01` |
| Valkey | **9.1** (`valkey/valkey@sha256:3ab0eca8…`) | `ubuntu-flow-collector-01` |
| Traefik | **v3.7** (`library/traefik@sha256:a6c0194d…`) | `ubuntu-flow-collector-01` |
| `softflowd` | **1.1.0-1build2** (Ubuntu), **1.1.1-1** (Debian) | the three exporters |
| Docker Engine / Compose | **29.1.3** / **2.40.3** | `ubuntu-flow-collector-01` |

Every container image is pinned by an **immutable digest**. No image uses
a `latest` tag.

---

## 2. The daily operation

### 2.1 The health of the collector

```sh
# On the collector
systemctl is-active nfcapd-flow-archive.service        # the archive path
systemctl is-active akvorado-stack.service              # the analytics path
systemctl is-active flow-collector-capacity.timer        # the capacity guard
docker compose -f /srv/flow-data/akvorado/docker-compose.yml \
                -f /srv/flow-data/akvorado/docker-compose-lab.yml ps
ss -lunp | grep -E '9995|2055'                          # the two listeners
```

The two listeners that must be bound are `0.0.0.0:9995/udp` (the archive)
and `0.0.0.0:2055/udp` (the analytics). The ports `4739`, `6343` and
`8081` **must not** be bound: the upstream Compose file publishes them,
and the baseline of the laboratory removes those publications.

Both collection paths are owned by a **systemd unit**, and the capacity
guard stops and starts those units. The unit of the analytics path is
`akvorado-stack.service`; it was installed by ACT-NETFLOW-LAB-03 and it
declares the same dependency on the data filesystem that the archive
path declares.

### 2.2 The health of the exporters

```sh
# On each exporter
systemctl is-active softflowd.service
sudo -n systemctl show softflowd.service -p MainPID -p ActiveState
```

The exporter must be `active` with a non-zero `MainPID`. A unit in
`activating (auto-restart)` means that the daemonised child could not
start; the journal names the reason.

### 2.3 The flow of the laboratory

```sh
# The archive path
sudo -n nfdump -R /srv/flow-data/nfcapd -c 20

# The analytics path
sudo -n docker exec akvorado-clickhouse-1 clickhouse-client -q \
  "SELECT ExporterName, count() FROM flows GROUP BY ExporterName ORDER BY ExporterName"
```

Both paths must show the same three exporters. A missing exporter in one
path but not in the other is a receiver failure, not an idle exporter.


---

## 3. The retention

| Path | Retention | Mechanism | Enforcement |
| --- | --- | --- | --- |
| Archive | **7 days** | `nfexpire -e /srv/flow-data/nfcapd -t 7d` | the unit `nfcapd-flow-archive-expire.timer`, hourly |
| Kafka | **24 hours** | `retention.ms: 86400000` on the `flows` topic | the topic configuration of the orchestrator |
| ClickHouse | **7 days** | the `resolutions` TTLs of `akvorado.yaml` (`168h`) | the `TTL` clauses of the tables |

**The retention cleanup only ever removes data that is *older* than the
retention target.** There is no task anywhere in the deployment that
truncates an archive, removes an archive that is inside the window, or
deletes a ClickHouse part by hand. A disk-pressure problem is reported by
the capacity guard and, at the suspension threshold, the ingestion is
stopped — the data is never destroyed to make room.

### 3.1 The seven-day target is a *fit*, not yet an elapsed period

The laboratory was measured over 34 minutes. The measurement proves that
seven days of the measured traffic **fits** in the 119 GiB of usable space
(0.24 GiB needed). It does **not** yet prove that the retention *survives*
seven days of elapsed time, because the archive is not seven days old.
The `nfexpire` timer is the mechanism that will make it true, and it is
deployed and enabled.

---

## 4. The monitoring

### 4.1 The capacity guard

The unit `flow-collector-capacity.timer` runs
`/usr/local/sbin/flow-capacity-guard` once per minute.

| Threshold | Action |
| --- | --- |
| 70 % of the data filesystem | a **warning** in the journal |
| 80 % | a **critical** in the journal |
| 85 %, or less than 10 GiB free | the **pilot ingestion is suspended** |
| the data mount is missing | the ingestion is suspended, exit status 3 |

**The suspension stops the receivers, and it causes data loss.**

NetFlow v9 is carried over **UDP**. A datagram that reaches a host whose
listener is not running is discarded by the network stack: there is no
buffer that holds it and replays it later. The exporters keep sending, so
the ingestion resumes by itself when the suspension is lifted, but the
flows that the receivers missed during the suspension are **gone**.

The suspension is therefore a deliberate **loss of telemetry**, and the
duration of the suspension is the size of the gap in the archive. The
guard reports the loss; it does not claim that the receivers catch up.

> **This corrects ACT-NETFLOW-LAB-02**, which stated that "the exporters
> keep sending, so the receivers catch up when the suspension is lifted,
> and nothing is lost while the filesystem is full". That claim was
> wrong for this pipeline: a UDP datagram that reaches a closed port is
> discarded, and it is not replayed.

### 4.1.1 The verification of the suspension

The guard verifies every operation and records only what it has
**achieved**, never what it intended:

| Situation | What the guard does |
| --- | --- |
| a receiver cannot be stopped | the suspension is **not** recorded, the failure is visible, and the next run retries |
| a receiver that is not loaded | the suspension is **not** recorded, and the failure names the unit |
| a stop that returns without the unit leaving the active state | the suspension is **not** recorded |
| a receiver that comes back on its own | the guard stops it again, on the next run |
| a receiver that cannot be released | the suspension **stays**, and the next run retries |

The state of the guard is recorded in
`/var/lib/flow-capacity-guard/capacity-state.json`, which lives **outside**
the monitored data filesystem: a state file on the data disk is lost
exactly when it is needed most.

```sh
journalctl -u flow-collector-capacity.service --since "-1 hour" --no-pager
cat /var/lib/flow-capacity-guard/capacity-state.json
```

The exit statuses of the guard are `0` (the decision was carried out),
`3` (the data filesystem is missing or carries the wrong identity), `4`
(the decision could **not** be carried out, so the next run retries) and
`5` (another run holds the lock, so this run did nothing).

### 4.2 The separate observation of the disk consumers

The three consumers of the data disk grow at different rates, and they are
observed separately:

```sh
sudo -n du -sb /srv/flow-data/nfcapd      # the archive
sudo -n du -sb /srv/flow-data/kafka       # the Kafka log
sudo -n du -sb /srv/flow-data/clickhouse  # the ClickHouse data
```

The deployment records these three sizes on every run, and the role
`flow_collector_observability` writes them into the fact
`flow_collector_observability_capacity_consumer_sizes`.

### 4.3 The exporter counters

```sh
# The exporter's own counters, on an exporter
sudo -n softflowctl -c /run/softflowd/softflowd.ctl show
```

The exporter does not expose a Prometheus endpoint, so the drop counters
of the exporter are read through its control socket and the counters of
the receivers through their own status.

---

## 5. The rollback

The laboratory has three independent rollback paths. Each of them is
exercisable without a rebuild.

### 5.1 Stop the ingestion of one exporter

```sh
sudo -n systemctl stop softflowd.service
```

The exporter stops exporting; the receivers keep their data. This is the
rollback for a suspected disturbance of the observed host.

### 5.2 Stop one collection path

```sh
# The archive path
sudo -n systemctl stop nfcapd-flow-archive.service

# The analytics path
cd /srv/flow-data/akvorado
sudo -n docker compose -f docker-compose.yml -f docker-compose-lab.yml \
  stop akvorado-inlet
```

The other path is unaffected: the two paths are independent, and this was
verified in both directions.

### 5.3 Roll back the whole stack

```sh
cd /srv/flow-data/akvorado
sudo -n docker compose -f docker-compose.yml -f docker-compose-lab.yml down
sudo -n systemctl disable --now nfcapd-flow-archive.service
```

The persistent data on `/srv/flow-data` is **not** touched by either
command.

### 5.4 The rollback of the OpenTofu change

The ACT applied exactly one OpenTofu change: `on_boot` of the collector
changed from `false` to `true`. The rollback is a single attribute:

```hcl
on_boot = false
```

It is applied through the same gate as every other plan:

```sh
tofu plan -out=rollback.tfplan
python3 plan_gate.py rollback.tfplan \
  --allow-action proxmox_virtual_environment_vm.flow_collector:update \
  --forbid proxmox_virtual_environment_vm.inference \
  --forbid proxmox_hardware_mapping_pci.tesla_p40 \

---

## 6. The management path and the exposure

| Endpoint | Address | Reachable from |
| --- | --- | --- |
| The NetFlow listener of the analytics path | `0.0.0.0:2055/udp` | the laboratory network |
| The NetFlow listener of the archive path | `0.0.0.0:9995/udp` | the laboratory network |
| The console of Akvorado | `127.0.0.1:18081/tcp` | **the collector only** |
| The private entry point (ClickHouse, configuration) | `127.0.0.1:18080/tcp` | **the collector only** |
| The ClickHouse HTTP interface | the container network | the stack only |
| The Kafka listener | the container network | the stack only |

The **console** refuses an unauthenticated request: the `default-user`
of the upstream configuration carries an **empty** login, so the request
is refused instead of being served as a default user. The management path
of the laboratory is the **SSH access to the collector**, which carries the
same protection as the rest of the infrastructure.

The **firewall** of the collector:

```
Status: active
Default: deny (incoming), allow (outgoing), deny (routed)
22/tcp                     ALLOW IN    192.168.50.0/24
9995/udp                   ALLOW IN    192.168.50.0/24
2055/udp                   ALLOW IN    192.168.50.0/24
```

### 6.1 The Kafka UI is disabled

The upstream Compose file publishes a Kafka topic browser. The laboratory
puts it into an unused Compose profile, so it never starts. The
`kafka-ui` service is present in the file and **not running**.

---

## 7. The deployment

```sh
cd ansible
export SSH_AUTH_SOCK=/private/tmp/com.apple.launchd.d79HgW0fyF/Listeners

# The bootstrap of the collector (identity, storage, base)
ansible-playbook -i inventory/homelab.ini playbooks/flow_collector.yml

# The application stack (archive, analytics, security, capacity guard)
ansible-playbook -i inventory/homelab.ini playbooks/flow_collector_stack.yml

# The three stages of the exporter, in this order
ansible-playbook -i inventory/homelab.ini playbooks/flow_exporter_inference.yml
ansible-playbook -i inventory/homelab.ini playbooks/flow_exporter_collector.yml
ansible-playbook -i inventory/homelab.ini playbooks/flow_exporter_proxmox.yml
```

**A stage that fails stops the deployment before the next stage begins.**
The exporter playbooks are `any_errors_fatal: true` and `serial: 1`.

### 7.1 The read-only preflight

```sh
ansible-playbook -i inventory/homelab.ini playbooks/flow_collector.yml --tags preflight
```

The preflight is **read-only** and runs in every selection of the
playbook, because every task of the role carries the `always` tag. Every
mutating role begins with a gate that requires the *authoritative*
preflight result of the **current run**, so the preflight cannot be
bypassed through a tag or through the direct invocation of a role.

---

## 8. The known limitations

1. **The seven-day retention is proven to *fit*, not to have *elapsed*.**
   The archive is 34 minutes old. See section 3.1.
2. **The measured rate is 2.61 records/s**, which is the rate of a
   laboratory network with light traffic. A busy network would ingest
   more; the capacity guard protects against that.
3. **The exporter does not expose a Prometheus endpoint**, so its drop
   counters are read through its control socket rather than scraped.
4. **The address of the collector comes over DHCP.** A lease change moves
   the collector, and the exporters that point at it have to follow. The
   inventory and the exporter configuration have to be updated together.
5. **The `softflowd` versions differ between the exporters**: 1.1.0 on
   the Ubuntu guests and 1.1.1 on the Debian-based Proxmox host. The
   option that declares the exporter address (`-e`) exists only in 1.1.1,
   and the role detects the difference and omits the option where it does
   not exist. The exporter identity is therefore carried by the source
   address of the datagram on the two Ubuntu exporters.
6. **The SHA-256 of the cloud image is verified manually.** The size check
   in the OpenTofu configuration is a size check and not a cryptographic
   checksum; the digest is verified by hand, out of band, and the
   verification is recorded in the comments of `collector.tf`.

  --forbid proxmox_download_file.ubuntu_noble
tofu apply rollback.tfplan
```

**The boot policy of the inference VM is never changed by this
laboratory.** VM 200 keeps `onboot: 0`.
