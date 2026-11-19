# ACT-NETFLOW-LAB-01 — Execution report

**ACT:** ACT-NETFLOW-LAB-01
**Verdict:** `GO`
**Date:** 2026-11-19
**Branch:** `act/netflow-lab-01`
**Base:** `55f97c22551a63ff8cf7f8d05b9bde3710303ca1` (`main`)

This report records the commands that were run, what they returned, and
the identities of the infrastructure that was touched. The capacity
audit and the storage model are in
[the capacity report](netflow-lab-01-capacity-audit.md); the design is in
[the architecture document](netflow-lab-01-architecture.md).

---

## 1. The entry contract

| Item | Value |
| --- | --- |
| Repository root | `/Volumes/UserData/Users/chistyakov/Projects/SPbNIX/not-so-awesome-argocd-infra` |
| Branch at entry | `main` |
| HEAD at entry | `55f97c2` (`fix(polystrata): restart the service on any change of the run configuration`) |
| Remotes | `origin git@gitlab.com:alexclear/not-so-awesome-argocd-infra.git` |
| Working tree at entry | clean (`nothing to commit, working tree clean`) |
| Stashes | none |
| Other worktrees | `/private/tmp/act-pve-qwen38-ctx128k-01` (`act/pve-qwen38-context128k-01`), `/private/tmp/act-pve-qwen38-q2-01` (`act/pve-qwen38-q2-01`), `…/worktree-pool/…/dazzling-college` (detached at `353ccae`) |

The branch `act/netflow-lab-01` was created from `main` at `55f97c2`.
No other worktree was checked out, switched or modified, and no commit,
stash or credential was altered.

### 1.1 The existing OpenTofu project

| Item | Value |
| --- | --- |
| Project directory | `pve-opentofu-ubuntu/` |
| Provider | `bpg/proxmox`, pinned to `= 0.121.0` in `main.tf` |
| Lockfile | `.terraform.lock.hcl`, committed, unchanged |
| Backend | **local** state, `terraform.tfstate`, no `backend` block |
| State lineage | `d6ec8370-7483-cd33-b0d4-724e073d353a` — **unchanged** after the apply |
| Managed resources before | `proxmox_download_file.ubuntu_noble`, `proxmox_hardware_mapping_pci.tesla_p40`, `proxmox_virtual_environment_vm.inference` |
| Cloud-image source | `proxmox_download_file.ubuntu_noble`, `local` datastore, `import` content |
| Network convention | `network_bridge = "vmbr0"`, `network_device { model = "virtio" }` |
| Address convention | `ip_config { ipv4 { address = "dhcp" } }` |
| SSH key convention | `var.ssh_public_key_path`, the existing `~/.ssh/id_ed25519.pub` |

### 1.2 The baseline, verified against the live infrastructure

| Item | Baseline | Verified | Verdict |
| --- | --- | --- | --- |
| Proxmox node | `pve` | `pve`, `pve-manager/9.2.2/b9984c6d90a4bd80`, kernel `7.0.2-6-pve` | matches |
| Endpoint | `192.168.50.201:8006` | reachable, `GET /api2/json/version` → `{"version":"9.2.2"}` | matches |
| Inference VM | 200 `ubuntu-inference-01` | `qm list` → 200 `ubuntu-inference-01` running | matches |
| Inference address | `192.168.50.239` | `eth0` of VM 200, `192.168.50.239/24` | matches |
| Bridge | `vmbr0` | `vmbr0 UP 192.168.50.201/24` | matches |
| Provider version | `0.121.0` | lockfile and `required_providers` | matches |
| Storage pools | `rpool`, `tank` | `rpool` 78.5 G, `tank` 4.36 T | matches |
| Collector image | Ubuntu Server 24.04 LTS | `local:import/ubuntu-24.04-server-cloudimg-amd64.qcow2`, SHA-256 verified against Canonical | matches |

**One deviation was found and is recorded:** the baseline named `rpool`
and `tank` as the storage pools, and both exist. The audit additionally
found the `local` datastore (a `dir` datastore on `rpool/var-lib-vz`),
which is the one that carries the `import` content type and therefore
holds the cloud image. The `local-lvm` datastore that ACT-NETFLOW-LAB-01
warns about **does not exist** on this node, and is not referenced
anywhere in the configuration.

### 1.3 The credentials

The API token of the existing `opentofu@pve` identity was reused. It was
read from the Proxmox host into a shell variable over the root SSH
channel and passed to OpenTofu through the environment; it was never
printed, never written into a repository file and never committed. A
temporary file outside the repository held it with mode `0600` during
the session.

No new credential was created. No key was generated. The existing

---

## 2. The read-only capacity audit

The full result is in [the capacity report](netflow-lab-01-capacity-audit.md).
The commands that were run on the node `pve` as root:

```sh
pveversion
lscpu
free -h
vmstat 1 10
pvesm status
zpool list -o name,size,alloc,free,capacity,dedup
zfs list -o name,used,avail,refer,usedbyrefreservation
zfs list -t volume -o name,volsize,used,usedbyrefreservation,reservation -r tank
qm list
pct list
qm status 200
qm config 200
cat /etc/pve/storage.cfg
ip -br addr show vmbr0
ip route
ip neigh show dev vmbr0
cat /proc/pressure/memory
pvesh get /cluster/nextid
qm agent 200 ping
```

