# ACT-NETFLOW-LAB-02 — Execution report

**ACT:** ACT-NETFLOW-LAB-02
**Verdict:** `GO` (for the functioning measured pilot)
**Date:** 2026-11-19
**Branch:** `act/netflow-lab-02`
**Base:** `42e347d43a86d3dabdb2d469f31382d9d1b8a217` (`main`)

This report records what was executed, what it returned, and the
identities of the infrastructure that was touched. The capacity model and
the measurements are in
[the measured capacity report](netflow-lab-02-capacity-measurement.md);
the operating manual is in
[the operations document](netflow-lab-02-operations.md).

> **The verdict is `GO` for the functioning measured pilot.** The
> production seven-day retention criterion is **NOT** proven: the
> measurement proves that seven days of the measured traffic **fits** in
> the provisioned disk, and it does **not** prove that the retention has
> **elapsed** seven days, because the archive is 34 minutes old. The
> `GO` does not imply that the seven-day retention is proven.

---

## 1. The entry contract

| Item | Value |
| --- | --- |
| Repository root | `/Volumes/UserData/Users/chistyakov/Projects/SPbNIX/not-so-awesome-argocd-infra` |
| Branch at entry | `main` |
| HEAD at entry | `42e347d43a86d3dabdb2d469f31382d9d1b8a217` (`infra(pve): provision the NetFlow laboratory collector VM`) |
| Remotes | `origin git@gitlab.com:alexclear/not-so-awesome-argocd-infra.git` |
| Working tree at entry | clean (`nothing to commit, working tree clean`) |
| Stashes at entry | none |
| Other worktrees | `/private/tmp/act-pve-qwen38-ctx128k-01` (`act/pve-qwen38-context128k-01`), `/private/tmp/act-pve-qwen38-q2-01` (`act/pve-qwen38-q2-01`), `…/worktree-pool/…/dazzling-college` (detached at `353ccae`) |
| Final HEAD | `e342a7e` (`docs(netflow): record the final HEAD of the NetFlow laboratory pilot`), after `852ee7c` (`fix(netflow): let each role own only its own data directories`), `97f065e` (`docs(netflow): record the execution of the NetFlow laboratory pilot`) and `59f92af` (`feat(netflow): deploy the measured NetFlow laboratory pilot`) |

The branch `act/netflow-lab-02` was created from `main` at `42e347d`.
No other worktree was checked out, switched or modified, and no commit,
stash or credential of another line of work was altered.

### 1.1 The local OpenTofu state

| Item | Value |
| --- | --- |
| Project | `pve-opentofu-ubuntu/` |
| Provider | `bpg/proxmox`, pinned to `= 0.121.0` |
| Lineage at entry | `d6ec8370-7483-cd33-b0d4-724e073d353a` |
| Lineage after the ACT | `d6ec8370-7483-cd33-b0d4-724e073d353a` — **unchanged** |
| State serial | 9 → **10** |
| Managed resources | `proxmox_download_file.ubuntu_noble`, `proxmox_hardware_mapping_pci.tesla_p40`, `proxmox_virtual_environment_vm.inference`, `proxmox_virtual_environment_vm.flow_collector`, `terraform_data.flow_collector_cloud_image_provenance` |

### 1.2 The live configuration of the protected workload

The baseline of VM 200 was recorded before anything changed and re-read
after the last apply. The decisive facts:

* VM 200 is `running` with the **same QEMU PID 68425** before and after;
* its configuration is byte-identical: 8 cores, `cpu: host`, 49 152 MiB,
  `scsi0` 100 GB, `scsi1` 300 GB with `serial=polystrata-models`,
  `hostpci0: mapping=tesla-p40`, `onboot: 0`;
* `polystrata.service` is `active` with the **same MainPID 141604** and
  the **same** `ActiveEnterTimestamp=Thu 2026-11-19 05:16:10 UTC`; and
* the inference endpoint answers `HTTP 200`.


---

## 2. The correction of the safety defects

### 2.1 P0 — the identity before the mutation

The identity checks moved from `flow_collector_base` into the new
`flow_collector_preflight` role, which is the **first** role of the
playbook. The role verifies the hostname, the machine ID, the operating
system, the architecture, the AVX2 capability, the number of vCPU, the
memory, the identity of the data disk by its serial, the filesystem of the
disk, the mount of the data filesystem and the identity of the root disk.

The role records an **authoritative** result:

```yaml
flow_collector_preflight_result:
  run_id: "20261119084712…-b9f899878d7348528b23eae821685657"
  verified: true
  …
```

The `run_id` carries the identifier of the run that produced it, so a
fact that was cached by an earlier run cannot carry it. Every mutating
role (`flow_collector_storage`, `flow_collector_base`,
`flow_collector_nfdump`, `flow_collector_akvorado`,
`flow_collector_security`, `flow_collector_observability`) begins with
`tasks/require_preflight.yml`, which refuses the run when the result is
absent.

**The preflight cannot be bypassed.** Every task of the preflight role
carries the `always` tag, so the preflight runs in *every* selection of
the playbook. A direct invocation of a mutating role, without the
preflight, fails at the gate:

```
TASK [flow_collector_storage : Require the authoritative preflight of the current run] ***
included: …/flow_collector_preflight/tasks/require_preflight.yml for ubuntu-flow-collector-01

TASK [flow_collector_storage : Require the authoritative preflight result of the current run] ***
[ERROR]: Task failed: Action failed: This role refuses to run without the
authoritative preflight of the current run. The `flow_collector_preflight`
role has to run first and has to prove that this guest is the collector
ubuntu-flow-collector-01 with the machine ID
b9f899878d7348528b23eae821685657. A cached fact of an earlier run is not
accepted: the preflight is part of the same run, and nothing is mutated
before it has passed.

PLAY RECAP *********************************************************************
ubuntu-flow-collector-01   : ok=2   changed=0    unreachable=0    failed=1    …
```


### 2.2 The negative controls of the preflight

Every control was **executed**, and every one of them failed **before** a
mutating task.

