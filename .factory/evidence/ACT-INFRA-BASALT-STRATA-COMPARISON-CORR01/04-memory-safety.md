# 04 — Memory-safe host operations

The predecessor lost the incumbent twice to the OOM killer while inspecting
the 81.6 GiB model pack with a reader that mapped the whole file into
memory. That is a confirmed operational incident, and this ACT treats it as
such.

## 1. The guard

`ansible/roles/basalt/files/memguard.py` is the smallest reusable guard that
prevents a recurrence. It does four things.

### 1.1 It checks `MemAvailable` before the operation

`MemAvailable` is the host's own measure of what a new allocation can
actually get. `free` memory is not: the page cache is reclaimable, so a
host can report 1.7 GiB free and 32 GiB available. The guard uses
`MemAvailable` and refuses the operation when the headroom is not there.

Observed on the host with the incumbent running:

```
mem_available_mib: 32120
cgroup_v2: true
```

### 1.2 It runs the operation in a dedicated memory-limited cgroup, and
### verifies the limit

The limit is **read back** and compared with the requested one. A limit that
was requested but not applied is a failure, not a success.

The first attempt at this **failed and the guard said so**. On this host the
cgroup v2 root had not yet delegated the `memory` controller to the child,
so the child's `memory.max` file did not exist and the write was lost:

```
guard refused or failed: the cgroup /sys/fs/cgroup/basalt-inspect does not
enforce the 64 MiB limit (read back: 2147483648)
```

That refusal is the guard working: it reported the absence of the
protection it was asked for instead of pretending to have it. The defect was
then fixed — the parent delegates the controller **first**, and the limit is
written **after** the delegation — and the verification passes:

```
"limit_bytes": 67108864,
"expected_bytes": 67108864,
"limit_applied": true
```

### 1.3 It bounds the wall-clock time and the output

A hung inspection fails on its own timeout instead of holding the host.

### 1.4 It reports what it actually did

The report names the mechanism, the limit, the headroom that was checked and
the outcome.

## 2. The two mechanisms

| Mechanism | When | How the limit is verified |
|---|---|---|
| `systemd-run --property=MemoryMax=` | the preferred one on a systemd host | the limit is read back from `systemctl show`'s own `MemoryMax` property |
| a dedicated cgroup v2 group | the fallback | the limit is read back from the group's own `memory.max` |
| `RLIMIT_AS` | the last resort | the address-space limit is set in the child |

`systemd-run` is preferred because systemd creates the scope, applies the
limit and reaps the process. It also reports the outcome: an OOM kill is
the unit's result `oom-kill`.

## 3. The failure path, exercised in isolation

The ACT requires the memory-limit failure path to be exercised in an
isolated, low-budget test process, and to show that the failure does not
affect the incumbent. It was exercised on the live host, with the incumbent
running, at a **64 MiB** budget against a process that touches 400 MiB:

```python
# /root/act/corr01/hog.py
buf = bytearray(400 * 1024 * 1024)
for i in range(0, len(buf), 4096):
    buf[i] = 1          # the pages are really touched
print("touched", len(buf))
```

```
guard refused or failed: the command was killed by the memory limit of 64 MiB
```

and the incumbent:

```
$ ps -p 1868073 -o pid,rss,cmd
1868073 71040056 /root/.local/share/strata/components/engine/0.1.60-...
$ curl http://127.0.0.1:8080/v1/models
STRATA_ALIVE
```

The incumbent was **not** affected: it was running before the test, it was
running after it, and its resident set was unchanged. The failure was
contained inside the test's own scope.

## 4. What the guard deliberately does not do

* It does **not** change the host's swap configuration.
* It does **not** pretend that a cgroup removes every global memory-pressure
  risk. A cgroup limit bounds *this* process; it does not stop the kernel
  from reclaiming the page cache under pressure, and it does not stop another
  process from allocating. That is why the guard checks `MemAvailable` as
  well, and why the two checks are not interchangeable.
* It does **not** run anything heavyweight on a live host without an
  explicit maintenance phase. `require_maintenance_phase()` refuses the
  operation while the incumbent's process exists. In this ACT the incumbent
  was stopped deliberately, the operation was run, and the incumbent was
  restored.

## 5. The role's use of the guard

`ansible/roles/basalt/tasks/main.yml` now refuses a **reconversion** when
the host does not have the headroom:

```yaml
- name: Require the host's headroom before a reconversion
  ansible.builtin.assert:
    that:
      - (basalt_headroom.stdout | from_json).mem_available_mib | int >= (basalt_convert_headroom_mib | int)
```

The verification of the pack against its source runs through
`verify_pack_full.sh`, which invokes the upstream verification operation
**inside** the guard.

## 6. The tests

`ansible/tests/test_basalt_corr01_role.py` covers the guard's behaviour
without needing the host: the headroom refusal, the maintenance-phase
refusal, the read-back of the limit, and the isolated failure path.

```
Ran 80 tests in 0.041s

OK
```