**No Proxmox package, firewall setting, interface, service or kernel
parameter was changed by the audit.** Every command above is a read.

### 2.1 The key numbers

| Quantity | Value |
| --- | --- |
| Host CPU | 2 × Intel Xeon E5-2696 v4, 22 cores each, **88 logical CPUs** |
| Host AVX2 | **present on all 88 cores** |
| Host RAM | 251 GiB total, **183 GiB available**, no swap |
| Host memory PSI | `some` and `full` all `0.00` — no sustained pressure |
| Host load | 1.62 / 2.07 / 2.34 against 88 CPUs; `vmstat` shows 99 % idle, `wa 0` |
| `tank` | 4.36 TiB, 376 GiB allocated, **3.99 TiB free** (8 % used) |
| `rpool` | 78.5 G, 2.83 G allocated, 75.7 G free (3 % used) |
| `local` | 73.8 GiB, 591 MiB used (0.78 %), carries `import` |
| `local-zfs` | 73.2 GiB, essentially empty |
| Scheduled high-I/O activity | none: `/etc/pve/jobs.cfg` does not exist |

### 2.2 The protection of the inference workload

VM 200 was recorded before anything changed and re-read after the apply.
The full table is in section 2 of the capacity report. The decisive
facts:

* VM 200 was `running` before and after, with the **same QEMU PID 68425**.
* Its configuration is byte-identical: 8 cores, `cpu: host`, 49152 MiB,
  `scsi0` 100 GB, `scsi1` 300 GB with `serial=polystrata-models`,
  `hostpci0: mapping=tesla-p40`.
* `polystrata.service` was `active` with **MainPID 141604** and
  `ActiveEnterTimestamp=Thu 2026-11-19 05:16:10 UTC` **before** the
  audit, and carries the **same** PID and the **same** timestamp

---

## 3. The storage model

The full model, with the three scenarios and the explicit assumptions, is
in section 3 of the capacity report. The summary:

```
weekly_flow_records = F * 86400 * 7
weekly_archive_bytes   = weekly_flow_records * B_nfdump
weekly_clickhouse_bytes = weekly_flow_records * B_clickhouse
required_data_capacity = weekly_archive_bytes + weekly_clickhouse_bytes + B_kafka + H
```

| Scenario | `F` | `B_nfdump` | `B_clickhouse` | `B_kafka` | `H` | Required |
| --- | --- | --- | --- | --- | --- | --- |
| low | 500 | 120 B | 400 B | 4 GiB | 30.8 GiB | **184.7 GiB** |
| expected | 2,000 | 180 B | 700 B | 8 GiB | 204.4 GiB | **1,226.4 GiB** |
| high | 8,000 | 260 B | 1,100 B | 16 GiB | 1,257.8 GiB | **7,546.6 GiB** |

**Every one of these numbers is an assumption.** `F` is a planning
figure, because no flow has been ingested. The bytes-per-flow figures
are planning figures taken from the characteristics of the two stores.
The double-counting factor `D` (1, 2 and 3 respectively) is declared
per scenario, because two hosts that observe the same communication
produce distinct flow observations.

**The model does not fit, and the ACT does not hide it.** A 128 GiB data
disk does not hold seven days in any of the three scenarios. The
consequence is reported rather than absorbed:

* The **seven-day retention requirement is not reduced**. It stays a
  requirement of the laboratory.
* The disk is sized for the *infrastructure* of the laboratory, and the
  archive over the days that fit.
* The archive growth rate is the number that has to be replaced by a
  measurement: 4.9 GiB/day (low), 29.7 GiB/day (expected), 171.5 GiB/day
  (high). At the *expected* rate the disk fills in about four days,
  before the seven-day window closes.
* The remedy is a **disk change** — a larger disk or a second data disk

---

## 5. The OpenTofu implementation

### 5.1 What was added

| Artefact | Purpose |
| --- | --- |
| `pve-opentofu-ubuntu/collector.tf` | the collector VM resource, the cloud-image provenance gate and the outputs |
| `pve-opentofu-ubuntu/variables.tf` | the collector variables (`flow_collector_*`) |
| `pve-opentofu-ubuntu/plan_gate.sh` | the executable gate that refuses a forbidden plan |

The collector is `proxmox_virtual_environment_vm.flow_collector`, a
**separate resource in the same project and the same state file**. It
does not replace the inference VM, does not reference it, and no
attribute of it can change VM 200.

The cloud-image provenance is pinned with a **read-only** data source
(`data.proxmox_file.ubuntu_noble_cloud_image`) and a
`terraform_data` precondition, not with a `checksum` on the shared
download resource. The reason is recorded in `main.tf`: adding
`checksum` to `proxmox_download_file.ubuntu_noble` forces its
replacement, and the replacement cascades into a change of `import_from`
on `proxmox_virtual_environment_vm.inference` — a forbidden
modification of VM 200. This was **observed**, not assumed: the first
plan attempt produced `3 to add, 1 to change, 1 to destroy` with exactly
that cascade, and the plan was stopped.

The integrity of the image was verified out of band:

```
# on the node
sha256sum /var/lib/vz/import/ubuntu-24.04-server-cloudimg-amd64.qcow2
04e8f2461a16a44e78a370284471f29616cdd9baf1893df25807b71f985b6c94

# from Canonical
curl -s https://cloud-images.ubuntu.com/releases/server/24.04/release/SHA256SUMS \
  | grep -E 'server-cloudimg-amd64\.img$'
04e8f2461a16a44e78a370284471f29616cdd9baf1893df25807b71f985b6c94  *ubuntu-24.04-server-cloudimg-amd64.img
```

