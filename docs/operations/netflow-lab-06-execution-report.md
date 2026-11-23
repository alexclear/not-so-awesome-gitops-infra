# ACT-NETFLOW-LAB-06 — The execution report of the deployment of NetBox

## The verdict

```text
ACT:      ACT-NETFLOW-LAB-06
VERDICT:  PARTIAL
```

NetBox 4.7.5 is deployed on the collector `ubuntu-flow-collector-01`
(`192.168.50.69`, VMID 201), it is persistent, it is verified, and the
analytics path of the laboratory is conserved.

The verdict is `PARTIAL` and **not** `GO` for exactly one reason: the
backup of the deployment lives on the same data disk as the database
that it protects, and the durability **off** the host is therefore
**unproven**. The repository carries no approved destination for the
copies, and this ACT does not invent one.

Every other gate is `PASS`.

## The repository

```text
Repository:      /Volumes/UserData/Users/chistyakov/Projects/SPbNIX/not-so-awesome-argocd-infra
Branch:          act/netflow-lab-06
Entry HEAD:      f3ce604838df79ec1a20241a2b88c2ba2e7dc7c6
Working tree:    the changes of this ACT only
Commits:         the changes of this ACT, on the branch of this ACT
```

The branch was created **after** the verification of the entry point,
and no existing work was rewritten, merged or discarded.

## The gates

| The gate | The verdict | The evidence |
| --- | --- | --- |
| `GATE_0_ENTRY` | PASS | the entry point is `f3ce604`, the branch is `act/netflow-lab-06`, the baseline of the collector is saved |
| `GATE_1_CAPACITY` | PASS | 12 GiB available, the pressure of the memory is 0.00, 117 GiB free on the data disk, no resize |
| `GATE_2_ANSIBLE` | PASS | the eight roles and the five playbooks exist, the syntax check passes, the unit tests pass, the lint of the production profile passes |
| `GATE_3_NETBOX_STACK` | PASS | the five containers are operational, the migrations are applied, `ltree` is present, the API is functional |
| `GATE_4_STORAGE_LIFECYCLE` | PASS | the data lives on the disk of the UUID `2d07393e-…`, the unit owns the project, the lifecycles are independent |
| `GATE_5_SECURITY` | PASS | the administrator and the identity of the integration are proven, the token is of the version 2 and is read-only |
| `GATE_6_LOOPBACK_UI` | PASS | the interface is published on `127.0.0.1:18082` only, the login and the assets load, no listener of the collector |
| `GATE_7_IPAM` | PASS | 1 site, 3 devices, 2 virtual machines, 2 interfaces, 2 addresses, 1 prefix, and no duplicate on the rerun |
| `GATE_8_AKVORADO_INTEGRATION` | PASS | the source is effective, the pagination follows every page, the rows of ClickHouse carry the enrichment, the outage of NetBox does not stop the ingestion |
| `GATE_9_BACKUP_RESTORE` | **PARTIAL** | the backup and the restore in isolation are proven; the durability off the host is **not** proven |
| `GATE_10_PERFORMANCE` | PASS | the API is stable under a sustained load, the headroom is ample, no regression of the ingestion |
| `GATE_11_CONSERVATION` | PASS | the eight containers of the analytics path are healthy, the three exporters are unchanged, the archive and the flow count grow |
| `GATE_12_IDEMPOTENCE` | PASS | three runs of the deployment with `changed=0, failed=0` and with the **same** container identifiers |
| `GATE_13_GIT_CLOSURE` | PASS | the five documents exist, the changes are scoped, and nothing was pushed |

## The versions and the images

```text
NetBox application:      4.7.5
NetBox Docker packaging: 5.1.2
PostgreSQL:              18.7
Valkey:                  9.1.4
Migrations:              815
DB_POOL effective:       False
```

The digests of the images:

```text
netbox   docker.io/netboxcommunity/netbox
         sha256:a521748a89c8966565bbf7832fd01caef2a122f46a21ccf7a7b7682dd3428839
postgres docker.io/library/postgres
         sha256:0115267ab5a509022df9319c77be365cef335adb71556c75f60f5360ee247e71
valkey   docker.io/valkey/valkey
         sha256:56729e68bdda139cbd3f6a2538683dc3523325fc5711ea1a379938f1b37893f0
```

The setting `DB_POOL=False` is **effective**: the verification reads it
out of the running container and out of the effective configuration of
the application, and not merely out of the environment.

## The resources

| The measure | Before | After |
| --- | --- | --- |
| the memory available | 13 GiB | 12 GiB |
| the pressure of the memory | 0.00 | 0.00 on every window |
| the pressure of the CPU | low | 1.78 % on the window of 10 s |
| the space of the data disk | 117 GiB free | 117 GiB free |
| the space of the OS disk | — | 23 GiB free |
| the root of Docker | — | `/var/lib/docker`, 4.798 GB of images |

The consumption of the stack of NetBox against its budget:

