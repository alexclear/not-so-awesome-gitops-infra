# The P40 inference VM: the host survey (Gate 0)

**ACT:** ACT-KURCHATOV-P40-ANSIBLE-01, Gate 0
**Target:** `192.168.50.239` (`ubuntu-inference-01`, OpenTofu VM 200)
**Infrastructure repository:** `not-so-awesome-argocd-infra`
**Kurchatov branch:** `act/strata-cache-cuda-validation-02`
**Kurchatov expected HEAD:** `f351f89312032144c0a32efc52fff6e457378c53`
**Verdict:** **GO_HOST_SURVEY**

This document records the read-only survey of the running state of the P40
inference VM, executed before Kurchatov is installed or deployed on it.

**Nothing was changed.** No package was installed, no engine was built, no
service was restarted, no file on the guest was modified and no model was
unloaded. The only writes of the survey are two controller-side tasks that
write the evidence into `ansible/.evidence/p40-host-survey/survey.json` on
the **control host**.

**No secret is in this document.** The API key, the SOPS material and the
values of the service's environment variables are not reproduced anywhere
below. The survey reports the *presence* of the environment keys and never
their values, and the survey play does not include the `sops_secret` role.

> **Correction (Gate 2.0).** The first version of this survey collected
> the environment of the engine and of the server with
> `cat /proc/<pid>/environ` and reduced it to its key names *afterwards*.
> The reduction happened on the controller, so the whole environment, the
> value of the API key included, had already crossed the boundary between
> the guest and the controller. The claim that the survey never reads
> secret values was therefore **incorrect** for that version.
>
> The collection now happens **on the guest**: the helper
> `ansible/roles/p40_host_survey/files/env_key_presence.py` reads the
> environment file there, keeps only the names of the allowlisted keys
> and prints the presence of each one, so the value of a key never
> crosses the boundary. The defect and its correction are reproduced
> with a synthetic sentinel in
> `docs/forensics/kurchatov-cuda-build-02.md`. The key-presence facts
> below are unchanged by the correction.

## 1. The executed commands and their return codes

The survey is the role `p40_host_survey` and the play
`playbooks/p40_host_survey.yml`. It runs against the approved inventory
(`inventory/homelab.ini`, the group `inference`) and uses the repository's
own connection configuration (`ansible/ansible.cfg`: the SSH agent, the
control-path multiplexing, `host_key_checking = True`).

### 1.1 The commands of this document

Every command below was executed against `ubuntu@192.168.50.239` over the
SSH transport of the repository's `ansible.cfg`. The return code is the
one that the command itself reported.

| # | Command | Purpose | rc |
| --- | --- | --- | --- |
| 1 | `cat /etc/os-release` | the release of the guest | 0 |
| 2 | `uname -srm` | the kernel and the architecture | 0 |
| 3 | `free -b` | the memory of the guest | 0 |
| 4 | `df -B1 -T` | the filesystems and the free space | 0 |
| 5 | `lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT,MODEL,SERIAL` | the block devices | 0 |
| 6 | `lscpu` | the CPU | 0 |
| 7 | `nvidia-smi --query-gpu=index,name,uuid,driver_version,pci.bus_id,compute_cap,memory.total,memory.used,memory.free,serial,persistence_mode --format=csv` | the identity of the GPU | 0 |
| 8 | `nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv` | the processes that hold VRAM | 0 |
| 9 | `lspci -nnk -d 10de:1b38` | the PCI binding of the card | 0 |
| 10 | `cat /proc/driver/nvidia/version` | the NVIDIA kernel module | 0 |
| 11 | `ls -ld /usr/local/cuda /usr/local/cuda-* /usr/local/cuda-*/bin/nvcc /opt/cuda /usr/lib/nvidia-cuda-toolkit` | the known CUDA locations only | 0 |
| 12 | `/usr/local/cuda-12.9/bin/nvcc --version` | the exact compiler version | 0 |
| 13 | `/usr/local/cuda-12.9/bin/nvcc --list-gpu-arch` | the supported architectures | 0 |
| 14 | `dpkg-query -W -f '${Package} ${Version}\n' 'cuda*' 'libcud*'` | the package metadata | 0 |
| 15 | `gcc --version; g++ --version; cmake --version; make --version` | the build tools | 0 |
| 16 | `ss -tlnp 'sport = :8080'` | the listener of the port | 0 |
| 17 | `systemctl show polystrata.service --no-pager -p ...` | the state of the unit | 0 |
| 18 | `cat /etc/systemd/system/polystrata.service` | the unit file | 0 |
| 19 | `ps -eo pid,ppid,user,etime,rss,args --forest` | the process tree | 0 |
| 20 | `stat` of the engine artifacts and of `BUILD.json` | the installed engines | 0 |
| 21 | `sha256sum /opt/polystrata/engine-cuda12/strata /opt/polystrata/engine-poly/strata-poly` | the digests of the engines | 0 |
| 22 | `git rev-parse HEAD` in `/opt/polystrata` | the commit of the checkout | 0 |
| 23 | `grep -rn 'polystrata\|strata' /etc/logrotate.conf /etc/logrotate.d/` | the rotation policy | 1 (no match) |
| 24 | `cat /proc/940/environ`, `cat /proc/1113/environ` | the environment **keys** only | 0 |
| 25 | `engine_preserve.py state --preserve-dir ... --engine-dir ...` | the state of the deployment | 0 |
| 26 | `cat /opt/.polystrata-engine-preserve/transaction.json` | the transaction record | 0 |
| 27 | `cat /srv/polystrata-data/.digests/expectations.json` | the digest expectations | 0 |
| 28 | `/usr/local/cuda-12.9/bin/cuobjdump --list-elf /opt/polystrata/engine-cuda12/strata` | the device code of the engine | 0 |
| 29 | `/var/tmp/polystrata-cuda-smoke` | the sm_61 CUDA execution proof | 0 |
| 30 | `git ls-remote https://github.com/s1onique/Kurchatov.git` | the identity of the Kurchatov branch | 0 |

Command 23 returns 1 because `grep` found no match. That is the finding:
there is **no** logrotate policy for the engine's log. It is not an error.

### 1.2 The Ansible runs

The survey was executed twice: once for the first version of this document,
and once more after the correction of section 0, so that the facts below are
the facts of the **corrected** collection. The second run is the one that
wrote the evidence file that this document quotes.

```
$ ansible inference -m ping
ubuntu-inference-01 | SUCCESS => {"ping": "pong"}
rc=0

$ ansible-playbook --syntax-check playbooks/p40_host_survey.yml
playbook: playbooks/p40_host_survey.yml
rc=0

$ ansible-playbook playbooks/p40_host_survey.yml
...
TASK [p40_host_survey : Require the survey target to be the expected guest] ****
ok: [ubuntu-inference-01] => {
    "changed": false,
    "msg": "All assertions passed"
}

TASK [p40_host_survey : Require the survey target to carry the Tesla P40] **
ok: [ubuntu-inference-01] => {
    "changed": false,
    "msg": "All assertions passed"
}

TASK [p40_host_survey : Require the service ownership to be established] ***
ok: [ubuntu-inference-01] => {
    "changed": false,
    "msg": "All assertions passed"
}

TASK [p40_host_survey : Report the presence of the observed environment keys] ***
ok: [ubuntu-inference-01] => {
    "msg": "engine environment key presence: [['STRATA_API_KEY', 'present'], ['STRATA_CACHE_DIAG', 'absent'], ['STRATA_ROUTE_TAIL_SKIP', 'present']]"
}

PLAY RECAP *********************************************************************
ubuntu-inference-01        : ok=50   changed=1    unreachable=0   failed=0   skipped=0   rescued=0   ignored=0
rc=0
```

The single `changed` task is the controller-side task that writes the
evidence file. It is delegated to `localhost`; nothing on the guest
changed. The `Create the evidence directory` task is idempotent and was
already `ok` on the second run, which is why the count is one and not two.