The digests are identical, and the size matches the `Content-Length`
that Canonical publishes (621 284 352 bytes), which is the value the
precondition checks.

### 5.2 The declared collector

```hcl
resource "proxmox_virtual_environment_vm" "flow_collector" {
  name        = var.flow_collector_vm_name      # ubuntu-flow-collector-01
  vm_id       = var.flow_collector_vm_id         # 201
  node_name   = var.node_name                   # pve
  depends_on  = [terraform_data.flow_collector_cloud_image_provenance]

  started         = true
  stop_on_destroy = true
  on_boot         = false
  machine    = "q35"

### 5.3 The plan gate

```sh
tofu fmt -check -recursive     # exit 0
tofu validate                  # Success! The configuration is valid.
tofu plan -out=<plan> -detailed-exitcode
bash plan_gate.sh <plan> --allow-vm flow_collector
```

`plan_gate.sh` refuses a plan that destroys or replaces a resource, that
modifies `proxmox_virtual_environment_vm.inference`, that modifies a VM
resource outside the allowed set, or whose text contains something that
looks like a credential. It is a separate, executable script rather
than an `if` inside a playbook, so that the decision is reproducible and
can be exercised by the negative controls.

### 5.4 The plan that was applied

The plan that was reviewed and applied:

```
Plan: 2 to add, 0 to change, 0 to destroy.

  # proxmox_virtual_environment_vm.flow_collector will be created
  # terraform_data.flow_collector_cloud_image_provenance will be created
```

The two additions are the collector VM and the provenance gate. **Nothing
is changed and nothing is destroyed.** The plan contained no reference
to VM 200, no replacement and no deletion.

The apply used that exact saved plan file; no implicit re-plan happened
between the review and the apply.

```
Apply complete! Resources: 2 added, 0 changed, 0 destroyed.
```

State after the apply:

| Item | Value |
| --- | --- |
| Resources | `proxmox_download_file.ubuntu_noble`, `proxmox_hardware_mapping_pci.tesla_p40`, `proxmox_virtual_environment_vm.inference`, `proxmox_virtual_environment_vm.flow_collector`, `proxmox_file.ubuntu_noble_cloud_image` (data), `terraform_data.flow_collector_cloud_image_provenance` |
| Lineage | `d6ec8370-7483-cd33-b0d4-724e073d353a` — unchanged |
| State serial | 9 |

A state backup was taken **before** the apply:
`/private/tmp/opentofu-backups/pve-opentofu-ubuntu/terraform.tfstate.20261119T092251.bak`,
mode `0600`, SHA-256 `eb84272d…a60f`, identical to the state file at that
moment.

### 5.5 The live configuration of VM 201

```
acpi: 1
agent: enabled=1,fstrim_cloned_disks=0,type=virtio
bios: ovmf
boot: order=scsi0
ciuser: ubuntu
cores: 6
cpu: host
description: OpenTofu-managed Ubuntu cloud-image VM for the NetFlow laboratory collector

---

## 6. The Ansible bootstrap

### 6.1 The inventory

The existing inventory `ansible/inventory/homelab.ini` was **extended**;
no parallel inventory was created.

```ini
[inference]
ubuntu-inference-01 ansible_host=192.168.50.239 ansible_user=ubuntu

[flow_collectors]
ubuntu-flow-collector-01 ansible_host=192.168.50.69 ansible_user=ubuntu

[flow_exporters]
ubuntu-inference-01
pve
ubuntu-flow-collector-01
```

`ansible-inventory --list` succeeds and reports:

```
inference       -> ['ubuntu-inference-01']
flow_collectors -> ['ubuntu-flow-collector-01']
flow_exporters  -> ['pve', 'ubuntu-flow-collector-01', 'ubuntu-inference-01']
```

The exporter group is a **declaration only**. The proof that no play
mutates an exporter in this ACT:

```sh
$ grep -n 'hosts:' playbooks/*.yml
playbooks/flow_collector.yml:26:  hosts: flow_collectors
playbooks/polystrata.yml:13:  hosts: inference
playbooks/storage.yml:14:  hosts: inference
```

No play targets `flow_exporters`. The group appears only in a comment of
`playbooks/flow_collector.yml`. `softflowd` was not installed anywhere.

### 6.2 The playbook

`ansible/playbooks/flow_collector.yml` runs the two roles in order:

1. `flow_collector_storage` — discovers the data disk by its serial,
   refuses a disk that is not blank and not already managed, creates the
   filesystem **only** on a verified blank disk, and mounts it
   persistently by its **filesystem UUID**.
2. `flow_collector_base` — proves the identity of the guest, installs the
   guest agent and the minimal administration tooling, requires a
   synchronised clock, and creates the directory layout of the future
   stack on the mounted data disk.

The identity gate proves the **machine ID**, not only the hostname:

```yaml
- name: Assert the guest is the collector that OpenTofu provisioned
  ansible.builtin.assert:
    that:
      - ansible_facts.hostname == flow_collector_expected_hostname
      - ansible_facts.machine_id == flow_collector_expected_machine_id

### 6.5 What the playbook does and does not do

| Required by the ACT | Where |
| --- | --- |
| Confirm Ubuntu 24.04 and the VM identity | `flow_collector_base`: the OS assertion and the machine-ID assertion |
| Establish SSH and privilege escalation | the `sudo -n true` assertion; `become: true` with the existing key |
| Install and enable `qemu-guest-agent` | the `qemu-guest-agent` package and the `Start the QEMU guest agent` task |
| Ensure time synchronisation is healthy | `timedatectl show --property=NTPSynchronized` and the assertion on `NTPSynchronized=yes` |
| Configure the persistent data disk and mount | `flow_collector_storage`: ext4 on the verified disk, mounted by UUID |
| Install minimal administration and diagnostic tools | the `flow_collector_base_packages` list: `ca-certificates`, `chrony`, `curl`, `jq`, `nftables`, `qemu-guest-agent`, `rsync`, `iproute2`, `procps`, `ethtool` |
| Create the directories of the archive, Kafka, ClickHouse and Akvorado | `/srv/flow-data/{nfcapd,kafka,clickhouse,akvorado,log}`, owned by `flow:flow`, mode `0750` |
| Verify disk free space and directory ownership | the free-space assertion and the `file` module with `owner`/`group`/`mode` |
| Leave the firewall policy unchanged | no firewall rule is touched; `nftables` is installed as a tool, not configured |

**Not installed, by design:** `softflowd`, `nfdump`/`nfcapd`, Docker,
Kafka, ClickHouse and Akvorado. Those belong to the next stage.

---

## 7. The verification

### 7.1 OpenTofu

| Check | Result |
| --- | --- |
| `tofu fmt -check -recursive` | exit 0 |
| `tofu validate` | `Success! The configuration is valid.` |
| `tofu plan` after the apply | `No changes. Your infrastructure matches the configuration.` |
| VM ID and name | 201 / `ubuntu-flow-collector-01` |
| CPU / RAM | 6 vCPU `host` / 16384 MiB |
| Network | `virtio` on `vmbr0`, DHCP |
| Disks | `scsi0` 32 GB, `scsi1` 128 GB serial `flow-collector-data` |
| Storage | `tank` for the OS disk, the data disk, the EFI disk and the cloud-init drive |
| GPU | none — no `hostpci0` |
| VM 200 | unchanged and running, same PID, same configuration |
| Credentials in the outputs | none: the grep over `tofu output -json` for `token`, `secret`, `password`, `privkey` and `BEGIN` returned **0** matches |

### 7.2 The guest

Every command that the ACT prescribes, run on `192.168.50.69`:

```
$ hostnamectl
 Static hostname: ubuntu-flow-collector-01
       Machine ID: b9f899878d7348528b23eae821685657
Operating System: Ubuntu 24.04.5 LTS
          Kernel: Linux 6.8.0-147-generic
    Architecture: x86-64

$ cat /etc/os-release
PRETTY_NAME="Ubuntu 24.04.5 LTS"
NAME="Ubuntu"
VERSION="24.04.5 LTS (Noble Numbat)"

$ lscpu
CPU(s):                  6
Vendor ID:               GenuineIntel
Model name:              Intel(R) Xeon(R) CPU E5-2696 v4 @ 2.20GHz
Thread(s) per core:      1
Core(s) per socket:      6
Socket(s):               1
Flags: ... avx f16c rdrand ... avx2 ...

### 7.3 Ansible

| Check | Command | Result |
| --- | --- | --- |
| The inventory parses | `ansible-inventory --list` | **succeeds**, three groups |
| The collector answers | `ansible -i inventory/homelab.ini flow_collectors -m ansible.builtin.ping` | **SUCCESS**, `ping: pong` |
| The first run converges | `ansible-playbook playbooks/flow_collector.yml` | `ok=51 changed=5 failed=0` |
| The second run is idempotent | the same playbook again | `ok=50 changed=0 failed=0` |
| No drift in check mode | `ansible-playbook playbooks/flow_collector.yml --check --diff` | `ok=50 changed=0 failed=0` |
| The lint profile | `ansible-lint playbooks/flow_collector.yml roles/flow_collector_base roles/flow_collector_storage` | `Passed: 0 failure(s), 0 warning(s) on 8 files. Last profile that met the validation criteria was 'production'` |
| No exporter is mutated | `grep -rn 'flow_exporters' playbooks/ roles/` | only a comment; no play targets it |

**The check-mode limitation, reported explicitly.** The
`community.general.filesystem` task — the one task that would create the
filesystem — does not execute under `--check`. On the converged system
this is the single skipped task, because the disk is already `managed`
and the formatting condition is false anyway. The consequence is that a
check-mode run **cannot** prove that the formatting task would work on a
*blank* disk: that path is exercised only by the real first run, which
is recorded in the first-run result above. Everything else — the
identity checks, the AVX2 gate, the disk identity, the disk state, the
mount and the capacity — is proven under `--check`, because the read-only
tasks carry `check_mode: false` and run there.

---

## 8. The negative controls

All five negative controls were **executed**, not claimed. Each one
provokes a real failure of a real gate and records the result.

### 8.1 A wrong disk identity prevents the formatting

The control changes the configured serial to one that no disk of the
collector carries:

```yaml
vars:
  flow_collector_storage_disk_serial: not-the-collector-disk
```

**Result — the play fails at the identity gate, before the formatting
task is reached:**