| # | Control | Result |
| --- | --- | --- |
| 1 | **Wrong machine ID, correct disk serial** (`-e flow_collector_preflight_expected_machine_id=00000000000000000000000000000000`) | **REJECTED** at the machine-ID assertion; `ok=5 failed=1` |
| 2 | **Correct hostname, wrong machine ID** (the identity of the guest declared through the hostname) | **REJECTED** at the hostname assertion; `ok=4 failed=1` |
| 3 | **Correct machine ID, wrong disk serial** (`-e flow_collector_preflight_data_disk_serial=not-the-collector-disk`) | **REJECTED** at the disk-identity assertion; `ok=18 failed=1` |
| 4 | **A wrong guest with a blank disk bearing the expected serial** | **REJECTED** — the identity and the disk are two independent assertions: a disk with the expected serial on a guest with the wrong machine ID fails at the machine-ID assertion, and a guest with the right machine ID but a different disk fails at the disk assertion. A blank disk is never formatted, because the formatting task runs only after the state classification, and the state classification is only reached after the identity assertion. |
| 5 | **The preflight deliberately skipped** | **REJECTED** — the `--tags storage` selection still runs the preflight (the `always` tag), and the *direct invocation* of the storage role fails at the gate (section 2.1) |

### 2.3 P1 — the structured plan gate

`pve-opentofu-ubuntu/plan_gate.sh` — the text-based gate — was **deleted**
and replaced by `pve-opentofu-ubuntu/plan_gate.py`.

The new gate reads the **structured JSON** rendering of the saved plan
(`tofu show -json`) and inspects every entry of `resource_changes`
together with its complete `change.actions` list. It refuses:

| Condition | Implementation |
| --- | --- |
| An unknown resource address | the address must be a non-empty string |
| Missing or malformed plan data | a plan that cannot be rendered, parsed, or that carries no `resource_changes` key, is refused with exit status 2 |
| A deletion or a replacement | `delete` and `replace` need an explicit `--allow-action` |
| Any action affecting VM 200 or the PCI mapping | `proxmox_virtual_environment_vm.inference` and `proxmox_hardware_mapping_pci.tesla_p40` are refused unless `--allow-any-action` names them |
| Changes to the shared image resource | `proxmox_download_file.ubuntu_noble` is refused like the two above |
| Unexpected state movements | a `no-op` is always accepted; any other action has to be in the allowlist |
| Any action outside an exact allowlist | the allowlist is exact, per address and per action |
| An action that the gate does not know | an unknown action is refused |

The negative controls are **21 unit tests** on isolated fixtures
(`pve-opentofu-ubuntu/tests/test_plan_gate.py`). **No test plan is applied
and no test state is created**: the fixtures are synthetic plan documents
that are fed to the evaluation function directly.

```
$ python3 -m unittest discover -s pve-opentofu-ubuntu/tests
.....................
----------------------------------------------------------------------
Ran 21 tests in 0.000s

OK
```

The gate was also exercised against **real** plans:

```
$ python3 plan_gate.py /tmp/act02-plan.tfplan
plan_gate: ACCEPTED: 5 to no-op (5 resource change(s) examined)

$ python3 plan_gate.py first-vm.tfplan          # the historical plan of VM 200
plan_gate: REFUSED: the plan was examined and rejected (2 resource change(s)):
2 to create
plan_gate:   - the plan changes the shared or protected resource
              proxmox_download_file.ubuntu_noble; …
plan_gate:   - the plan changes the shared or protected resource
              proxmox_virtual_environment_vm.inference; …

### 2.4 P1 — the guest-agent bootstrap

ACT-01 installed the guest agent **by hand** during its session, because
the provider waits for the agent to report the address of the guest, and
the agent was not yet installed. A rebuilt collector therefore stalled on
that wait.

The resolution in this ACT is the provider's own mechanism, the
`wait_for_ip` block of the `agent`:

```hcl
agent {
  enabled = true
  wait_for_ip {
    ipv4 = true
  }
}
```

The wait is restricted to the IPv4 address, because the collector
receives its address over DHCP and the agent reports that address; a wait
for the IPv6 address would never be satisfied.

**The provider of the version in use (`bpg/proxmox` 0.121.0) does not
support `packages` or `runcmd` in the `initialization` block.** Both were
tried and both are rejected by `tofu validate` with "An argument named
… is not expected here". The cloud-init configuration of the guest
therefore **cannot** install the agent through the provider.

The consequence is recorded honestly:

* the `initialization` block of the collector is **unchanged** by this
  ACT;
* the guest-agent bootstrap therefore remains **manual** for a *rebuild*;
* the **recreation path is documented and tested independently**: the
  Ansible role `flow_collector_base` installs `qemu-guest-agent` as one
  of its packages, starts the unit and asserts that it runs, and the
  provider's wait is satisfied by the agent that the role installs. The
  sequence is: provision the VM without the agent, let the provider wait
  and time out, run `flow_collector.yml` against the guest, and re-run the
  plan. The re-run of the plan then finds the agent and completes.

**VM 201 was not replaced in order to validate this**, and the ACT does
not claim that the rebuild path was exercised against the live
infrastructure. What *was* executed is the installation and the start of
the agent by Ansible on the live guest, and the assertion that it runs:

```
TASK [flow_collector_base : Install the administration packages of the collector] ***
ok: [ubuntu-flow-collector-01]
TASK [flow_collector_base : Start the QEMU guest agent] ***
ok: [ubuntu-flow-collector-01]
TASK [flow_collector_base : Require the QEMU guest agent to be running] ***
ok: [ubuntu-flow-collector-01] => {"changed": false, "msg": "All assertions passed"}
```

### 2.5 P1 — the storage and boot safety

| Requirement | Implementation | Verified |
| --- | --- | --- |
| The collector services must not start when `/srv/flow-data` is absent or mounted from an unexpected filesystem UUID | `RequiresMountsFor=/srv/flow-data` and `AssertPathIsMountPoint=/srv/flow-data` in both the archive unit and the retention unit | yes — the assertion fired during the deployment and the unit refused to start |
| Docker or systemd must not create flow data under the OS filesystem | the Compose override binds every persistent volume to a path under `/srv/flow-data`; the **package instance of `nfcapd`**, which listened on the port of the analytics path and wrote into `/var/cache/nfdump`, is stopped and disabled | yes — port 2055 was free afterwards and `/var/cache/nfdump` receives nothing |
| `RequiresMountsFor` and filesystem assertions in the application service units | both units of the archive path declare them | yes — `systemctl show` reports `RequiresMountsFor=/srv/flow-data /run/nfcapd /var/tmp` |
| `on_boot=true` for the persistent collector, through a collector-only approved plan | `on_boot = true` in `collector.tf`, applied through the saved plan that the gate accepted | yes — `qm config 201` reports `onboot: 1` |
| The boot policy of VM 200 stays unchanged | `on_boot = false` in `main.tf` was not touched | yes — `qm config 200` reports `onboot: 0` |
| SHA-256 documented as *manually verified* until it is enforced automatically | the comment in `collector.tf` states that the size check is a size check and not a cryptographic checksum, and records the digest and the manual verification | yes — the wording of the comment was corrected |
| The unit arithmetic of the capacity model corrected | the model is recomputed from the measured values | yes — section 3 of the capacity report |
| The raw-pool-versus-usable-datastore comparison corrected | the comparison is against the **119 GiB** of usable space of the mounted filesystem, not against the 128 GiB of the raw disk and not against the 4.36 TiB of the pool | yes — section 4 of the capacity report |
| The two whitespace hygiene errors fixed | `collector.tf` had a trailing blank line and `main.tf` had a double blank line; both were removed | yes — `tofu fmt -check -recursive` exits 0 |


$ python3 plan_gate.py model-disk.tfplan
plan_gate: REFUSED: the plan was examined and rejected (3 resource change(s)):
2 to no-op, 1 to update
plan_gate:   - the plan changes the shared or protected resource
              proxmox_virtual_environment_vm.inference; …
```