The local contract tests of the repository pass with the survey in place:

```
$ python3 -m unittest tests.test_polystrata_filters
Ran 553 tests in 26.770s
OK

$ python3 -m unittest tests.test_flow_capacity_guard
Ran 77 tests in 1.585s
OK

$ ansible-lint playbooks/p40_host_survey.yml roles/p40_host_survey/ \
      playbooks/kurchatov_cuda_build.yml roles/kurchatov_cuda_build/
Passed: 0 failure(s), 0 warning(s) on 12 files.
Last profile that met the validation criteria was 'production'.
```

The survey's own contract tests (`P40HostSurveyTests` and
`EnvironmentKeyTests` in `tests/test_polystrata_filters.py`) assert
mechanically that the role uses no module that changes the guest, that every
command declares `changed_when: false`, that the credential file is never
read, that the play does not include the `sops_secret` role, and that every
write is delegated to the controller.

## 2. The host

| | Observed | Note |
| --- | --- | --- |
| Hostname | `ubuntu-inference-01` | OpenTofu VM 200 |
| Chassis | `vm`, virtualization `kvm`, `QEMU Standard PC _Q35 + ICH9` | passthrough of the P40 |
| Operating system | Ubuntu 24.04.5 LTS (Noble Numbat) | the platform the roles require |
| Kernel | `6.8.0-149-generic` | |
| Architecture | `x86_64` (`amd64`) | |
| CPU | Intel Xeon E5-2696 v4 @ 2.20 GHz, 8 vCPU, 1 thread per core, 1 socket | `cpu: host` |
| RAM | 50 445 414 kB total (46 GiB), 2 053 112 kB available at survey time | the 48 GiB of the OpenTofu definition |
| Swap | 0 B | |
| Huge pages | `vm.nr_hugepages = 0` | the engine reports that it does without them |
| `ulimit -l` | 6 157 884 kB | the pinned memory of the arena |
| `sudo -n true` | rc 0 | passwordless sudo is available |

### 2.1 The filesystems and the mount points

| Filesystem | Type | Size | Used | Available | Mount point |
| --- | --- | --- | --- | --- | --- |
| `/dev/sda1` | ext4 | 96 G | 19.6 G | **76.2 G** | `/` |
| `/dev/sdb` | ext4 | 294 G | 151 G | **128 G** | `/srv/polystrata-data` |
| `/dev/sda16` | ext4 | 881 M | 117 M | 703 M | `/boot` |
| `/dev/sda15` | vfat | 105 M | 6.2 M | 99 M | `/boot/efi` |

The block devices, with the serial that the roles use to identify the model
disk:

| Device | Size | Type | Filesystem | Mount point | Model | Serial |
| --- | --- | --- | --- | --- | --- | --- |
| `sda` | 100 G | disk | | | `QEMU HARDDISK` | `drive-scsi0` |
| `sda1` | 99 G | part | ext4 | `/` | | |
| `sda16` | 913 M | part | ext4 | `/boot` | | |
| `sdb` | 300 G | disk | ext4 | `/srv/polystrata-data` | `QEMU HARDDISK` | **`polystrata-models`** |
| `sr0` | 4 M | rom | iso9660 | | `QEMU DVD-ROM` | `QM00003` |

`/srv/polystrata-data` is the dedicated model disk, and its serial is the
one that `model_storage_disk_serial` declares. The unit asserts
`AssertPathIsMountPoint=/srv/polystrata-data`, so the mount is a real mount
and not an ordinary directory on the root filesystem.

**The headroom is sufficient for a build.** The root filesystem has 76 G
free and the model filesystem 128 G free. The repository's own capacity
policy (`polystrata_build_overhead_bytes` = 15 GB plus a 4 GB safety margin
and a 2 GB transient download) is comfortably inside the 76 G of `/`.
`/opt/polystrata` itself occupies 1.2 G, of which `build-cuda12` is 214 M
and `build-poly-cuda12` is 206 M.

## 3. The GPU