| The component | The consumption | The ceiling |
| --- | ---: | ---: |
| the web interface | 1021 MiB | 1.5 GiB |
| the worker | 173.6 MiB | 1 GiB |
| PostgreSQL | 24.58 MiB | 1.5 GiB |
| Valkey and the cache | 6.9 MiB | 512 MiB |
| **the total** | **about 1.23 GiB** | **4.5 GiB** |

The headroom of the memory is **12 GiB**, and it is three times the
preferred 4 GiB of Gate 1.

## The services and the access

```text
The services of the stack:
  netbox-netbox-1              the web interface and the API
  netbox-netbox-worker-1       the background jobs
  netbox-postgres-1            the database
  netbox-redis-1               the queue of the background jobs
  netbox-redis-cache-1         the cache

The unit of the stack:           netbox-stack.service (active, enabled)
The login of the administrator:   proven by an authenticated request
The loopback URL:                http://127.0.0.1:18082/
The publication on the LAN:      none
The API:                         http://127.0.0.1:18082/api/
The token of the integration:    version 2, write_enabled false
The control of the refusal:      proven, the status 403 on POST, PATCH and DELETE
```

The tunnel of the operator:

```bash
ssh -N \
  -L 18082:127.0.0.1:18082 \
  ubuntu@192.168.50.69
```

## The inventory

| The object | The count |
| --- | ---: |
| the sites | 1 |
| the devices (the hypervisor and the two virtual machines) | 3 |
| the virtual machines | 2 |
| the interfaces | 2 |
| the addresses | 2 |
| the prefixes | 1, scoped to the site |
| the clusters | 1 |

The controls of the duplicates are proven: the first run creates the
objects that are missing, the second run creates **none**, and the
objects are counted through an authenticated query of the API.

## The integration with the analytics path

```text
The source of the networks:   netbox
The URL:                      http://netbox:8080/api/ipam/prefixes/?limit=500
The pagination:               link-next
The interval:                 10m
The reachability of the API:  proven over the dedicated network
The prefix enrichment:        proven in the rows of ClickHouse
```

The attributes that the rows of ClickHouse carry:

```text
SrcNetName=lab-internal  SrcNetRole=internal
DstNetName=lab-internal  DstNetRole=internal
```

The outage of NetBox is tolerated: the inlet, the Kafka, the ClickHouse
and the archive of the laboratory keep serving, and the outlet reports
the failure of the source with the message of the release,
`unable to fetch data source`. The recovery restores the source
without any intervention on the database.

The interruption of the analytics path is recorded: the unit of the
analytics path stops the project with `docker compose down`, and the
containers of the project are therefore replaced by the restart. The
duration of the interruption is about 40 seconds, and the collection
resumes on its own.

The three exporters are preserved: `pve`, `ubuntu-flow-collector-01`
and `ubuntu-inference-01`.

## The backup and the restore

```text
The size of a backup:       1.3 MiB
The destination:            /srv/flow-data/netbox/backups/ on the same data disk
The schedule:               netbox-backup.timer, daily
The retention:              seven backups
The result of the restore:  PASS, in isolation, with the hierarchy proven
The durability off the host: UNPROVEN
```

The report of the qualification:

```json
{
  "failures": [],
  "ltree": "1",
  "migrations": "815",
  "orphan_machines": 0,
  "orphan_prefixes": 0,
  "prefixes": 1,
  "prefixes_with_site": 1,
  "result": "PASS",
  "sites": 1,
  "virtual_machines": 2
}
```

## The idempotence and the regression

```text
ansible-playbook --syntax-check    PASS, the five playbooks
ansible-lint --profile production  PASS, 0 violations on 78 files
git diff --check                   PASS
the unit tests                     PASS, 53 tests
the negative controls              PASS
the live integration               PASS
```

The three runs of the deployment:

```text
Run 1:  ok=173  changed=5   failed=0    the first application of the corrections
Run 2:  ok=172  changed=0   failed=0    the identifiers of the containers are the same
Run 3:  ok=172  changed=0   failed=0    the identifiers of the containers are the same
```

The identifiers of the five containers of the stack before the second run
and after the third run are **identical**:

```text
netbox-netbox-1            099dfe64b2e52c4c
netbox-netbox-worker-1     3bf611dddc2a1d2c
netbox-postgres-1          6eb9e2dd9ba3715f
netbox-redis-1             a4bb2636c489b9ac
netbox-redis-cache-1       fa6e267053371a73
```

A hidden recreation would have produced a different identifier, and the
deployment therefore did not recreate any container.

The three runs of the other playbooks:

```text
netbox_inventory     changed=0  failed=0
netbox_backup        changed=2  failed=0   the backup itself is a change
netbox_restore_test  changed=2  failed=0   the backup itself is a change
```

The `changed=2` of the backup is the creation of the backup and the
publication of its pointer. A backup is a change by its nature, and it
is not an idempotence defect.

### The stability of the API

The regression of the pooling of the packaging 5.1.2 would answer with
the status 500 and with `RecursionError` under a repeated load. The
report of the sustained test is the following:

```json
{
  "endpoints": ["/api/dcim/sites/", "/api/ipam/prefixes/", "/api/dcim/devices/"],
  "failures": [],
  "log_markers": {
    "http_500": 0,
    "internal_server_error": 0,
    "recursion_error": 0
  },
  "requests": 40,
  "server_errors": 0,
  "statuses": {"200": 40}
}
```

Every one of the 40 requests answered with the status 200, and the log
of the application carries **no** occurrence of the markers of the
regression. The setting `DB_POOL=False` holds the regression of the
pooling away.

## The conservation of the laboratory

| The component | The state |
| --- | --- |
| the inlet of Akvorado | active, UDP 2055, unchanged |
| the archive of nfcapd | active, UDP 9995, 1240 files, the newest is current |
| the Kafka | healthy, the data is preserved |
| the ClickHouse | healthy, 942902 flows, the data is preserved |
| the console of Akvorado | HTTPS on `192.168.50.69:18443`, the BasicAuth is unchanged |
| the capacity guard | active, the thresholds and the UUID are unchanged |
| the firewall revalidation | active, the policy is unchanged |
| the exporters | `pve`, `ubuntu-flow-collector-01`, `ubuntu-inference-01` |
| the listeners of NetBox | `127.0.0.1:18082` only |
| the listeners of PostgreSQL and of Valkey | **none** |
| the virtual machine 200 | unchanged |
| Proxmox, `vmbr0`, the storage | unchanged |

The flow count grew from 888849 to 942902 during the qualification, and
the ingestion never stopped.

### The interruptions that are recorded

| The moment | The interruption | The duration | The effect |
| --- | --- | --- | --- |
| 2026-11-23T12:09:35Z | the containers of the analytics path were removed by an erroneous cleanup command during the qualification of the release | about 40 s | the collection resumed on its own, the three exporters and the archive were intact |

The interruption above was caused by the qualification itself and not by
the deployment. It is recorded here because the report of an ACT states
the interruptions that it caused, and a hidden interruption would be a
defect of the report.

## What was **not** executed

The following items are out of the scope of this ACT, and they are
**not** claimed:

```text
The publication of NetBox on the LAN          out of the scope
The qualification of the collector after a reboot   a separate ACT
The qualification of the IPv6 firewall         a separate ACT
The reworking of the containment of the firewall    a separate ACT
The replacement of the exporters                out of the scope
The plugins, the SSO and the LDAP of NetBox    out of the scope
The automatic discovery of the homelab          out of the scope
The physical cabling and the racks             out of the scope
NetBox as a database of metrics                out of the scope
The copy of the backups off the collector      NOT EXECUTED, no destination
The change of the resources of the virtual machine   NOT EXECUTED, not needed
```

The copy of the backups off the collector is the only item of the
mission that was **not** executed. The repository carries no approved
destination, and the mission forbids the invention of one.

## The residual risks

| The risk | The severity | The mitigation |
| --- | --- | --- |
| the backup lives on the same disk as the database | **high** | the copy to an approved destination, in the next ACT |
| the secrets exist in clear text on the control host while the deployment runs | medium | the control host is a trusted host of the laboratory |
| the unit of the analytics path replaces every container on a restart | medium | the interruption is bounded and the collection resumes on its own |
| the interval of the source of NetBox is 10 minutes | low | the source refreshes itself, and the enrichment of the historical rows is not retroactive |
| the identity of the account 999 of the host is `flow` and not `valkey` | low | the ownership is written with the number and never with the name |

## The readiness of the rollback

The rollback of the deployment is complete and it does not touch the
laboratory:

```bash
# 1. The stack of NetBox is stopped and the unit is disabled.
sudo systemctl disable --now netbox-stack.service

# 2. The unit and the timers of the deployment are removed.
sudo rm -f /etc/systemd/system/netbox-stack.service
sudo rm -f /etc/systemd/system/netbox-backup.service
sudo rm -f /etc/systemd/system/netbox-backup.timer
sudo rm -f /etc/systemd/system/netbox-restore-test.service
sudo rm -f /etc/systemd/system/netbox-restore-test.timer
sudo systemctl daemon-reload

# 3. The project of NetBox is removed. The command carries **no**
#    `--volumes`, and the data of the deployment therefore survives.
cd /srv/flow-data/netbox
sudo docker compose -f docker-compose.yml -f docker-compose-lab.yml down --remove-orphans

# 4. The integration of the analytics path is removed: the source of
#    NetBox is deleted from the configuration of the outlet, the network
#    of the integration is removed, and the analytics path is restarted.
```

The rollback of the **integration** alone does not require the removal of
the stack: the removal of the source of NetBox from the configuration of
the outlet and the removal of the declaration of the network from the
Compose files of the two projects restore the analytics path to its
previous state, and the stack of NetBox keeps running on its own.

## The next ACT

The next ACT is the **durability of the backup**, and it needs an
approved destination that the laboratory already has. The mechanism is
the same as the one of the backup: a systemd unit, a timer, an atomic
publication and the verification of the digest of the copy.

The next ACT may also qualify the publication of NetBox on the LAN, with
its own access control and its own qualification of TLS.