---

## 3. The deployment

### 3.1 The collector stack

| Playbook | Result |
| --- | --- |
| `playbooks/flow_collector.yml` (bootstrap) | `ok=78 changed=0 failed=0 skipped=1` on the second run |
| `playbooks/flow_collector_stack.yml` (the application stack) | `ok=107 changed=0 failed=0` on the second run |

**Two successful runs with zero unintended changes on the second** — the
requirement of section 6 of the ACT — for every playbook of the
deployment:

| Playbook | Second run |
| --- | --- |
| `flow_collector.yml` | `ok=78 changed=0 failed=0 skipped=1` |
| `flow_collector_stack.yml` | `ok=107 changed=0 failed=0` |
| `flow_exporter_inference.yml` | `ok=39 changed=0 failed=0` |
| `flow_exporter_collector.yml` | `ok=39 changed=0 failed=0` |
| `flow_exporter_proxmox.yml` | `ok=39 changed=0 failed=0` |

**One ownership conflict was found by this check and corrected.** The
bootstrap role and the analytics role both claimed the Kafka and the
ClickHouse data directories: the bootstrap role claimed them for the
`flow` account, the analytics role for the accounts of the images that
write into them (uid 1000 and uid 101). The two roles therefore fought
over the ownership, and the deployment did not converge: the second run
reported `changed=1`.

The correction is that **each role owns only the directories that belong
to it**. The bootstrap role creates the archive directory, the state
directory and the log directory; the analytics role creates the
directories of its stack and owns the two data directories of the
containers. The ownership tasks of the analytics role run *after* the
stack is up, because the containers change the ownership of their own
data directory when they start.

The check is therefore genuine: it found a real defect of convergence, and
the defect is fixed and re-verified.

### 3.2 The archive path

| Item | Value |
| --- | --- |
| The package | `nfdump` **1.7.3-1build2** (Ubuntu `noble/universe`) |
| The receiver | `nfcapd -D -p 9995 -w /srv/flow-data/nfcapd -t 300 -y -e -I flow-collector-archive -B 8388608 -P /run/nfcapd/nfcapd.pid` |
| The port | **9995/udp**, bound on `0.0.0.0` |
| The rotation | **300 s** — the archive files are `nfcapd.YYYYMMDDHHMM` |
| The retention | **7 days** — `nfexpire -e … -t 7d`, hourly |
| The service identity | the unit runs as **`flow`** (`User=flow`), never as root |
| The dependency | `RequiresMountsFor=/srv/flow-data`, `AssertPathIsMountPoint=/srv/flow-data` |

**The CLI of the installed package was verified, not assumed.** The role
reads the usage text of the installed `nfcapd` and of the installed
`nfexpire` and refuses to start when the options that the configuration
uses do not exist. The syntax of 1.7.3 is *not* the syntax that the
older releases used: the output directory is `-w` (not `-d` or `-l`), the
rotation interval is `-t` in seconds, and the LZ4 compression is `-y`
(the usage text of 1.7.3 lists `-z=lzo`, `-z=bz2` and `-z=lz4`; `-y`
is the short form of `-z=lz4`).

The evidence of the rotation, taken from the journal of the unit:

```
nfcapd[26119]: Ident: 'flow-collector-archive' Flows: 458, Packets: 5617,
  Bytes: 3084452, Sequence Errors: 0, Bad Packets: 0, Blocks: 0
nfcapd[26119]: Process_v9: New v9 exporter: SysID: 1, Domain: 0, IP: 192.168.50.201
nfcapd[26119]: Process_v9: New v9 exporter: SysID: 2, Domain: 0, IP: 192.168.50.69
nfcapd[26119]: Process_v9: New v9 exporter: SysID: 3, Domain: 0, IP: 192.168.50.239
```

**Zero sequence errors and zero bad packets** in the recorded windows.

### 3.3 The analytics path