| | Observed |
| --- | --- |
| Name | **Tesla P40** |
| PCI | `01:00.0 3D controller [0302]: NVIDIA Corporation GP102GL [Tesla P40] [10de:1b38] (rev a1)` |
| Subsystem | `NVIDIA Corporation GP102GL [Tesla P40] [10de:11d9]` |
| Kernel driver | `nvidia` (modules `nvidiafb`, `nvidia_drm`, `nvidia`) |
| UUID | `GPU-a2df9459-221c-3d3f-5466-d99444d365ae` |
| Bus ID | `00000000:01:00.0` |
| Serial | `0420318000142` |
| Driver version | **580.178.04** (`nvidia-server` branch, `580.178.04-0ubuntu0.24.04.1`) |
| NVRM module | `NVIDIA UNIX x86_64 Kernel Module 580.178.04` |
| Compute capability | **6.1** |
| VRAM total | **23 040 MiB** (the card's 24 GB) |
| VRAM used | 22 473 MiB |
| VRAM free | 434 MiB |
| Persistence mode | Disabled (`nvidia-persistenced.service` is `active`, `static`) |
| Compute mode | Default |

### 3.1 The GPU process

There is exactly **one** process on the card, and it is the inference
engine of the deployment:

| PID | Type | Process | VRAM |
| --- | --- | --- | --- |
| 1113 | C | `/opt/polystrata/engine-cuda12/strata` | 22 276 MiB |

The card is therefore fully occupied by the running service. This is the
fact that the later gates have to respect: a gate that runs an engine on
this host is a gate that competes with the running service for the few
hundred MiB that are left.

**The free VRAM is not a constant.** It was 560 MiB at the first execution
of the survey and 434 MiB at the second, with the *same* process (PID 1113)
holding 22 276 MiB in both readings: the difference is the card's own
allocator and the driver's reserve, which move with the traffic of the
service. The number that matters for the later gates is therefore not a
figure but a **range**: the card has **under 1 GiB free** while the service
runs, and it never has room for a second engine.

### 3.2 The NVIDIA package set

The proprietary branch that the `nvidia_pascal` role manages is installed
in full:

```
nvidia-headless-580-server             580.178.04-0ubuntu0.24.04.1
nvidia-utils-580-server                580.178.04-0ubuntu0.24.04.1
nvidia-dkms-580-server                 580.178.04-0ubuntu0.24.04.1
nvidia-headless-no-dkms-580-server     580.178.04-0ubuntu0.24.04.1
nvidia-kernel-common-580-server        580.178.04-0ubuntu0.24.04.1
nvidia-kernel-source-580-server        580.178.04-0ubuntu0.24.04.1
nvidia-firmware-580-server-580.178.04  580.178.04-0ubuntu0.24.04.1
nvidia-compute-utils-580-server        580.178.04-0ubuntu0.24.04.1
libnvidia-compute-580-server           580.178.04-0ubuntu0.24.04.1
libnvidia-cfg1-580-server              580.178.04-0ubuntu0.24.04.1
```

This is exactly the dependency closure that
`nvidia_driver_dependency_closure` declares, and there is **no** conflicting
NVIDIA installation and **no** CUDA 13 package.

## 4. The CUDA toolkit

### 4.1 The installation locations

Only the known locations were probed; there was no filesystem-wide search.

| Path | Kind | Target |
| --- | --- | --- |
| `/usr/local/cuda` | symlink | `/usr/local/cuda-12.9` |
| `/usr/local/cuda-12.9` | directory | the installed toolkit |
| `/usr/local/cuda-12` | symlink | `/etc/alternatives/cuda-12` |
| `/usr/local/cuda-12.9/bin/nvcc` | file | the compiler |

There is **no** `/usr/local/cuda-13*`, no `/opt/cuda` and no
`/usr/lib/nvidia-cuda-toolkit`. The only `nvcc` on the host is
`/usr/local/cuda-12.9/bin/nvcc`.

### 4.2 The exact versions

| Tool | Version |
| --- | --- |
| `nvcc` | **release 12.9, V12.9.86** (`build cuda_12.9.r12.9/compiler.36037853_0`) |
| `cuda-compiler-12-9` | 12.9.2-1 |
| `cuda-nvcc-12-9` | 12.9.86-1 |
| `cuda-cudart-12-9` | 12.9.79-1 |
| `cuda-libraries-12-9` | 12.9.2-1 |
| `cuda-libraries-dev-12-9` | 12.9.2-1 |
| `cuda-tools-12-9` | 12.9.2-1 |
| `cuda-command-line-tools-12-9` | 12.9.2-1 |
| `cuda-crt-12-9` | 12.9.86-1 |
| `cuda-cuobjdump-12-9` | 12.9.82-1 |
| `cuda-keyring` | 1.1-1 |
| `gcc` / `g++` | 13.3.0 (`Ubuntu 13.3.0-6ubuntu2~24.04.1`) |
| `cmake` | 3.28.3 (`3.28.3-1build7`) |
| `make` | present |
| `ninja` | present |

The repository is authenticated and the candidate is the managed one:
`apt-cache policy cuda-compiler-12-9` reports
`Candidate: 12.9.2-1` from
`https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/x86_64`.

**No CUDA 13 package is installed**, and the `cuda-toolkit-12-9`
metapackage is *not* installed either (only the four managed packages and
their dependencies are). That is the state the `cuda_toolkit` role's
assertions require.

### 4.3 The supported architectures

`nvcc --list-gpu-arch` and `nvcc --list-gpu-code` on the installed 12.9
compiler report:

```
compute_50 compute_52 compute_53 compute_60 compute_61 compute_62
compute_70 compute_72 compute_75 compute_80 compute_86 compute_87
compute_89 compute_90 compute_100 compute_101 compute_103 compute_120
compute_121

sm_50 sm_52 sm_53 sm_60 sm_61 sm_62 sm_70 sm_72 sm_75 sm_80 sm_86 sm_87
sm_89 sm_90 sm_100 sm_101 sm_103 sm_120 sm_121
```

**`sm_61` is in the list**, and it is the architecture of the P40. The
CUDA 12.9 toolkit on this host can therefore produce the device code that
the card needs, without CUDA 13 and without a second toolkit.

### 4.4 The sm_61 execution proof

The `cuda_toolkit` role's smoke test is already present on the guest from an
earlier run, and running it again is a read of the card:

```
$ /var/tmp/polystrata-cuda-smoke
device=Tesla P40 sm_61 CUDA runtime=12090
rc=0
```

The compiler produces `sm_61` device code and the card executes it. This
is the strongest available evidence that a CUDA 12 build for this card
works on this host, and it is the precondition that Gate 2 needs.

## 5. The service that serves port 8080

### 5.1 The listener

```
$ ss -tlnp 'sport = :8080'
State  Recv-Q Send-Q Local Address:Port Peer Address:Port Process
LISTEN 0      256          0.0.0.0:8080      0.0.0.0:*    users:(("python",pid=940,fd=17))
```

Exactly one process holds the port: **PID 940**, a `python` process. There
is no second listener and no other process on the port.

### 5.2 The unit

The systemd unit that owns PID 940 is **`polystrata.service`**. It is the
only unit on the host that matches `polystrata` or `strata`:

```
$ systemctl list-units --all --type=service | grep -i -E 'polystrata|strata'
polystrata.service   loaded  active  running  PolyStrata local inference server

$ systemctl list-unit-files --type=service | grep -i -E 'polystrata|strata'
polystrata.service   enabled  enabled
```

| Property | Value |
| --- | --- |
| Unit | `polystrata.service` |
| Fragment path | `/etc/systemd/system/polystrata.service` |
| Drop-in paths | *(none)* |
| Load / Active / Sub state | `loaded` / `active` / `running` |
| Unit file state | `enabled` |
| **Main PID** | **940** |
| ExecMainPID | 940 |
| ExecMain start time | Thu 2026-11-19 21:35:19 UTC |
| `NRestarts` | 0 |
| `TasksCurrent` | 37 |
| **ExecStart** | `/usr/local/sbin/polystrata-start` |
| ExecStartType | `simple` |
| **Working directory** | `/opt/polystrata` |
| **Service user / group** | `polystrata` / `polystrata` |
| **Restart policy** | `on-failure`, `RestartSec=10s` |
| `TimeoutStopUSec` | `2min` (120 s) |
| `KillSignal` | `SIGTERM` (15) |
| `LimitMEMLOCK` | `infinity` |
| `Environment` | `CUDA_HOME=/usr/local/cuda-12.9`, `LD_LIBRARY_PATH=/usr/local/cuda-12.9/lib64` |
| `StandardOutput` / `StandardError` | `journal` / `inherit` |
| Credential | `polystrata-api-key` from `/etc/polystrata-credentials/api-key` |
| `RequiresMountsFor` | `/srv/polystrata-data` |
| `AssertPathIsMountPoint` | `/srv/polystrata-data` |
| `ConditionPathExists` | `/opt/polystrata/strata-q2_0.json` |

The unit file on the guest is **byte-identical** to the template
`ansible/roles/polystrata_service/templates/polystrata.service.j2` rendered
with the current group scope. The service is therefore owned by this
repository, and the deployment's own template is what is running.

### 5.3 The secret

The API key is delivered as a **systemd credential**, not as an argument
and not as an environment value in the unit file. The unit reads
`/etc/polystrata-credentials/api-key` (root-owned, mode `0400`, outside
both readable directories of the service account) and hands it to the
service in a private per-service directory. The wrapper
`/usr/local/sbin/polystrata-start` (root-owned, mode `0755`) reads the
credential and exports it as `STRATA_API_KEY` immediately before it execs
the server.

**The survey never reads the credential file.** It observes only that the
key `STRATA_API_KEY` is *present* in the engine's environment.

### 5.4 The process tree

```
    PID    PPID USER         ELAPSED   RSS COMMAND
    940       1 polystr+       51:32 215552 /opt/polystrata/.venv/bin/python
                                    /opt/polystrata/serve/server.py
                                    --engine strata
                                    --config /opt/polystrata/strata-q2_0.json
                                    --host 0.0.0.0 --port 8080
   1113     940 polystr+       51:31 36598952  \_ /opt/polystrata/engine-cuda12/strata
                                    --serve --pack /srv/polystrata-data/packs/q2_0
                                    --native .../Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf
                                    --ple-gguf .../Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf
                                    --expert-profile /opt/polystrata/data/expert-profile.bin
                                    --expert-cache auto --prefill auto
                                    --spec 4 --spec-min-p 0.5
                                    --mtp /srv/polystrata-data/mtp/rt
                                    --max-context 131072 --kv int8 --kv-resident 32768
```

| PID | Role | Working directory | Executable |
| --- | --- | --- | --- |
| 1 | systemd | | |
| 940 | the server (`python`) | `/opt/polystrata` | `/usr/bin/python3.12` (via `.venv`) |
| 1113 | the engine | `/opt/polystrata` | `/opt/polystrata/engine-cuda12/strata` |

The engine is the **child of the server**, which is what makes the
crosswalk below unambiguous: the process that holds the port is the
parent of the process that holds the VRAM.

The engine's resident set is 36 598 952 kB (about 34.9 GiB): the expert
arena of the model is held in the host's RAM and is partly locked for the
card. This is why the RAM line of the survey reports only 2 053 112 kB
available while the service is running.

## 6. The engine

### 6.1 `strata` and `strata-poly` are two different engines

The two engines are **separate installations in separate directories**, and
neither is a symlink to the other:

| | `strata` | `strata-poly` |
| --- | --- | --- |
| Directory | `/opt/polystrata/engine-cuda12/` | `/opt/polystrata/engine-poly/` |
| Executable | `/opt/polystrata/engine-cuda12/strata` | `/opt/polystrata/engine-poly/strata-poly` |
| Size | 61 964 648 B | 56 833 408 B |
| SHA-256 | `84c2f8e974c0885b1eb40a797987cb3d11d03ec97387ff3e92c559aa465b528a` | `8eef1efb7a1f75d436f1304e9de14e080916520e6a365fa706a379cf9fe9f894` |
| Shared library | `libstrata_kq.so`, 7 577 304 B | *(none of its own)* |
| `libstrata_kq.so` SHA-256 | `5e87c0448701433fc7daeb754b6a2a20b255a068d97946d64ddb53c3cf064dcd` | |
| **Running now** | **yes (PID 1113)** | no |
| Families it serves | `qwen4exp` (Qwen3.8-Flash-Next) | `qwen35moe`, `flint`, `glm5-next`, `gemma4`, `deepseek4`, `lfm2moe` |

The `engine-cuda12` directory also holds a nested
`engine-cuda12/engine-cuda12/` with a **second copy** of `strata`
(62 477 552 B) and of `libstrata_kq.so`, plus its own `BUILD.json`. The
nested copy is a leftover of the upstream build layout; it is **not** the
executable that runs, and the running one is the outer
`/opt/polystrata/engine-cuda12/strata`. The `engine_preserve.py` helper's
identity is computed from the outer `libstrata_kq.so`, and that is the
identity that the transaction record carries.

### 6.2 The `BUILD.json` metadata

`/opt/polystrata/engine-cuda12/BUILD.json`:

```json
{
 "source": "local",
 "version": "0.1.45",
 "archs": [61],
 "vision": "none",
 "toolkit": 12,
 "cuda_dirs": [
  "/usr/local/cuda-12.9/bin",
  "/usr/local/cuda-12.9/lib64"
 ],
 "src": "676ab80f90bff1b2",
 "vision_src": null
}
```

`/opt/polystrata/engine-poly/BUILD.json` carries the same values.

The three fields that the `polystrata` role's decision depends on are all
correct for the P40: `source: local`, `toolkit: 12` and `archs: [61]`.
The `src` fingerprint `676ab80f90bff1b2` is the fingerprint of the engine
source of the checkout that is in place, and the role recomputes it with
the upstream's own `engine_source_hash.py` before it decides whether a
rebuild is needed.

### 6.3 The device code of the running engine

```
$ /usr/local/cuda-12.9/bin/cuobjdump --list-elf /opt/polystrata/engine-cuda12/strata
ELF file    1: strata.1.sm_61.cubin
ELF file    2: strata.2.sm_61.cubin
ELF file    3: strata.3.sm_61.cubin
...
```

Every device object is an **`sm_61`** cubin. The engine that runs now
therefore carries the code that the P40 needs, and the engine that a
Kurchatov build produces has to carry the same.

### 6.4 The source checkout

| | Observed |
| --- | --- |
| Directory | `/opt/polystrata` (a git checkout) |
| HEAD | `f66f19b9244cd30da5b30a41834d46896e808c7d` |
| Pinned commit | `polystrata_upstream_commit` = `f66f19b9244cd30da5b30a41834d46896e808c7d` |
| Remote | `https://github.com/simplexai-labs/PolyStrata.git` |
| Detached | yes (`HEAD detached at f66f19b9`) |

The checkout is exactly the pinned commit, and there is no tagged release
that describes it (`git describe` fails: "No tags can describe"). The
working tree carries only untracked additions — the deployment's own
helpers (`engine_preserve.py`, `engine_source_hash.py`,
`tools/digest_cache.py`, `tools/inspect_gguf.py`, `tail_skip_counter.py`,
`benchmark.py`) and the caches (`.cache/`, `.config/`, `.nv/`). **No
tracked file is modified**, so a checkout of the Kurchatov commit will not
lose anything.

### 6.5 The model

The model that runs is the one that the registry selects:
`polystrata_model_select: qwen38q2`, the Qwen3.8-Flash-Next GSQ-RCO
`Q2_0`.

| | Observed |
| --- | --- |
| Model name | `qwen3.8-flash-next-q2_0` |
| Display name | `Qwen3.8-Flash-Next GSQ-RCO Q2_0` |
| Architecture | `qwen4exp` |
| Context | 131072 tokens |
| Directory | `/srv/polystrata-data/models/Q2_0/` |
| Shard 1 | `Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00001-of-00002.gguf`, 37 623 740 192 B |
| Shard 1 SHA-256 | `69820c02ec7d0b45ef2ebb19d6620299db749fe2aded7f39f93c6b88b199b720` |
| Shard 2 | `Qwen3.8-Flash-Next-GSQ-RCO-Q2_0-00002-of-00002.gguf`, 28 800 138 432 B |
| Shard 2 SHA-256 | `316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113` |
| MTP draft layer | `/srv/polystrata-data/mtp/rt` |
| Pack | `/srv/polystrata-data/packs/q2_0` |
| Expert profile | `/opt/polystrata/data/expert-profile.bin` |

The two digests are the ones that `polystrata_model_sha256` pins, and the
digest cache's `expectations.json` on the guest records exactly the same
two values. Both shards carry a `.done` marker. The model is **intact** and
must not be touched by the Kurchatov deployment.

The health endpoint confirms that the service is serving that model:

```
$ curl -s http://127.0.0.1:8080/health
{"status": "ok", "max_context": 131072, "model": "qwen3.8-flash-next-q2_0",
 "images": false, "api_key": true, "image_generation": false,
 "loaded": true, "service": "strata"}
```

`/v1/status` returns `authentication_error` without a key, as it must.

### 6.6 The run configuration

`/opt/polystrata/strata-q2_0.json` is the file that the unit's
`ConditionPathExists` names, and it is the file that the server was
started with:

| Key | Value |
| --- | --- |
| `exe` | `/opt/polystrata/engine-cuda12/strata` |
| `cwd` | `/opt/polystrata` |
| `arch` | `qwen4exp` |
| `cuda` | 12 |
| `host` / `port` | `0.0.0.0` / `8080` |
| `gpu` | 0 |
| `lib_dirs` | `/usr/local/cuda-12.9/bin`, `/usr/local/cuda-12.9/lib64` |
| `tokenizer` | `/srv/polystrata-data/packs/q2_0/tokenizer` |
| `log` | `/opt/polystrata/strata-q2_0.log` |
| `env` | `STRATA_ROUTE_TAIL_SKIP: "7"` |

The `args` list is exactly the argument list of PID 1113 (section 5.4).
The run configuration and the running process therefore agree.

### 6.7 The engine's own account of its state

The engine log records, at its start:

```
strata generate: GPU 0: Tesla P40, compute capability 6.1
strata generate: loaded 31.64 GiB at 0.53 GiB/s
strata generate: expert cache auto: 17.27 GiB free, 700 MiB reserved
                 (+184 MiB for the draft head) -> 12744 slots
strata generate: session is up (engine 0.1.45)
strata serve: STRATA_ROUTE_TAIL_SKIP=7 is ON
strata serve: 559 MiB of VRAM free with everything loaded
```

and the journal records the ready line of the current run:

```
Nov 19 21:36:46 polystrata-start[940]: ready: http://127.0.0.1:8080/v1
  (OpenAI: /v1/chat/completions, Anthropic: /v1/messages,
   context 131072 tokens, API key required)
```

The engine's own log line and `nvidia-smi` agree on the same fact: the card
has well under a gigabyte free while the model is loaded. The exact figure
moves with the traffic of the service (section 3.1), and the two readings
of this survey — 559 MiB and 434 MiB — are two samples of the same state.

## 7. The cache diagnostics

### 7.1 The configured engine log

The log is **not** guessed and **not** searched for. It is the `log` key of
the run configuration of the model that runs:

| | Observed |
| --- | --- |
| Configured path | `/opt/polystrata/strata-q2_0.log` |
| Exists | yes |
| Owner / group | `polystrata` / `polystrata` |
| Mode | `0644` |
| Size | 285 552 B |
| Modified | 2026-11-19 21:36:46 UTC |
| Rotated siblings | **none** (only the file itself) |

The three sibling logs of the earlier models are in the same directory and
are owned the same way: `strata-coder-iq1_m.log` (55 382 B),
`strata-flint-ud_q3_k_xl.log` (4 347 B) and
`strata-qwen36-ud_q2_k_xl.log` (4 384 B).

### 7.2 The rotation

**There is no rotation policy for the engine's log.**

```
$ grep -rn 'polystrata\|strata' /etc/logrotate.conf /etc/logrotate.d/
(no match)
rc=1
```

`/etc/logrotate.d/` holds only the distribution's own policies
(`alternatives`, `apport`, `apt`, `bootlog`, `btmp`, `cloud-init`, `dpkg`,
`rsyslog`, `ubuntu-pro-client`, `ufw`, `unattended-upgrades`, `wtmp`). None
of them names the engine's log, and the log has no rotated sibling.

The log is therefore **unbounded**: it grows with the traffic of the
service and nothing on the guest ever rotates or truncates it. It is
written into the root filesystem, which has 76 G free, so the risk is not
immediate — but a long-lived Kurchatov deployment should add a policy, and
that is a change that belongs to a later gate, not to this survey.

### 7.3 The environment keys

The survey reads the environment of the engine process **on the guest**
and reduces it to the **key names** there. The presence is reported; the
values are not, and they never leave the guest.

| Key | In the engine (PID 1113) | In the server (PID 940) | Note |
| --- | --- | --- | --- |
| `STRATA_API_KEY` | **present** | **present** | the secret; the value is never read |
| `STRATA_CACHE_DIAG` | **absent** | **absent** | **the diagnostic switch is not configured** |
| `STRATA_ROUTE_TAIL_SKIP` | **present** | absent | set to `7` by the run configuration |

**`STRATA_CACHE_DIAG` is not configured anywhere.** It is absent from:

* the engine's environment (`/proc/1113/environ`);
* the server's environment (`/proc/940/environ`);
* the run configuration's `env` block (`strata-q2_0.json` carries only
  `STRATA_ROUTE_TAIL_SKIP`);