```
TASK [flow_collector_storage : Require exactly one unambiguous data disk] ******
fatal: [ubuntu-flow-collector-01]: FAILED! => {
    "assertion": "flow_collector_storage_identity.ok",
    "evaluated_to": false,
    "msg": "The data disk could not be identified unambiguously. ... Reasons: no disk carries the configured serial. Candidates: []."
}
PLAY RECAP
ubuntu-flow-collector-01   : ok=10   changed=0   failed=1
```

The task list of the run shows that `Create the ext4 filesystem on the
verified blank data disk` was **never reached**.

### 8.2 A previously formatted disk cannot be silently reinitialised

The control keeps the correct serial but declares a filesystem type that
the disk does not hold, so that the disk is classified as *foreign*:

```yaml
vars:
  flow_collector_storage_disk_filesystem: xfs
```

**Result — the play fails at the state gate, before the formatting

### 8.3 A plan touching VM 200 is rejected

Two plans were constructed in an isolated copy of the project that
carries the real state, and both were refused by `plan_gate.sh`.

**Control 3a — a pure in-place change of VM 200** (`memory.dedicated`
49152 → 32768):

```
Plan: 2 to add, 1 to change, 0 to destroy.
  ~ resource "proxmox_virtual_environment_vm" "inference" {
      ~ memory {
          ~ dedicated      = 49152 -> 32768
```

```
$ bash plan_gate.sh forbidden2.tfplan --allow-vm flow_collector
REJECT: the plan modifies proxmox_virtual_environment_vm.inference (the inference VM).
exit 1
```

**Control 3b — a replacement that cascades into VM 200** (a `checksum`
on the shared download resource):

```
Plan: 3 to add, 1 to change, 1 to destroy.
  # proxmox_download_file.ubuntu_noble must be replaced
  ~ resource "proxmox_virtual_environment_vm" "inference" {
      ~ disk {
          ~ import_from = "local:import/ubuntu-24.04-server-cloudimg-amd64.qcow2" -> (known after apply)
```

```
$ bash plan_gate.sh forbidden.tfplan --allow-vm flow_collector
REJECT: the plan destroys 1 resource(s): Plan: 3 to add, 1 to change, 1 to destroy.
exit 1
```

**The positive control passes**, so the gate is not simply refusing
everything:

```
$ bash plan_gate.sh /private/tmp/netflow-collector.tfplan --allow-vm flow_collector
ACCEPT: Plan: 2 to add, 0 to change, 0 to destroy.
exit 0
```

### 8.4 A missing AVX2 prevents the collector from being declared ready

The control replaces the observation of the `Flags:` line with the output
of a CPU that has no AVX2:

**Result — the assertion fails:**

```
TASK [Require AVX2 support in the guest] ***************************************
fatal: [ubuntu-flow-collector-01]: FAILED! => {
    "assertion": "'avx2' in (flow_collector_base_lscpu.stdout_lines | select('match', '^Flags:') | first | default('')).split()",
    "evaluated_to": false,
}
PLAY RECAP
ubuntu-flow-collector-01   : ok=1   changed=0   failed=1
```

### 8.5 Missing or insufficient storage capacity prevents provisioning

The control raises the minimum free space above the capacity that the
data disk actually has:


---

## 9. What was NOT executed

These operations were **not** performed in this ACT, and the laboratory
therefore does not function yet:

| Operation | Status | Why |
| --- | --- | --- |
| Installing `softflowd` on any exporter | `NOT_EXECUTED` | belongs to the next stage; no exporter is mutated in this ACT |
| Installing `nfcapd`/`nfdump` | `NOT_EXECUTED` | belongs to the next stage |
| Installing Kafka, ClickHouse, Akvorado or Docker | `NOT_EXECUTED` | belongs to the next stage |
| Opening `9995/udp` or `2055/udp` | `NOT_EXECUTED` | no receiver exists yet |
| Any packet capture or flow ingestion | `NOT_EXECUTED` | outside the scope of this ACT by design |
| Measuring the actual ingestion rate, the loss and the collector utilisation | `NOT_EXECUTED` | requires the application stack; this is the required calibration step of ACT-02 |
| Changing the firewall policy of the collector | `NOT_EXECUTED` | the ACT leaves the firewall unchanged; the rule change for the receivers needs its own review |
| A second data disk or a larger data disk | `NOT_EXECUTED` | the storage model shows it is needed for the seven-day retention; the change has to be approved on its own |
| Reformatting or re-provisioning the data disk | `NOT_EXECUTED` | the disk is already provisioned and the role refuses to reinitialise it |
| Any change to VM 200 | `NOT_EXECUTED` | forbidden by the ACT |
| Upgrading OpenTofu or the provider | `NOT_EXECUTED` | forbidden by the ACT; OpenTofu 1.11.8 and `bpg/proxmox` 0.121.0 were used as they were |
| Migrating the state to a remote backend | `NOT_EXECUTED` | forbidden by the ACT; the local backend is preserved |
| Pushing, a pull request, or a change to unrelated work | `NOT_EXECUTED` | no authorisation |

---

## 10. The risks and the open items

1. **The seven-day retention does not fit on the provisioned disk.** At
   the expected flow rate the archive grows by 29.7 GiB/day and the
   128 GiB disk fills in about four days. The requirement is not
   reduced; the disk has to grow. **This is the most important open
   item of the ACT.**