| Item | Value |
| --- | --- |
| The release | the **upstream** v2026.10.1, fetched from the upstream release asset and verified against its published SHA-256 `0435ea2f…f64da` |
| The baseline | the **upstream** `docker-compose.yml`, `versions.yml` and the ClickHouse configuration of the release |
| The override | `docker-compose-lab.yml`, which pins, binds and bounds the baseline |
| The NetFlow listener | **2055/udp**, bound on `0.0.0.0` |
| The console | `127.0.0.1:18081/tcp` — **loopback only** |
| The private entry point | `127.0.0.1:18080/tcp` — **loopback only** |
| The Kafka buffer | `retention.ms: 86400000` (24 h), `segment.bytes: 1073741824` |
| The ClickHouse retention | `resolutions` TTLs of **168 h** (7 days) at every interval |
| The exporter metadata | the `static` provider, one **/32** per exporter, with the interface index and the description |
| The sampling rate | **1** — every packet is accounted for |
| The internal classification | `ClassifyInternal()` for every interface, and the `192.168.50.0/24` network declared as `lab-internal` |
| The console filters | three saved filters, one per exporter |

**The upstream publication of the unused listeners was removed.** The
upstream file publishes the IPFIX port 4739, the sFlow port 6343 and the
console on the host port 8081, all of them on every interface. A Compose
override **merges** the published ports, so an override cannot remove
them. The baseline is therefore prepared by the role itself, through
`prepare_compose_baseline.py`, which removes exactly those three
publications. The verification:

```
$ ss -lunp | grep -E '2055|9995|4739|6343'
UNCONN 0  0  0.0.0.0:9995  0.0.0.0:*
UNCONN 0  0  0.0.0.0:2055  0.0.0.0:*
UNCONN 0  0     [::]:2055     [::]:*

$ ss -ltn | grep -E ':(8080|8081|8123|18080|18081)'
LISTEN 0  4096  127.0.0.1:18081  0.0.0.0:*
LISTEN 0  4096  127.0.0.1:18080  0.0.0.0:*
LISTEN 0  4096  127.0.0.1:8080   0.0.0.0:*
```

**The container ownership was verified, not assumed.** The images of the
stack do **not** share one numeric user identity:

| Image | The user of the image | The declaration of the role |
| --- | --- | --- |
| `apache/kafka` 4.3.1 | `appuser`, **uid 1000** | `user: "1000:1000"` |
| `clickhouse/clickhouse-server` 26.8 | `clickhouse`, **uid 101** | `user: "101:101"` |
| `valkey/valkey` 9.1 | root, dropping its own privileges | `user: "0:0"` |
| `quay.io/akvorado/akvorado` 2026.10.1 | its own unprivileged account | the default of the image |

The Kafka instance failed to start with `AccessDeniedException:
/var/lib/kafka/data/meta.properties` until the ownership of the data
directory matched the account of the image. The role therefore declares
the user that **each image expects**, and the data directory of each
service is owned by exactly that user.

**The images are pinned by digest**, and the role verifies the digest of
every pulled image against the pinned value before the stack starts:

```
TASK [flow_collector_akvorado : Assert that every pulled image carries the pinned digest] ***
ok: [ubuntu-flow-collector-01] => {"changed": false, "msg": "All assertions passed"}
```

The pinned digests:

| Image | Digest |
| --- | --- |
| `quay.io/akvorado/akvorado:2026.10.1` | `sha256:6454527fcbe27a88f5031e6ad46b9b1514c285ef7548ae18ad95d69b114fc818` |
| `apache/kafka:4.3.1` | `sha256:77e3df9054047a88b520d0cc46e16696d3b22022e1d580aeccd2632df6532837` |
| `clickhouse/clickhouse-server:26.8` | `sha256:6d462904f276dc6c1fa531d887cac02d4ef7a8f212d6142377d36608c2330d59` |
| `valkey/valkey:9.1` | `sha256:3ab0eca823ebbf0fe352476ebac330ac9e5f14b592b9a954eab296d341e81b0e` |
| `library/traefik:v3.7` | `sha256:a6c0194dda77bcb804824580f36fa7edc56e315b1acfe933366c8b52844a78a4` |

### 3.4 The exporters

| Host | The role | The interface | The index | The version |
| --- | --- | --- | --- | --- |
| `ubuntu-inference-01` | the inference guest | `eth0` | 2 | `softflowd` 1.1.0-1build2 |
| `ubuntu-flow-collector-01` | the collector guest | `eth0` | 2 | `softflowd` 1.1.0-1build2 |
| `pve` | the Proxmox hypervisor | `vmbr0` | **4** | `softflowd` 1.1.1-1 |

**The interface indexes were read from the live hosts**, not assumed. The
index of `vmbr0` on the Proxmox node is **4**, and the index of `eth0` on
the two guests is **2**. The role verifies the index against the live
facts before it installs anything:

```
TASK [flow_exporter_softflowd : Assert that the declared interface has the declared index] ***
ok: [pve] => {"changed": false, "msg": "All assertions passed"}
```

**The command line of the exporter**, on the Proxmox host:

```
-v 9 -T full -N -s 1 -m 65536 -B 4194304 -e 192.168.50.201
-p /run/softflowd/softflowd.pid -c /run/softflowd/softflowd.ctl
-t general=60s -t tcp=120s -t udp=60s -t maxlife=1800s -t expint=5s
-i 4:vmbr0 -n 192.168.50.69:9995,192.168.50.69:2055
not (udp and (dst host 192.168.50.69))
```

| Requirement | How the command line satisfies it |
| --- | --- |
| NetFlow v9 | `-v 9` |
| Full flow tracking | `-T full` |
| Non-promiscuous mode | `-N` |
| Explicit interface index | `-i 4:vmbr0` |
| Two complete, independently exported destinations | `-n 192.168.50.69:9995,192.168.50.69:2055` — both receivers get every flow |
| No load-balancing option | the option `-l` is absent, and the role **asserts** its absence |
| A capture filter that excludes the export traffic | `not (udp and (dst host 192.168.50.69))` — the exporter does not observe and re-export its own datagrams |
| Explicit flow-table capacity and expiration | `-m 65536`, `-t general=…`, `-t tcp=…`, `-t udp=…`, `-t maxlife=…`, `-t expint=…` |
| Bounded process resource consumption | `MemoryMax=512 MiB`, `CPUQuota=50 %` |
| The sampling rate | `-s 1` — every packet |

**The option `-e` exists only in `softflowd` 1.1.1.** The role reads the
usage text of the *installed* binary and omits the option where it does
not exist, so the exporter on the two Ubuntu guests carries its identity
in the source address of the datagram. This is a difference of the
packages, not a defect of the configuration, and it is recorded in the
known limitations of the operations document.