* the unit file (`polystrata.service` declares only `CUDA_HOME` and
  `LD_LIBRARY_PATH`);
* the startup wrapper (`/usr/local/sbin/polystrata-start`).

The switch does not even **exist** in the source that is in place: the
pinned checkout `f66f19b9` has no `STRATA_CACHE_DIAG` anywhere in
`src/`, `serve/` or `include/`. The only `STRATA_CACHE*` variable in that
source is `STRATA_CACHE_MESSAGE_BOUNDARY`, and there is no `*DIAG*`
variable at all.

The switch **is** in the Kurchatov commit `f351f893`. The upstream
`include/strata/program/cache_diag.hpp` reads it once, at the start of the
run:

```
STRATA_CACHE_DIAG=1 turns it on; the default (unset, or 0) is off.
```

So the switch is a **feature of the branch**, not of the deployment: it
becomes available only when the Kurchatov source is delivered and built.
Until then it is off by construction, and the engine's behaviour is the
release's behaviour.

The full key set of the engine process is recorded in the evidence file
(`engine_environment_keys`), so that a later gate can see the whole
environment without reading it again.

## 8. The deployment ownership

### 8.1 The roles that govern this instance

| Role | What it owns on this host |
| --- | --- |
| `sops_secret` | the decryption of the API key on the control host (never on the guest) |
| `model_storage` | the model disk, its mount point and its serial `polystrata-models` |
| `inference_base` | the read-only preflight: the OS, the P40's PCI binding, the RAM, the capacity, the NVIDIA package set |
| `nvidia_pascal` | the proprietary NVIDIA 580 server driver and its activation |
| `cuda_toolkit` | the CUDA 12.9 toolkit, the `sm_61` smoke test |
| `polystrata` | the checkout, the **engine transaction** and the preservation helper |
| `polystrata_qwen38q2` | the model's shards, its digest records, the MTP draft layer and the run configuration |
| `inference_firewall` | the trusted-LAN policy for port 8080 |
| `polystrata_service` | the systemd unit, the credential, the **activation** and the **rollback** |