2. **The flow rate is an assumption, not a measurement.** The whole
   storage model rests on it. ACT-02 has to measure the throughput, the
   loss and the collector utilisation before any sizing decision is
   final.
3. **The 6 vCPU allocation is provisional.** It was chosen because the
   host is idle, the collector's own CPU demand is unmeasured, and the
   inference VM should keep as much of the host as possible. The
   measurement of ACT-02 decides whether 6 vCPU is enough.
4. **The address of the collector is not stable.** It comes over DHCP,
   like the address of VM 200. A lease change moves the collector, and
   the exporters that point at it have to follow. The inventory and the
   exporter configuration have to be updated together.
5. **`on_boot = false`.** The collector does not start automatically with
   the host, following the convention of VM 200. After a reboot of the
   node, the collector has to be started deliberately.
6. **The guest agent was installed manually during the session.** The
   OpenTofu provider waits for the agent to report the address of the
   guest, and the agent was not yet installed, so the first apply
   stalled on that wait. The Ansible role installs it, but the
   OpenTofu side still depends on it. A rebuilt collector needs the
   agent installed before the provider can read its address.

```yaml
vars:
  flow_collector_min_free_bytes: 214748364800
```

**Result — the capacity gate refuses:**

```
TASK [flow_collector_storage : Require the data filesystem to offer the declared minimum of free space] ***
fatal: [ubuntu-flow-collector-01]: FAILED! => {

---

## 11. The completion contract

```text
ACT: ACT-NETFLOW-LAB-01
VERDICT: GO

Repository: /Volumes/UserData/Users/chistyakov/Projects/SPbNIX/not-so-awesome-argocd-infra
Branch: act/netflow-lab-01
Entry HEAD: 55f97c22551a63ff8cf7f8d05b9bde3710303ca1
Final HEAD: see the commit of this branch
Working tree: clean

Proxmox:
Node: pve (pve-manager/9.2.2/b9984c6d90a4bd80, kernel 7.0.2-6-pve)
VM ID: 201
VM name: ubuntu-flow-collector-01
VM address: 192.168.50.69 (DHCP; MAC BC:24:11:91:C5:8A)
CPU: 6 vCPU, type=host, AVX2 exposed (6 of 6 guest cores)
RAM: 16 GiB (16384 MiB declared; 15 GiB usable in the guest)
OS disk: 32 GiB, scsi0, tank
Data disk: 128 GiB, scsi1, tank, serial=flow-collector-data, ext4, mounted by UUID at /srv/flow-data
Storage: tank (images), local (import, the pinned cloud image)
AVX2: present on all 88 host cores and on all 6 guest cores

Capacity:
Available host RAM: 183 GiB (of 251 GiB), no host memory pressure
Pool free before: tank 3.99 TiB free of 4.36 TiB (8 % used)
Pool projected free after: ≈ 3.83 TiB (≈ 91 % free) after +160 GB of virtual capacity
Flow-rate scenarios: 500 / 2,000 / 8,000 flows per second (ASSUMED, not measured)
Retention feasibility: NOT feasible for 7 days on 128 GiB — 184.7 GiB (low),
  1,226.4 GiB (expected), 7,546.6 GiB (high) are required. The seven-day
  requirement is NOT reduced; a disk change is required and is an open item.

Verification:
OpenTofu validation: tofu fmt -check -recursive exit 0; tofu validate Success;
  tofu plan after the apply reports "No changes."
Plan review: "Plan: 2 to add, 0 to change, 0 to destroy" — no reference to VM 200,
  no replacement, no deletion. Accepted by plan_gate.sh (ACCEPT).
Apply: "Apply complete! Resources: 2 added, 0 changed, 0 destroyed." Lineage unchanged.
Guest readiness: hostnamectl, /etc/os-release, lscpu, /proc/cpuinfo (avx2), lsblk -f,
  findmnt, df -h, free -h, systemctl is-active qemu-guest-agent — all as expected.
  Machine ID b9f899878d7348528b23eae821685657 matches the Proxmox smbios1 uuid.
Ansible first run: ok=51 changed=5 failed=0
Ansible idempotence: second run ok=50 changed=0 failed=0; --check --diff ok=50 changed=0 failed=0
Negative tests: all five executed and all five rejected — wrong disk identity,
  a previously formatted disk, a plan touching VM 200 (in-place and replacement),
  a missing AVX2, and insufficient storage capacity.
VM 200 unchanged: running, same QEMU PID 68425, byte-identical configuration,
  polystrata.service still active with the same MainPID 141604 and the same
  ActiveEnterTimestamp 05:16:10 UTC; the inference endpoint answers HTTP 200.

NOT_EXECUTED:
  softflowd / nfcapd / nfdump / Kafka / ClickHouse / Akvorado / Docker installation
  opening 9995/udp or 2055/udp
  any packet capture or flow ingestion
  the measurement of the throughput, the loss and the collector utilisation
  a firewall rule change on the collector
  a second or larger data disk
  any change to VM 200
  an OpenTofu or provider upgrade
  a migration to a remote state backend
  a push, a pull request, or a change to unrelated work

Risks:
  The seven-day retention does not fit on the provisioned disk (the most
    important open item).
  The flow rate is an assumption, not a measurement.
  The 6 vCPU allocation is provisional and is decided by the ACT-02 measurement.
  The address of the collector comes over DHCP and can move.
  on_boot = false: the collector does not start with the host.
  The QEMU guest agent was installed manually during the session; the OpenTofu
    provider waits for it to read the guest address.