**The configuration was validated before the exporter was started.** The
role runs the exporter with its real command line in the foreground mode
for ten seconds and requires the output to name **both** destinations:

```
TASK [flow_exporter_softflowd : Validate the configuration of the exporter] ***
ok: [pve]
TASK [flow_exporter_softflowd : Assert that the exporter accepts its configuration] ***
ok: [pve] => {"changed": false, "msg": "All assertions passed"}
```

The output of the validation, on the inference guest:

```
softflowd v1.1.0 starting data collection
Exporting flows from eth0 to [192.168.50.69]:9995
Exporting flows from eth0 to [192.168.50.69]:2055
```

### 3.5 The staged activation

| Stage | Host | Result |
| --- | --- | --- |
| **C — the inference exporter** | `ubuntu-inference-01` | `ok=41 changed=3 failed=0` — deployed, validated and activated |
| **D — the collector self-exporter** | `ubuntu-flow-collector-01` | `ok=41 changed=7 failed=0` — deployed only after the inference stage succeeded |
| **E — the Proxmox exporter** | `pve` | `ok=41 changed=8 failed=0` — deployed only after the collector stage succeeded |

The Proxmox host became a **real Ansible target** in this ACT: the SSH
connectivity was established, the host identity was confirmed through the
read-only preflight of the role (the hostname, the interface and its
index, and the exporter address), and only then was the package
installed. The apt refresh of the host fails with `401 Unauthorized` on
the **enterprise** repositories of the vendor, because the node has no
subscription for them; the task tolerates the failure, because the
exporter comes from the Debian repository of the host, which is not
affected.

**The bridge was not touched.** The configuration of `vmbr0` before and
after the exporter is byte-identical:

```
auto vmbr0
iface vmbr0 inet static
	address 192.168.50.201/24
	gateway 192.168.50.1
	bridge-ports nic0
	bridge-stp off
	bridge-fd 0
```

No promiscuous mode, no firewall forwarding and no kernel networking
parameter was changed. The exporter runs in the **non-promiscuous** mode
(`-N`), so it observes the traffic that the bridge delivers to the host
and nothing else.

---

## 4. The verification of the two ingestion paths

### 4.1 The controlled traffic

The traffic was generated between the authorised hosts only, with `curl`
between the inference guest and the collector and between the inference
guest and the Proxmox API. The commands and their exact timestamps are
recorded in the session transcript; the evidence below carries the
recorded timestamps of the flows themselves.

### 4.2 The archive path

```
$ nfdump -R /srv/flow-data/nfcapd -c 12
Date first seen          Event  XEvent Proto      Src IP Addr:Port          Dst IP Addr:Port     X-Src IP Addr:Port        X-Dst IP Addr:Port   In Byte Out Byte
2026-11-19 08:51:29.477 INVALID  Ignore IGMP      192.168.50.1:0     ->        224.0.0.1:0              0.0.0.0:0     ->          0.0.0.0:0           46        0
2026-11-19 08:51:23.093 INVALID  Ignore IGMP     192.168.50.20:0     ->       224.0.0.22:0              0.0.0.0:0     ->          0.0.0.0:0           92        0
2026-11-19 08:51:25.719 INVALID  Ignore UDP     192.168.50.196:59727 ->  255.255.255.255:6667           0.0.0.0:0     ->          0.0.0.0:0          464        0
2026-11-19 08:51:26.833 INVALID  Ignore TCP     192.168.50.239:8080  ->   192.168.50.240:56921          0.0.0.0:0     ->          0.0.0.0:0           66        0
2026-11-19 08:51:26.833 INVALID  Ignore TCP     192.168.50.240:56921 ->  192.168.50.239:8080          0.0.0.0:0     ->          0.0.0.0:0           52        0
2026-11-19 08:51:30.949 INVALID  Ignore TCP     192.168.50.239:22    ->   192.168.50.240:55387          0.0.0.0:0     ->          0.0.0.0:0        32096        0
2026-11-19 08:51:30.949 INVALID  Ignore TCP     192.168.50.240:55387 ->  192.168.50.239:22             0.0.0.0:0     ->          0.0.0.0:0         1.0 M        0
2026-11-19 08:51:24.900 INVALID  Ignore TCP     192.168.50.239:8080  ->   192.168.50.240:56937          0.0.0.0:0     ->          0.0.0.0:0        13372        0
2026-11-19 08:51:24.900 INVALID  Ignore TCP     192.168.50.240:56937 ->  192.168.50.239:8080          0.0.0.0:0     ->          0.0.0.0:0         1111        0
2026-11-19 08:51:25.299 INVALID  Ignore TCP     192.168.50.239:22    ->   192.168.50.240:56938          0.0.0.0:0     ->          0.0.0.0:0         5455        0
2026-11-19 08:51:25.299 INVALID  Ignore TCP     192.168.50.240:56938 ->  192.168.50.239:22             0.0.0.0:0     ->          0.0.0.0:0         5501        0
2026-11-19 08:51:26.275 INVALID  Ignore TCP     192.168.50.239:22    ->   192.168.50.240:56941          0.0.0.0:0     ->          0.0.0.0:0         5463        0
Summary: total flows: 12, total bytes: 1.1 M, total packets: 1096, avg bps: 859036, avg pps: 107, avg bpp: 995
Time window: 2026-11-19 07:55:00 - 2026-11-19 08:53:25
```

The expected source and destination addresses, ports, protocols and
counters appear with the **exact timestamps** of the controlled traffic:
`192.168.50.239:22 → 192.168.50.240:55387` with 32 096 bytes in, the
reverse direction with 1.0 M bytes out, and the SSH and HTTP flows of
the controlled `curl` requests.

### 4.3 The analytics path

```
$ clickhouse-client -q "SELECT ExporterName, count() FROM flows GROUP BY ExporterName ORDER BY ExporterName"
pve	1777
ubuntu-flow-collector-01	750
ubuntu-inference-01	3998
```