The play that runs them is `ansible/playbooks/polystrata.yml`, in that
order, against the group `inference`. The model-specific roles are
selected by `polystrata_model_select`, which is `qwen38q2`.

### 8.2 The configuration templates

| Template | Rendered to |
| --- | --- |
| `polystrata_service/templates/polystrata.service.j2` | `/etc/systemd/system/polystrata.service` |
| `polystrata_service/templates/polystrata-api-key-wrapper.sh.j2` | `/usr/local/sbin/polystrata-start` |

Both of the rendered files on the guest match the templates. The unit file
is byte-identical to the template's rendering.

### 8.3 The service-preservation transaction

The engine that runs is replaced as a **transaction**, and the transaction
is owned by `engine_preserve.py`
(`/opt/polystrata/engine_preserve.py`, 94 765 B) with the operations
`verify`, `preserve`, `restore`, `remove`, `state`, `identity`, `phase`,
`plan`, `commit`, `adopt` and `reconcile`.

The transaction's state on the guest, as reported by the read-only `state`
operation:

| Field | Value |
| --- | --- |
| `deployment_state` | **`unchanged`** |
| `transaction_present` | true |
| `transaction_phase` | `activated` |
| `transaction_kind` | `replacement` |
| `transaction_status` | `valid` |
| `transaction_invalid` | false |
| `engine_identity` | `libstrata_kq.so:5e87c0448701433fc7daeb754b6a2a20b255a068d97946d64ddb53c3cf064dcd` |
| `transaction_prior_identity` | `libstrata_kq.so:5e87c0448701433fc7daeb754b6a2a20b255a068d97946d64ddb53c3cf064dcd` |
| `identity_matches` | true |
| `engine_usable` | true |
| `preserved_exists` | **false** |
| `rollback_required` | **false** |
| `rollback_available` | false |
| `cleanup_pending` | false |

The transaction record itself,
`/opt/.polystrata-engine-preserve/transaction.json`:

```json
{"committed_identity": "",
 "kind": "replacement",
 "phase": "activated",
 "prior_identity": "libstrata_kq.so:5e87c0448701433fc7daeb754b6a2a20b255a068d97946d64ddb53c3cf064dcd"}
```

**The important fact for the later gates: there is no preserved engine on
the guest right now.** The previous deployment's recovery copy was removed
after its activation was committed — that is what the `remove` operation
does, and the `activated` phase with a valid status is the record of a
deployment that finished.

This is the *correct* state for a guest whose deployment has committed, and
the `polystrata` role's `plan` treats it as a replacement whose rollback
target it has to create. But it means that **at the moment of the survey
there is no second copy of the working engine on the disk**: the only copy
is the executable that the running process holds open. A gate that replaces
the engine must therefore let the role's own `preserve` step create that
copy first, and it must not assume that a recovery copy already exists.

### 8.4 The rollback artifacts that exist

| Artifact | Path | State |
| --- | --- | --- |
| The running engine | `/opt/polystrata/engine-cuda12/strata` | present, executable, `sm_61` |
| The engine identity | `/opt/polystrata/engine-cuda12/libstrata_kq.so` | present, `5e87c044…` |
| The engine metadata | `/opt/polystrata/engine-cuda12/BUILD.json` | present, `toolkit 12`, `archs [61]` |
| The transaction record | `/opt/.polystrata-engine-preserve/transaction.json` | present, phase `activated`, valid |
| The preservation directory | `/opt/.polystrata-engine-preserve/` | present, **empty of an engine** |
| The poly engine | `/opt/polystrata/engine-poly/strata-poly` | present, not running |
| The Coder rollback engine | `/opt/polystrata/engine-cuda12/` (the `strata` engine) | present |
| The Coder run configuration | `/opt/polystrata/strata-coder-iq1_m.json` | **absent** (see below) |
| The Qwen3.8 model shards | `/srv/polystrata-data/models/Q2_0/` | present, digests verified |
| The Coder model shards | `/srv/polystrata-data/models/coder-IQ1_M/` | present |
| The Qwen3.6 and Flint artifacts | `/srv/polystrata-data/models/qwen36-UD-Q2_K_XL/`, `flint-UD-Q3_K_XL/` | present |