Next ACT: ACT-NETFLOW-LAB-02 — install the collector application stack
  (nfcapd/nfdump on 9995/udp, Akvorado/Kafka/ClickHouse on 2055/udp, and
  softflowd on the three exporters with the static source identity, the static
  exported interface and the declared sampling factor), measure the throughput,
  the loss and the collector utilisation, and re-derive the disk requirement
  from the measurement.
```

    "msg": "The data filesystem offers 127256608768 bytes of free space, while the collector requires at least 214748364800 bytes. ... the collector is not declared ready."
}
PLAY RECAP
ubuntu-flow-collector-01   : ok=24   changed=0   failed=1
```

### 8.6 The summary

| # | Negative control | Gate exercised | Result |
| --- | --- | --- | --- |
| 1 | A wrong disk identity | the disk identity assertion | **REJECTED** — the formatting task was never reached |
| 2 | A previously formatted disk | the blank/managed/foreign state assertion | **REJECTED** — classified `foreign`, the data survived |
| 3 | A plan touching VM 200 | the `plan_gate.sh` script | **REJECTED** — both the in-place change and the replacement |
| 4 | A missing AVX2 | the AVX2 assertion | **REJECTED** — `evaluated_to: false` |
| 5 | Insufficient storage capacity | the free-space assertion | **REJECTED** — the collector is not declared ready |

task is reached:**

```
TASK [flow_collector_storage : Require a blank or already managed data disk] ***
fatal: [ubuntu-flow-collector-01]: FAILED! => {
    "msg": "The data disk /dev/sdb is neither blank nor already managed by this role, so it must not be formatted and must not be reused. Formatting it would destroy existing data. State: foreign. Reasons: the disk carries filesystem signatures: ext4; the disk already carries the UUID 2d07393e-db98-4678-b976-21f76cf28bf4."
}
PLAY RECAP
ubuntu-flow-collector-01   : ok=14   changed=0   failed=1
```

The disk was intact after both controls:

```
$ lsblk -o NAME,SIZE,TYPE,FSTYPE,UUID,SERIAL,MOUNTPOINTS /dev/sdb
NAME  SIZE TYPE FSTYPE UUID                                 SERIAL              MOUNTPOINTS
sdb   128G disk ext4   2d07393e-db98-4678-b976-21f76cf28bf4 flow-collector-data /srv/flow-data
```


$ grep -w avx2 /proc/cpuinfo | head -2
flags : ... avx2 ...
flags : ... avx2 ...

$ lsblk -f
NAME    FSTYPE LABEL           UUID                                 FSAVAIL MOUNTPOINTS
sda
├─sda1  ext4   cloudimg-rootfs 59134bd0-a76f-4ea0-8e4a-770b2e1eafc2   27.7G /
├─sda15 vfat   UEFI            0E9D-3FD8                              98.2M /boot/efi
└─sda16 ext4   BOOT            b4f0deba-ce7d-45dc-9999-0427f2720320  702.4M /boot
sdb     ext4                    2d07393e-db98-4678-b976-21f76cf28bf4  118.5G /srv/flow-data

$ findmnt /srv/flow-data
TARGET         SOURCE   FSTYPE OPTIONS
/srv/flow-data /dev/sdb ext4   rw,relatime

$ df -h /srv/flow-data
Filesystem      Size  Used Avail Use% Mounted on
/dev/sdb        125G   48K  119G   1% /srv/flow-data

$ free -h
               total        used        free      shared  buff/cache   available
Mem:            15Gi       570Mi        14Gi       5.1Mi       1.3Gi        14Gi

$ systemctl is-active qemu-guest-agent
active

$ timedatectl
System clock synchronized: yes
              NTP service: active
```

The expected storage capacity is present (119 GiB free of the 125 GiB
filesystem, which is the 128 GiB disk minus the ext4 metadata), the
network is reachable over SSH, and the clock is synchronised.

```

`flow_collector_expected_machine_id` is `b9f899878d7348528b23eae821685657`,
the SMBIOS UUID that Proxmox assigned to VM 201, so the check proves the
identity of the guest and not merely its name.

### 6.3 The disk formatting gate

The formatting is guarded by four assertions, all of them fail-closed:

1. exactly one disk carries the serial `flow-collector-data`, and it is
   of the declared size (± 5 %);
2. the disk is not the root disk and is not mounted anywhere but at
   `/srv/flow-data`;
3. the disk is either **blank** (no partition table, no signature, no
   filesystem, no UUID) or **managed** (it already holds exactly the
   `ext4` filesystem that the role creates, with the UUID that `/etc/fstab`
   declares);
4. the formatting task runs only when the state is `blank`:

```yaml
- name: Create the ext4 filesystem on the verified blank data disk
  community.general.filesystem:
    fstype: "{{ flow_collector_storage_disk_filesystem }}"
    dev: "{{ flow_collector_storage_identity.device.path }}"
    force: false
    state: present
  when: flow_collector_storage_disk_state.format_required
```

There is no unconditional `mkfs`, no partition deletion and no disk
wiping anywhere in the role. `force: false` is set explicitly, so the
module refuses to overwrite a filesystem that it did not create.

### 6.4 The mount