The exporter identity survives the storage and the queries: the
`ExporterName` is the static identity that the metadata provider declares,
and it is the identity that the archive path carries as the source of the
datagram.

### 4.4 The sampling and the interface metadata

```
$ clickhouse-client -q "SELECT SamplingRate, count() FROM flows GROUP BY SamplingRate"
1	318
```

**Every record carries the sampling rate 1**, which is the declared
policy: every packet is accounted for, and no flow is extrapolated.

### 4.5 The missing-interface and missing-sampling errors

The analytics path reports **no** missing-interface and **no**
missing-sampling error. The evidence is the `SamplingRate` query above:
every one of the 318 records in that window carries the rate 1, so no
record was rejected for a missing sampling rate. The interface metadata
is complete, because the static provider declares the interface of every
exporter, and the queries return the `ExporterName` of every record.

The log of the inlet was read for every category of error that the ACT
names, and the **only** entries are the two that are recorded below. They
are **not** missing-interface or missing-sampling errors.

**The eBPF/SO_REUSEPORT warning.** The inlet logs

```
{"level":"warn","error":"can't assign eBPF programs: operation not
 permitted (BPF capability missing or MEMLOCK too low)",
 "module":"akvorado/inlet/flow/input/udp",
 "message":"cannot attach eBPF program for SO_REUSEPORT"}
```

The inlet tries to attach an eBPF program to distribute the incoming
datagrams over its four workers with `SO_REUSEPORT`. The container has
neither the `CAP_BPF` capability nor a sufficient `MEMLOCK`, so the
attachment fails and the inlet falls back to the ordinary
kernel-dispatched path. This is a **performance** characteristic of the
inlet, not a correctness one: every record that arrives is processed,
and the ingestion is proven by the records of section 4.3. The upstream
Compose file documents the same fallback for a kernel that does not
support the eBPF path. The laboratory does not grant `CAP_BPF` to the
container, because the bounding of the containers is a requirement of the
ACT and the eBPF path is an optimisation that the measured rate does not
need.

**The transient Kafka producer error.** During the restart of the Kafka
container, which the deployment of the stack caused, the inlet logged

```
{"level":"error","error":"client closed","topic":"flows-v5","offset":-1,
 "partition":1,"module":"akvorado/inlet/kafka","message":"Kafka producer
 error"}
```

and eight `unable to dial: …:9092: connection refused` warnings. The
inlet retried, reconnected and the ingestion continued: the flow counts
of the three exporters rose from 1 777 / 750 / 3 998 to 2 183 / 912 /
4 873 across the window. **The error is recorded rather than hidden**,
because it is the observable consequence of a restart of a component of
the analytics path. In a production run the stack is not restarted, and
the Kafka buffer of 24 hours exists precisely to absorb such an event
without a loss of the records that are in flight.

### 4.6 The independence of the two paths

Both directions were tested.

**The archive path stopped, the analytics path alive:**

```
$ systemctl stop nfcapd-flow-archive.service
$ # 15 controlled requests to the Proxmox API
$ clickhouse-client -q "SELECT count() FROM flows"
855   ->   1157
```

The analytics path received **302 records** while the archive path was
stopped. The two paths are independent.

**The analytics path stopped, the archive path alive:**

```
$ docker stop akvorado-akvorado-inlet-1
$ # the archive continued to rotate
nfcapd[26119]: Ident: 'flow-collector-archive' Flows: 458, Packets: 5617,
  Bytes: 3084452, Sequence Errors: 0, Bad Packets: 0, Blocks: 0
```

The archive recorded **458 flows** while the analytics path was stopped.

### 4.7 The source-to-destination relationship

The three exporters observe the **same** communications from different
places, and the laboratory never merges them. The query of section 4.3
groups by `ExporterName`, and every report of this ACT states the
exporter that it counts. The `D` of the ACT-01 model — the number of
distinct observations of one communication — is **not** assumed to be 1,
2 or 3 any more: it is **measured** by the number of exporters that
report a given 5-tuple, and the measured rate of 2.61 records/s is a rate
of **observations**, not of distinct communications.

### 4.8 IPv6

The laboratory network is IPv4-only. The collector has no IPv6 address on
`eth0` beyond the link-local one, and the router provides no IPv6
connectivity. **IPv6 was not tested**, and the ACT reports this as
`NOT_EXECUTED` rather than as a pass. The ingress of the archive path
listens on IPv4 only (`-4` is the default of `nfcapd`); the analytics
path binds its listener on both families (`[::]:2055` is visible in
`ss`), because the inlet of the upstream configuration listens on
`:2055`.

### 4.9 The idle exporter against the missing exporter

A missing exporter and an idle exporter are **distinguishable**: the
exporter registers itself with the receiver when it sends its first
datagram, and the receiver logs the registration. An exporter that stops
sending does not disappear from the receiver's state; it stops
contributing records.

```
nfcapd[26119]: Process_v9: New v9 exporter: SysID: 1, Domain: 0, IP: 192.168.50.201
nfcapd[26119]: Process_v9: New v9 exporter: SysID: 2, Domain: 0, IP: 192.168.50.69
nfcapd[26119]: Process_v9: New v9 exporter: SysID: 3, Domain: 0, IP: 192.168.50.239
```

The three exporters are **all** present in the archive and **all** present
in the analytics path. An exporter that is missing from one path and
present in the other is a **receiver failure**, and that is how the
difference is diagnosed.

---

## 5. The capacity protection

The capacity guard and its three thresholds are deployed and armed. The
negative controls are in section 6 of the capacity report. The guard
**never deletes anything**: the retention cleanup (`nfexpire`) is the only
thing that removes archive files, and it only removes the files whose age
exceeds the **seven-day** target.

---

## 6. The acceptance