**One finding needs to be recorded.** The `polystrata` role asserts that
the Coder run configuration exists:

```
- name: Require the Coder run configuration of the rollback target to exist
  that:
    - polystrata_install_dir ~ '/' ~ polystrata_coder_model_config in (...)
```

with `polystrata_coder_model_config = strata-coder-iq1_m.json`. The file
`/opt/polystrata/strata-coder-iq1_m.json` is **not** on the guest, although
its log (`strata-coder-iq1_m.log`) and its model shards are. The
installation directory holds exactly one run configuration,
`strata-q2_0.json`.

This does **not** block the Kurchatov deployment, but the later gates must
know it: a re-run of the `polystrata` role as it stands today would stop
on that assertion. The survey records the fact; it does not repair it,
because a repair is a write and this phase is read-only.

## 9. The compatibility of the current model with the instrumented engine

### 9.1 The architecture decides the engine

The upstream `docs/BACKENDS.md` of the pinned revision maps the
architecture of the model to the engine that runs it:

```
| Qwen3.8-Flash-Next and fine-tunes | `qwen4exp` | `strata` | ...
| Qwen3.6-35B-A3B                  | `qwen35moe` | `strata-poly` | ...
| Flint 40B-A2.5B                  | `flint`      | `strata-poly` | ...
```

and says of the two engines:

```
`strata` is the first engine and runs Qwen3.8 only; nothing in it changed.
`strata-poly` is the engine that reads a ...
```

The model that runs on this host has the architecture **`qwen4exp`** (the
run configuration's `arch` key, and the registry's
`polystrata_model_architecture`). The engine that serves `qwen4exp` is
**`strata`**, in the directory `engine-cuda12`.

**The current model therefore runs on the `strata` engine, and it does not
require `strata-poly`.** The engine that the Kurchatov branch instruments
is `strata`: the branch's own diagnostic lives in
`src/program/generate.cpp`, which is the `strata` engine's source, and the
run configuration's `exe` is the `strata` executable.

### 9.2 The engine's own argument surface

The `strata` engine's `--help` (read from the running executable) lists
`--serve`, `--pack`, `--native`, `--ple-gguf`, `--expert-profile`,
`--expert-cache`, `--prefill`, `--spec`, `--spec-min-p`, `--mtp`,
`--max-context`, `--kv` and `--kv-resident`. Every one of them is used by
the running engine, and the run configuration's `args` list uses exactly
that subset.

This matters for the later gates: the `strata` engine has **no
`--tail-skip` flag**. Its argument parser treats an unknown flag as an
error and exits with status 2. The tail skip of this model is therefore
carried by the **environment** variable `STRATA_ROUTE_TAIL_SKIP` (which the
run configuration's `env` block sets to `7`), and not by an argument. A
Kurchatov run configuration that adds a `--tail-skip` argument would stop
the engine from starting.

### 9.3 The separate test path for `strata-poly`

The `strata-poly` engine is **not** the engine of this model and it is not
running. It serves the other six architectures (`qwen35moe`, `flint`,
`glm5-next`, `gemma4`, `deepseek4`, `lfm2moe`).

A test that needs `strata-poly` has to be a **separate** test, with its own
run configuration, its own model and its own window:

* the executable is `/opt/polystrata/engine-poly/strata-poly`
  (`8eef1efb7a1f75d436f1304e9de14e080916520e6a365fa706a379cf9fe9f894`);
* the model would be one of the `strata-poly` families — Qwen3.6-35B-A3B
  `UD-Q2_K_XL` or Flint 40B-A2.5B `UD-Q3_K_XL` — whose shards are already
  on the model filesystem;
* the run configuration would name `engine-poly/strata-poly` in its `exe`,
  and the server's `--engine strata` argument stays `strata` (the server
  recognises `strata-poly` by the *name of the binary* that the run
  configuration names, not by the `--engine` argument);
* the model would have to be **unloaded** first, because the card has only
  under 1 GiB free and the running `qwen4exp` engine holds 22 276 MiB of VRAM.

**A `strata-poly` test is therefore not a test that can be run beside the
running service.** It needs an exclusive window and a stop of the service.
Nothing in this survey touches that.

### 9.4 The Kurchatov branch identity

```
$ git ls-remote https://github.com/s1onique/Kurchatov.git refs/heads/act/strata-cache-cuda-validation-02
f351f89312032144c0a32efc52fff6e457378c53  refs/heads/act/strata-cache-cuda-validation-02
```

The branch exists and its tip is **exactly** the required HEAD
`f351f89312032144c0a32efc52fff6e457378c53`. The commit is fetchable from
the guest as well (`git fetch --depth 1 origin f351f893…` returned rc 0),
and `git cat-file -t` reports it as a `commit`.

The commit's subject and body:

```
serve: the web app's name is Kurchatov, with the deployed build's identifier

ACT-KURCHATOV-P40-ANSIBLE-01, Gate 1: the visible web-app branding.  Gate 0
(the Ansible host survey) and Gates 2 to 7 (the source delivery, the CUDA 12
install, the compile, the P40 runtime, the deployment and the rollback) were
NOT EXECUTED in this run.
```

**This document is Gate 0.** The upstream's own record of the earlier
attempt states that Gate 0 (this survey) and Gates 2 to 7 were **not**
executed there, and that the reason was that the only available host was
macOS arm64 with no CUDA toolkit and no GPU. The P40 is the machine that
the earlier attempt lacked, and the facts of this survey are what close
that gap.

The commit's difference from the pinned `f66f19b9` is large — 646 files,
218 177 insertions — because it is the Kurchatov fork at a later upstream
state, not a small patch. The difference is therefore **not** something
that can be reviewed as a diff against the deployed commit in a gate that
is about the host. It is the subject of the source-delivery gate.

### 9.5 The build prerequisites that the branch itself declares

Read out of the branch's own `CMakeLists.txt` at `f351f893`:

| Option | The branch's own requirement |
| --- | --- |
| `cmake_minimum_required` | **3.24** — the host has **3.28.3**, satisfied |
| `STRATA_ENABLE_CUDA` | `ON` for a CUDA build (default `OFF`) |
| `STRATA_EXPERIMENTAL_SM60` | **`ON`** is required for any architecture below compute capability 7.5 |
| `CMAKE_CUDA_ARCHITECTURES` | must be **61** for the P40 |
| `STRATA_BUILD_CONVERSATION_TESTS` | `ON` to build the branch's own diagnostic tests |
| `STRATA_BUILD_TESTS` | the branch's ctest set |

The guard in the branch's `CMakeLists.txt` is explicit:

```
if(_base LESS 75 AND NOT STRATA_EXPERIMENTAL_SM60)
  ... "A Pascal sm_60 or Volta sm_70 build is -DSTRATA_EXPERIMENTAL_SM60=ON;
       upstream does not support it."
```

and it refuses even the experimental build for an architecture below 6.0.

The branch also registers its own diagnostic tests under
`STRATA_BUILD_CONVERSATION_TESTS`:

```
cache_diag_test, cache_diag_engine_test, cache_diag_regress_test,
cache_diag_roundtrip
```