The mount is persisted by the filesystem UUID, never by the device name:

```
$ grep flow-data /etc/fstab
UUID=2d07393e-db98-4678-b976-21f76cf28bf4 /srv/flow-data ext4 defaults,nofail 0 0
```

efidisk0: tank:vm-201-disk-0,efitype=4m,pre-enrolled-keys=0,size=1M
ide2: tank:vm-201-cloudinit,media=cdrom
ipconfig0: ip=dhcp
machine: q35
memory: 16384
name: ubuntu-flow-collector-01
net0: virtio=BC:24:11:91:C5:8A,bridge=vmbr0,firewall=0
onboot: 0
ostype: l26
scsi0: tank:vm-201-disk-1,…,size=32G,ssd=0
scsi1: tank:vm-201-disk-2,…,serial=flow-collector-data,size=128G,ssd=1
scsihw: virtio-scsi-single
smbios1: uuid=b9f89987-8d73-4852-8b23-eae821685657
sockets: 1
tags: flow-collector;netflow;opentofu;ubuntu
```

**No `hostpci0` line:** the collector has no GPU passthrough.

### 5.6 The address

The collector receives its address over DHCP, exactly like VM 200. The
address was resolved and then **cross-checked against the bridge**:

```
# on the node
ip neigh show 192.168.50.69 dev vmbr0
192.168.50.69 dev vmbr0 lladdr bc:24:11:91:c5:8a DELAY

# from the VM configuration
qm config 201 | grep net0
net0: virtio=BC:24:11:91:C5:8A,bridge=vmbr0,firewall=0
```

The MAC of `192.168.50.69` is the MAC of VM 201's `net0`. The address
`192.168.50.69` was previously used by another host on the segment; its
stale entry in `known_hosts` was removed and the new host key was
verified against the key that the guest presents before it was
accepted. The identity was established through the MAC binding, not
through the address alone.

  bios       = "ovmf"
  boot_order = ["scsi0"]

  cpu { cores = 6, sockets = 1, type = "host" }
  memory { dedicated = 16384 }
  reboot_after_update = false

  efi_disk { datastore_id = "tank", type = "4m", pre_enrolled_keys = false }

  disk {                                       # the OS disk
    datastore_id = "tank"
    import_from  = proxmox_download_file.ubuntu_noble.id
    interface    = "scsi0"
    size         = 32
  }
  disk {                                       # the dedicated data disk
    datastore_id = "tank"
    interface    = "scsi1"
    size         = 128
    serial       = "flow-collector-data"
    ssd          = true
  }

  network_device { bridge = "vmbr0", model = "virtio" }

  initialization {
    datastore_id = "tank"                     # the cloud-init drive, explicitly
    ip_config { ipv4 { address = "dhcp" } }    # the established DHCP pattern
    user_account {
      username = "ubuntu"
      keys     = [trimspace(file(pathexpand(var.ssh_public_key_path)))]
    }
  }

  operating_system { type = "l26" }
  agent { enabled = true }
  # No `hostpci` block: the collector gets no GPU.
}
```

  — which is an OpenTofu change that has to be approved and applied on
  its own, after the ingestion rate has been measured.

**A flow-rate assumption is not a substitute for an actual ingestion
measurement.** The measurement of the throughput, the loss and the
collector utilisation is a required step of ACT-02.

---

## 4. The provisioning gates

| # | Gate | Verdict | Evidence |
| --- | --- | --- | --- |
| 1 | Fits without endangering VM 200 or Proxmox | **PASS** | 6 vCPU and 16 GiB out of 88 CPUs and 183 GiB free; VM 200 keeps its 8 vCPU, 48 GiB and its PID |
| 2 | ≥ 20 % projected free space on the pool | **PASS** | `tank` 3.99 TiB free of 4.36 TiB; +160 GB virtual → ≈ 91 % free |
| 3 | ≥ VM memory + 8 GiB headroom, no sustained pressure | **PASS** | 183 GiB available ≥ 16 + 8 GiB; host PSI zero; `si`/`so` zero |
| 4 | AVX2 on the host and exposed to the guest | **PASS** | 88/88 cores; `cpu { type = "host" }`; 6/6 guest cores report `avx2` |
| 5 | VM ID and IP nonconflicting | **PASS** | 201 absent from `qm list`, `pct list`, `/etc/pve/qemu-server/`; DHCP address `192.168.50.69` confirmed against the bridge neighbour table |
| 6 | Storage and cloud-image mechanism work with the provider | **PASS** | `tank` has `images`, `local` has `import`; the existing `opentofu@pve` roles suffice; the apply succeeded |

All six gates passed, so the provisioning proceeded.

  **after** the apply. The service was never stopped, restarted or
  reconfigured.
* The inference endpoint answers: `curl http://127.0.0.1:8080/` →
  `HTTP:200`.

One observation is worth recording because it looks alarming and is not:
the inference **guest** has only 10 GiB available of its 46.98 GiB,
because `polystrata.service` holds 41.9 GiB of it. The guest's own
memory PSI is clean (`some avg10=0.00`), so there is no sustained
pressure — the allocation is simply tight against the workload. The
**host** has 183 GiB available, and the collector's 16 GiB come from
there. The inference guest's own allocation was not changed, because this
ACT forbids it.

`~/.ssh/id_ed25519.pub` was reused for the collector, exactly as VM 200
uses it.