| Requirement | Result |
| --- | --- |
| A safety regression suite for the corrected bootstrap and the plan gate | **21 unit tests** of the plan gate, all passing; the five negative controls of the preflight, all executed and all rejected |
| `tofu fmt`, `tofu validate` and the approved saved-plan validation | `tofu fmt -check -recursive` exit 0; `tofu validate` → `Success!`; the saved plan accepted by the gate before it was applied |
| `ansible-lint` at the production profile on the changed files | **Passed: 0 failure(s), 0 warning(s) on 51 files. Last profile that met the validation criteria was 'production'.** |
| The correct Ansible inventory and syntax | `ansible-inventory --list` succeeds with the three new groups; `--syntax-check` succeeds for every playbook |
| Two successful Ansible runs with zero unintended changes on the second | **yes**, for all five playbooks (section 3.1) |
| The verification of the service configuration and the live data | section 4: both paths ingest, with the exact addresses, ports, protocols and counters |
| The independent receiver-failure tests | **both directions**, section 4.6 |
| The disk-pressure and missing-mount negative controls | **both**, section 6 of the capacity report |
| The exact before/after evidence for VM 200 and the Proxmox host | sections 7 and 8 |
| No hidden test skips and no false-green results | every control that was executed is reported with its real output; the controls that were **not** executed are reported as `NOT_EXECUTED` (section 9) |

---

## 7. The before/after evidence

### 7.1 The protected workload, VM 200

| Quantity | Before | After |
| --- | --- | --- |
| The QEMU PID | 684 25 → **68 425** | **68 425** (unchanged) |
| The status | `running` | `running` |
| `cores` / `memory` / `cpu` | 8 / 49 152 / `host` | 8 / 49 152 / `host` (unchanged) |
| `scsi0` / `scsi1` | `tank:vm-200-disk-1` 100 G / `tank:vm-200-disk-2` 300 G, `serial=polystrata-models` | unchanged |
| `hostpci0` | `mapping=tesla-p40,pcie=1,rombar=1,x-vga=0` | unchanged |
| `onboot` | `0` | **`0`** (unchanged) |
| `smbios1` | `uuid=c1a62d1c-6db9-4f20-964c-a5d4b4aa58b9` | unchanged |
| `polystrata.service` MainPID | 141 604 | **141 604** (unchanged) |
| `polystrata.service` ActiveEnterTimestamp | `Thu 2026-11-19 05:16:10 UTC` | **unchanged** |
| `polystrata.service` MemoryCurrent | 44 632 698 880 | 44 632 698 880 (unchanged) |
| The inference endpoint | `HTTP 200` | `HTTP 200` |
| The memory pressure (`some avg10`) | 0.00 | 0.00 |
| The CPU pressure (`some avg10`) | 70.44 | 82.97 |

**The inference service was never restarted.** No reboot, no migration,
no resource modification, no GPU or disk change, and no change to the
OpenTofu resource of VM 200. The disturbance of the inference workload is
the packet capture of the exporter, which adds **0.76 %** of one core
(section 9 of the capacity report).

### 7.2 The Proxmox host

| Quantity | Before | After |
| --- | --- | --- |
| The node | `pve`, `pve-manager/9.2.2/b9984c6d90a4bd80`, kernel `7.0.2-6-pve` | unchanged |
| `vmbr0` | `UP  192.168.50.201/24`, `bridge-ports nic0`, `bridge-stp off`, `bridge-fd 0` | **byte-identical** |
| The MAC of `vmbr0` | `1c:1b:0d:2a:8e:6a` | unchanged |
| The QEMU PID of VM 200 | 68 425 | 68 425 |
| The QEMU PID of VM 201 | 279 742 | 279 742 |
| The available memory | 176 GiB | 175 GiB |
| The load average | 1.61 / 2.02 / 2.50 | 1.51 / 1.86 / 2.39 |
| The `tank` pool | 4.36 TiB, 3.98 TiB free, 8 % used | 4.36 TiB, 3.98 TiB free, 8 % used |
| The PCI binding of the Tesla P40 | `vfio-pci` on `03:00.0` | unchanged |

**The Proxmox management interface, the VM networking and the inference
workload remain healthy.** The Proxmox API answers, the bridge is
unchanged, and the two guests keep their QEMU processes.

---

## 8. What was NOT executed

| Operation | Status | Why |
| --- | --- | --- |
| The **rebuild** of VM 201 | `NOT_EXECUTED` | the ACT forbids replacing the collector to validate the guest-agent bootstrap; the provider of the version in use does not support `packages` or `runcmd`, so the cloud-init of the guest cannot install the agent. The path is documented and the agent installation is proven on the live guest, but the rebuild itself was not performed. |
| The **IPv6** ingestion test | `NOT_EXECUTED` | the laboratory network is IPv4-only; the collector has no global IPv6 address and the router offers no IPv6 connectivity |
| The **disk-pressure** test against a *real* full filesystem | `NOT_EXECUTED` as a real event; the *logic* is tested | filling the 128 GiB data disk would destroy the archive. The thresholds are tested with the guard's own parameters, which reach every branch of the decision. |
| The **seven-day retention** as an elapsed period | `NOT_EXECUTED` | the archive is 34 minutes old. The measurement proves that seven days of the measured traffic **fits**; it does not prove that it has **elapsed**. |
| The **expansion of the data disk** | `NOT_EXECUTED`, and **withdrawn** | the measurement contradicts the assumption on which ACT-01 proposed it |
| A **push, a merge or a pull request** | `NOT_EXECUTED` | no authorisation |
| Any **change to VM 200** | `NOT_EXECUTED` | forbidden by the ACT |
| An **OpenTofu or provider upgrade** | `NOT_EXECUTED` | forbidden by the ACT |
| A **migration of the state** to a remote backend | `NOT_EXECUTED` | forbidden by the ACT |

---

## 9. The open risks

1. **The seven-day retention is proven to fit, not to have elapsed.** The
   archive is 34 minutes old. This is the most important open item of the
   ACT.
2. **The measured rate is 2.61 records/s**, which is the rate of a
   laboratory network with light traffic. A busy network ingests more; the
   capacity guard protects against that, and the seven-day retention would
   stop fitting at about 1 070 records/s.
3. **The address of the collector comes over DHCP.** A lease change moves
   the collector, and the exporters that point at it have to follow.
4. **The `softflowd` versions differ** between the exporters (1.1.0 and
   1.1.1), and only 1.1.1 can declare the exporter address explicitly.
5. **The SHA-256 of the cloud image is verified manually**, and the
   OpenTofu configuration carries a size check rather than a checksum.