and the upstream's own evidence documents them as passing 86, 99, 55 and
10 checks respectively on a macOS arm64 host — **without** a CUDA
toolkit. Those are host-only tests; the CUDA build of the same sources is
what Gate 2 has to prove, and it was `NOT_EXECUTED` upstream for exactly
the reason that this survey removes.

## 10. The CUDA installation or build prerequisites

Every prerequisite that the branch's build needs is **already present**:

| Prerequisite | Required | Present | Verdict |
| --- | --- | --- | --- |
| Linux x86-64 | yes | Ubuntu 24.04.5, `x86_64` | satisfied |
| CUDA toolkit | 12.x | **12.9** (`V12.9.86`) at `/usr/local/cuda-12.9` | satisfied |
| CUDA 13 absent | required | no `cuda*13*` package, no `/usr/local/cuda-13*` | satisfied |
| `nvcc` supports `sm_61` | required | `compute_61` / `sm_61` in the lists | satisfied |
| `CMAKE_CUDA_COMPILER` | the 12.9 `nvcc` | `/usr/local/cuda-12.9/bin/nvcc` | satisfied |
| `cmake` | ≥ 3.24 | **3.28.3** | satisfied |
| `gcc` / `g++` | a supported host compiler | **13.3.0** | satisfied |
| `make` / `ninja` | present | present | satisfied |
| The NVIDIA driver | a CUDA 12 capable driver | **580.178.04** | satisfied |
| The card's compute capability | 6.1 | **6.1** | satisfied |
| `sm_61` device code runs | required | the smoke test: `device=Tesla P40 sm_61 CUDA runtime=12090`, rc 0 | satisfied |
| Free disk on `/` | the build's output | **76 G** free | satisfied |
| The authenticated CUDA repository | the managed packages | `Candidate: 12.9.2-1` | satisfied |

**Nothing has to be installed for a Gate 2 build.** The `cuda_toolkit` role
is already satisfied on this host: the four managed packages
(`cuda-compiler-12-9`, `cuda-libraries-12-9`, `cuda-libraries-dev-12-9`,
`cuda-tools-12-9`) are installed, the `12.9` symlinks are in place, the
`nvcc` reports 12.9, and the `sm_61` smoke test passes. A Gate 2 run of
the `cuda_toolkit` role is a **no-op**, and its assertions pass.

The one thing that is *not* present is the Kurchatov **source** in the
guest's checkout, which is the subject of Gate 2's first step.

## 11. The Gate 2–4 execution plan

The plan below is built on the facts that this survey established. Every
step names the fact it rests on, so that a later gate can check the fact
before it acts on the plan.

### Gate 2 — the source delivery and the CUDA 12 build

> **Status.** The plan below was written by the Gate 0 survey. It has since
> been **executed**, and the execution is recorded in
> `docs/forensics/kurchatov-cuda-build-02.md`. The plan is kept here as the
> reasoning that the execution followed, and the two findings that the
> execution produced are stated at the end of this section.

**Gate 2, step 1: the source.** The checkout at `/opt/polystrata` is
currently the pinned `f66f19b9`. The Kurchatov commit `f351f893` is
fetchable (proved in section 9.4), but the repository's `polystrata` role
is pinned to `polystrata_upstream_commit` and its URL is
`https://github.com/simplexai-labs/PolyStrata.git` — **not** the Kurchatov
fork `https://github.com/s1onique/Kurchatov.git`. The role's assertions
also require the pinned source to carry the `qwen` family on the `strata`
engine (`:EXE = ` in `setup.py`), which the Kurchatov fork's `setup.py`
still carries (`EXE = "strata.exe" if WIN else "strata"` at line 914 of
its `setup.py`).

**Gate 2 therefore needs a source-delivery change in the repository
first**: the upstream URL and the pinned commit have to become the Kurchatov
fork's URL and `f351f89312032144c0a32efc52fff6e457378c53`. That is a
change to `inventory/group_vars/inference.yml` and it belongs to Gate 2's
own review, not to this survey.

> **What the execution did.** It did **not** change the deployed checkout's
> upstream. The candidate is built in an isolated workspace,
> `/opt/.kurchatov-build`, whose own `origin` is the Kurchatov fork and
> whose `HEAD` is the pinned commit — both verified on the guest. The
> deployed checkout at `/opt/polystrata` therefore keeps its upstream URL
> and its pinned commit, and the deployment's source delivery is still an
> open item for the gate that publishes the candidate.

**Gate 2, step 2: the build, in a separate directory.** The build must not
overwrite the engine that runs. The `polystrata` role's
`engine_transaction.yml` already owns that: it `preserve`s the engine that
runs into `/opt/.polystrata-engine-preserve/` before the build, and
`restore`s it if the build or its proof fails. **The survey found that no
preserved engine exists at the moment** (section 8.3), so the `preserve`
step of that transaction is what creates the rollback target, and it has to
run before anything is built.

**Gate 2, step 3: the configuration.** The build has to be the branch's own
build, with the options the branch's own `CMakeLists.txt` demands:

```
cmake -S . -B build-cuda12-kurchatov -DCMAKE_BUILD_TYPE=Release
      -DSTRATA_ENABLE_CUDA=ON
      -DSTRATA_EXPERIMENTAL_SM60=ON
      -DCMAKE_CUDA_ARCHITECTURES=61
      -DCMAKE_CUDA_COMPILER=/usr/local/cuda-12.9/bin/nvcc
      -DSTRATA_BUILD_TESTS=OFF
      -DSTRATA_BUILD_CONVERSATION_TESTS=ON
```

`STRATA_EXPERIMENTAL_SM60=ON` is **mandatory**: the branch's guard refuses
any architecture below 7.5 without it, and the P40 is 6.1. The upstream's
own `setup.sh` path sets the same flag in the environment
(`STRATA_EXPERIMENTAL_SM60: "1"` in `engine_transaction.yml`), and the
role's `cuda_toolkit` role has already proved that `sm_61` code compiles
and runs on this card.

**Gate 2, step 4: the proof.** The role's own proof is the right one and
it is already written: `BUILD.json` must report `source: local`,
`toolkit: 12` and `archs: [61]`, the source fingerprint must match the
checkout's, and `cuobjdump --list-elf` must report `sm_61` in the
executable. The survey has already shown that the *deployed* engine
satisfies all three, so the check is calibrated.

**Gate 2, step 5: the branch's own tests.** With
`STRATA_BUILD_CONVERSATION_TESTS=ON`, the branch's `cache_diag_test`,
`cache_diag_engine_test`, `cache_diag_regress_test` and
`cache_diag_roundtrip` are built and run under `ctest`. Upstream they pass
on a host without CUDA; on this host they pass *with* the CUDA build, which
is the combination that was never executed.

**The two findings that the execution produced.** The plan above assumed
that the branch's sources compile for the card. They did not, and the
failure is a real defect of the branch that only a CUDA build of the
*production* source can find:

1. **The branch's diagnostic header declares the prompt as `int32_t`, and
   the engine's prompt is `std::vector<int64_t>`.** The production source
   `src/program/generate.cpp` therefore does not compile with `nvcc`:
   `no matching function for call to 'analyse(...)'` and `cannot convert
   'long int*' to 'const int32_t*'`. The branch's own tests do not find it,
   because they compile the header on its own against an `int32_t` prompt.
   The correction widens the *prompt* side of the header's API to a
   template and leaves the *candidate* side at `int32_t`; it changes no
   logic.
2. **The build needs the header correction before it can produce anything.**
   A build that applies it is a build of the branch *plus a patch*, and the
   patch is part of the candidate's provenance and has to be reviewed as
   such before the candidate is published.

Both findings, and the whole execution, are recorded in
`docs/forensics/kurchatov-cuda-build-02.md`.

### Gate 3 — the P40 runtime window

**The card is full.** 22 276 MiB of the 23 040 MiB are held by the running
engine and under 1 GiB is free (434 MiB at the second execution of this
survey). The running engine holds 34.9 GiB of the
host's RAM as its expert arena. **Gate 3 therefore needs an exclusive
window:** the service has to be stopped, the engine has to be unloaded and
the card has to be free before a new engine can be started on it.