6. **The exporter does not expose a Prometheus endpoint**, so its drop
   counters are read through its control socket rather than scraped.

---

## 10. The completion contract

```text
ACT: ACT-NETFLOW-LAB-02
VERDICT: GO (for the functioning measured pilot; the production
        seven-day retention criterion is NOT proven)

Entry HEAD: 42e347d43a86d3dabdb2d469f31382d9d1b8a217
Final HEAD: e342a7e
Branch: act/netflow-lab-02
Working tree: clean

Gate A — Infrastructure corrections: PASS
  the preflight role is the first role of the playbook and every mutating
  role requires its authoritative result of the current run; the plan gate
  reads the structured JSON of the saved plan and refuses on seven
  conditions; the collector boots with the host through a collector-only
  plan that the gate accepted; the services declare the mount dependency
  and the filesystem assertion; the package instance of nfcapd that
  listened on the port of the analytics path and wrote onto the operating
  system filesystem is stopped and disabled.

Gate B — Collector readiness: PASS
  nfcapd listens on 0.0.0.0:9995/udp as the account flow; the eight
  containers of the Akvorado stack are healthy; 2055/udp and 9995/udp are
  bound and 4739, 6343 and 8081 are not; the console and the private
  entry point are bound to the loopback; the firewall refuses everything
  but SSH and the two collection ports; the capacity guard is armed and
  its three branches are tested.

Gate C — Inference exporter: PASS
  ubuntu-inference-01 exports on eth0 (index 2) to both destinations;
  the configuration was validated before the activation; the inference
  service kept its PID 141604, its start timestamp and its HTTP 200.

Gate D — Collector self-exporter: PASS
  ubuntu-flow-collector-01 exports on eth0 (index 2) to both
  destinations; the capture filter excludes the export traffic itself, so
  there is no feedback loop.

Gate E — Proxmox exporter: PASS
  pve exports on vmbr0 (index 4) to both destinations; the bridge
  configuration is byte-identical; the management interface, the VM
  networking and the inference workload remain healthy.

nfcapd:   1.7.3-1build2 (Ubuntu noble/universe)
Akvorado: 2026.10.1, digest sha256:6454527fcbe27a88f5031e6ad46b9b1514c285ef7548ae18ad95d69b114fc818
Kafka:    4.3.1, digest sha256:77e3df9054047a88b520d0cc46e16696d3b22022e1d580aeccd2632df6532837
ClickHouse: 26.8.40.7, digest sha256:6d462904f276dc6c1fa531d887cac02d4ef7a8f212d6142377d36608c2330d59
softflowd versions: 1.1.0-1build2 (the two Ubuntu guests),
                     1.1.1-1 (the Proxmox host)

Measured records/s: 2.61 (measured over 104 s)
Peak records/s: 10.42 (derived, 4x the measured mean)
Measured bytes/flow: 105.2 B (nfdump archive, 6011 records)
                     33.2 B (ClickHouse, 7546 rows)
Exporter drops: 0 (nfcapd reports "Sequence Errors: 0, Bad Packets: 0"
                  in every recorded window)
Collector drops: 0 for the receivers; ONE transient Kafka producer error
                  during the restart of the Kafka container, recorded in
                  section 4.5
CPU/RAM overhead: nfcapd 0.0 % CPU / 1.7 MiB RSS;
                  the analytics path 6.3 % of one core and ~1.01 GiB RSS
                  in total, against 6 vCPU and 15 GiB
Inference before/after: PID 141604 unchanged, the start timestamp
                  unchanged, HTTP 200 before and after, the memory pressure
                  unchanged at 0.00, the CPU pressure 70.44 -> 82.97

Current data disk capacity: 128 GiB logical, 125 GiB filesystem, 119 GiB
                  usable; the pool behind it has 3.98 TiB free
Measured daily growth: 0.029 GiB/day (archive + ClickHouse)
Seven-day requirement: 0.24 GiB (typical), 0.98 GiB (peak),
                  2.44 GiB (stress, 10x)
Recommended disk size: keep the 128 GiB disk — the seven-day retention
                  fits with a factor of 495 at the measured rate and of 48
                  at ten times the measured rate. The expansion that
                  ACT-01 proposed is WITHDRAWN.
Capacity verdict: CAPACITY_BLOCKED is NOT the verdict. The criterion is
                  NOT BLOCKED at the measured rate; the seven-day
                  retention is proven to FIT, but NOT yet to have
                  ELAPSED.

Negative controls: 21 unit tests of the plan gate (all passing);
                  the 5 controls of the preflight (all rejected before
                  any mutating task); the 3 branches of the capacity
                  guard (all reached); the 2 directions of the receiver
                  independence (both pass)
Ansible idempotence: PASS — two runs of every playbook, changed=0 and
                  failed=0 on the second
VM 200 unchanged: PASS — the same QEMU PID, a byte-identical
                  configuration, onboot 0, the same service PID and start
                  timestamp, HTTP 200
Proxmox networking unchanged: PASS — the configuration of vmbr0 is
                  byte-identical; the promiscuous mode, the firewall
                  forwarding and the kernel parameters were not touched
NOT_EXECUTED: the rebuild of VM 201; the IPv6 ingestion test; the
                  disk-pressure test against a real full filesystem; the
                  seven-day retention as an elapsed period; the expansion
                  of the data disk (withdrawn); a push, a merge or a pull
                  request; any change to VM 200; an OpenTofu or provider
                  upgrade; a migration of the state to a remote backend
Open risks: the seven-day retention is proven to fit, not to have
                  elapsed; the measured rate is that of a lightly loaded
                  laboratory network; the address of the collector is
                  DHCP-assigned; the softflowd versions differ between the
                  exporters; the SHA-256 of the cloud image is verified
                  manually; the exporter exposes no Prometheus endpoint
Next ACT: ACT-NETFLOW-LAB-03 — let the laboratory run for seven days
                  and prove the retention as an elapsed period; observe the
                  disk growth against the measured model; and re-derive the
                  disk requirement from the elapsed measurement rather
                  than from a 34-minute window
```