The window has to be planned with these facts in mind:

* the service is `Restart=on-failure` with `RestartSec=10s`, so a *stop*
  is needed, not a kill: `systemctl stop polystrata.service` keeps it
  down, a crash brings it back in 10 s;
* the model must **not** be unloaded from the disk — the shards are
  verified by their digests and the run configuration names them; the
  engine's *process* is unloaded, not the model;
* the gateway from the running engine to the new one is the
  `polystrata_service` role's `Activate the selected model and prove that
  it serves` task, which reads the health endpoint before and after and
  which restores the preserved engine when the verification fails.

**The diagnostic switch.** `STRATA_CACHE_DIAG` is **not** configured
today. It becomes available only when the Kurchatov source is built
(section 7.3). Gate 3 is where it is *configured*: the run
configuration's `env` block is the place, because the upstream's server
copies that block into the engine's environment, and the upstream's own
documentation uses exactly `STRATA_CACHE_DIAG=1`. With the switch on, the
engine writes one structured line per request to its standard error, and
the server's `ConvCacheLog` reads it into the `/metrics` card.

**The log.** The engine's log is `/opt/polystrata/strata-q2_0.log` (the
run configuration's `log` key). It is where the diagnostic lines land,
and it has **no rotation** (section 7.2). A Gate 3 that runs a long
window on this log should either add a logrotate policy or bound the
window, and it should record which of the two it did.

**The tail skip.** The run configuration sets `STRATA_ROUTE_TAIL_SKIP=7` in
its `env` block, and the engine confirms it at its start. A measurement of
this model is a measurement of the model **with** the tail skip. Any
comparison against a run without it is a **separate** run, with its own
window.

### Gate 4 — the deployment and the rollback

**The deployment.** The `polystrata_service` role's activation is the
mechanism, and its contract is already in the repository: it records the
rollback target (the model that the health endpoint reports and the unit
file that starts it) before the service is touched, it installs the unit
from the template, it proves that the service serves with an authenticated
functional verification, and it commits the activation only after that
proof.

**The rollback.** The rollback target of the *engine* is the preserved
engine in `/opt/.polystrata-engine-preserve/`, and it is created by the
`polystrata` role's `preserve` step — **not** by the service role. The
survey found that it does not exist at the moment, so Gate 4's plan has
to include the preservation of the engine that runs, and the verification
that the preserved copy is executable and carries a matching identity.

**The rollback target of the *model*.** The registry keeps the Coder
installation as the second rollback target, and the `polystrata` role
asserts that the Coder run configuration exists. It does **not** exist on
the guest (section 8.4). Gate 4 must either restore that file or amend
the assertion; it must not discover the gap during the activation.

**The order of the two rollbacks.** The engine's rollback target is
removed by the service role only **after** the authenticated functional
verification has passed, and it is restored when that verification fails.
The model's rollback target is never removed. The engine copy is the one
that is destroyed at the end of a successful deployment, and it is the one
that must be present during it.

### What Gate 2–4 must not do

* **Do not touch the model shards.** The digests are verified and the
  model is intact; a Gate 2–4 run has no reason to re-download or to
  re-hash 66.4 GB.
* **Do not touch the `strata-poly` engine.** It is the rollback target of
  the *other* families and it is not the engine of this model.
* **Do not run a `strata-poly` test beside the service.** There is no
  VRAM for it (section 9.3).
* **Do not add a `--tail-skip` argument.** The `strata` engine has no such
  flag and would exit with status 2 (section 9.2).
* **Do not substitute CUDA 13.** Pascal, compute capability 6.1, is not a
  CUDA 13 target, and the branch's own guard refuses it.
* **Do not remove the preserved engine before the functional verification
  has passed.**

## 12. The verdict

### **GO_HOST_SURVEY**

Every essential identity is verified and every fact that the later gates
depend on is established:

| Requirement | Status | Evidence |
| --- | --- | --- |
| The right host | **verified** | `ubuntu-inference-01`, Ubuntu 24.04.5, `x86_64`, 48 GiB, the P40 at `10de:1b38` |
| The GPU identity | **verified** | Tesla P40, 580.178.04, compute capability 6.1, 23 040 MiB, one process (the engine) |
| The CUDA toolchain | **verified** | CUDA 12.9 (`V12.9.86`), `sm_61` supported, cmake 3.28.3, gcc 13.3.0, no CUDA 13 |
| The service ownership | **established** | `polystrata.service` → PID 940 → `/usr/local/sbin/polystrata-start` → `serve/server.py` → PID 1113 → `engine-cuda12/strata` |
| The engine identity | **verified** | `84c2f8e9…`, `libstrata_kq.so:5e87c044…`, `BUILD.json` with `toolkit 12` / `archs [61]`, `sm_61` cubins |
| The cache diagnostics | **established** | `STRATA_CACHE_DIAG` is **absent** and does not exist in the deployed source; it arrives with the branch |
| The deployment ownership | **established** | the nine roles, the two templates, the transaction with the phase `activated` and the identity `5e87c044…` |
| A safe CUDA build path | **identified** | the branch's own options with `STRATA_EXPERIMENTAL_SM60=ON` and `CMAKE_CUDA_ARCHITECTURES=61`, into a separate build directory, with the role's own preserve/restore transaction |

### The findings that the later gates have to carry

1. **No preserved engine exists on the guest.** The rollback target of the
   engine has to be created by the `polystrata` role's `preserve` step
   before a build, and it must be verified before the activation.
2. **The Coder run configuration `strata-coder-iq1_m.json` is absent.**
   The `polystrata` role asserts that it exists; a re-run of that role
   stops on that assertion until the file is restored or the assertion is
   amended.
3. **The engine's log has no rotation.** `/opt/polystrata/strata-q2_0.log`
   grows without bound into the root filesystem.
4. **The card is full.** Under 1 GiB of free VRAM while the service runs.
   Gate 3 needs an exclusive window, and the service has to be *stopped*,
   not crashed, because `Restart=on-failure` brings it back in 10 s.
5. **The upstream URL and the pinned commit are still the upstream's.**
   The Kurchatov fork and `f351f893` have to be delivered before Gate 2's
   build, and that is a repository change that Gate 2 owns. The Gate 2
   execution did **not** change the deployed checkout's upstream: the
   candidate is built in an isolated workspace with the Kurchatov fork as
   its own origin, so the deployment's source delivery is still open.
6. **The branch's diagnostic header does not compile with the production
   source.** The prompt side of `cache_diag.hpp` is `int32_t` and the
   engine's prompt is `std::vector<int64_t>`. A candidate needs the
   header correction, and the correction is part of the candidate's
   provenance.

### The scope of this run

This run executed **Gate 0 only**, and it executed it **twice**: the
first execution produced the first version of this document, and the
second one — after the correction of the sensitive-data handling that
section 0 records — produced the evidence that this document quotes.

The run did **not** install the CUDA toolkit, did **not** build an
engine, did **not** deliver the Kurchatov source into the deployment, did
**not** deploy anything and did **not** stop, restart or unload the
running service. The service has been serving the same model on the same
engine since 2026-11-19 21:35:19 UTC, with `NRestarts = 0`, and it was
still serving it with `MainPID = 940` when the survey finished.

The Gate 2 build that is recorded in
`docs/forensics/kurchatov-cuda-build-02.md` was a **separate** run with
its own review. The candidate that it produced lives in its own workspace
on the guest, `/opt/.kurchatov-build`, and it was **not** published, **not**
activated and **not** substituted for the engine that runs.

### The evidence

The raw, sanitised observations of the survey are in
`ansible/.evidence/p40-host-survey/survey.json`, written on the control
host by the role `p40_host_survey`. The role is read-only by construction,
and its contract tests assert that mechanically.
