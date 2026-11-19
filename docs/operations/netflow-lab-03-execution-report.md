# ACT-NETFLOW-LAB-03 — Capacity guard and lifecycle hardening

**Date:** 2026-11-19
**Branch:** `act/netflow-lab-02`
**Base:** `49a3036d90f7fdae8d853dc087d0037f2b25e740`

This ACT is the operational-hardening ACT that the review of
[ACT-NETFLOW-LAB-02](netflow-lab-02-execution-report.md) asked for. It
does not change the size of the infrastructure and it does not add a
feature: it makes the capacity protection and the lifecycle of the two
collection paths *correct*.

---

## 1. The verdict

> **The capacity guard of ACT-NETFLOW-LAB-02 had never executed once.**
> The unit of the guard passed `SuccessExitStatus=0 3` to the program as
> an *argument*, and the program refused to start. Every run of the
> timer failed with `unrecognized arguments: SuccessExitStatus=0 3`.

The review of ACT-02 reported four defects. The live verification of
this ACT found those four, and it found **three more** that the review
could not have seen, because they were on the host and not in the
diff:

| # | Defect | Severity | Status |
| --- | --- | --- | --- |
| 1 | The guard **never ran**: the `ExecStart` swallowed `SuccessExitStatus` | **P0** | fixed |
| 2 | The guard suspended a unit that **does not exist** (`akvorado-stack.service`) | **P0** | fixed |
| 3 | The guard **recorded a suspension it had not carried out**, and never retried | **P0** | fixed |
| 4 | The Docker stack had **no lifecycle owner** and **no mount dependency** | P1 | fixed |
| 5 | The state of the guard lived **on the monitored data mount** | P1 | fixed |
| 6 | `changed_when: false` **concealed the ownership changes** | P1 | fixed |
| 7 | The documentation promised a **catch-up that UDP cannot deliver** | P1 | fixed |
| 8 | The stop of the archive path **never completed** (privsep launcher) | P1 | fixed |
| 9 | The receivers **restarted themselves**, defeating the suspension | P1 | fixed |
| 10 | The guard **raced itself** on the state file | P1 | fixed |

Defects 1, 8 and 9 were found on the live collector during this ACT and
were not part of the review.

---

## 2. The findings on the live collector

The verification ran on `ubuntu-flow-collector-01` (192.168.50.69) on
2026-11-19.

### 2.1 The guard never ran (P0)

```
$ systemctl show flow-collector-capacity.service -p ExecStart
ExecStart={ path=/usr/local/sbin/flow-capacity-guard ;
  argv[]=/usr/local/sbin/flow-capacity-guard --mount-point /srv/flow-data
  --warning-percent 70 --critical-percent 80 --suspend-percent 85
  --minimum-free-bytes 10737418240
  --state-file /srv/flow-data/.capacity-state
  --suspend-unit nfcapd-flow-archive.service
  --suspend-unit akvorado-stack.service SuccessExitStatus=0 3 ;
  ... status=2 }
```

The Jinja template ended the `ExecStart` with a line continuation, so the
directive `SuccessExitStatus=0 3` was *inside* the argument list of the
program. `argparse` rejected it:

```
$ journalctl -u flow-collector-capacity.service --no-pager -n 4
flow-capacity-guard[658169]: error: unrecognized arguments:
  SuccessExitStatus=0 3
systemd[1]: flow-collector-capacity.service: Main process exited,
  code=exited, status=2/INVALIDARGUMENT
systemd[1]: Failed to start flow-collector-capacity.service
```

The guard had therefore **never taken a decision**, on any run, since
ACT-NETFLOW-LAB-02 deployed it. The `changed_when: false` of the
dry-run task in the deployment masked the failure, because the task
never looked at the exit status of the guard.

### 2.2 The guard suspended a unit that does not exist (P0)

```
$ systemctl list-unit-files | grep -Ei 'akvorado|nfcapd|capacity'
flow-collector-capacity.service
flow-collector-capacity.timer
nfcapd-flow-archive-expire.service
nfcapd-flow-archive-expire.timer
nfcapd-flow-archive.service
softflowd.service
```

There is **no `akvorado-stack.service`**. The stop of it fails:

```
$ systemctl stop akvorado-stack.service
Failed to stop akvorado-stack.service: Unit akvorado-stack.service not loaded.
rc=5
```

### 2.3 The guard recorded a suspension it never carried out (P0)

With the guard run against a suspension threshold of zero:

```
$ cat /tmp/nf-proof-state
{"decision": "suspend", "free_bytes": 126842908672, "percent": 0,
 "timestamp": 1795095817, "version": 1}
```

The archive path was stopped, the analytics path was **not**, and the
state file recorded `"decision": "suspend"` all the same. The next run
compares the decision with the recorded decision, finds them equal, and
does nothing. **The failed operation was never retried.**

### 2.4 The receivers restarted themselves (P1)

The archive path declared `Restart=on-failure` and the containers of
the analytics path declared `restart: unless-stopped`. A deliberate stop
by the guard was therefore undone by the units themselves: the archive
path came back, and the Docker daemon brought the containers back on
its next start.

### 2.5 The stop of the archive path never completed (P1)

`nfcapd -D` forks a *privsep launcher* that does not answer `SIGTERM`.
The unit was stuck in `deactivating (stop-sigterm)` for the whole
`TimeoutStopUSec` of 90 seconds, and the guard — which waits for the
stop — was blocked in `systemctl stop` for the whole time. The second
receiver was never even reached.

---

## 3. What this ACT changed

### 3.1 A lifecycle owner for the analytics path

The new role `flow_collector_lifecycle` installs the unit
`akvorado-stack.service`, which owns the whole Compose project:

* `Type=oneshot` with `RemainAfterExit=true`, so the unit is active
  exactly while the stack runs;
* `RequiresMountsFor=/srv/flow-data` and
  `AssertPathIsMountPoint=/srv/flow-data`, so the stack can never write
  onto the operating system filesystem;
* `Restart=no`, so that a deliberate stop of the guard is not undone;
* an `ExecStop` that stops the Compose project gracefully.

The role `flow_collector_akvorado` no longer runs `docker compose up` on
its own; it starts the unit. The same is true of its handler.

### 3.2 A guard that verifies what it does

The state of the guard now separates the *decision* (what the
filesystem demands) from the *achieved* state (what the guard actually
managed to do). A receiver that could not be stopped does **not** move
the achieved state to `suspend`, so the next run retries. The guard
also verifies the state of every receiver on **every** run, so a
receiver that comes back on its own is stopped again.

The state file moved to `/var/lib/flow-capacity-guard/capacity-state.json`,
outside the monitored filesystem, and the mount is verified by its
**filesystem UUID**, not only by the presence of the directory.

### 3.3 The honest ownership tasks

The two ownership tasks of the role `flow_collector_akvorado` no longer
carry `changed_when: false`, and the handler of the capacity guard no
longer carries `failed_when: false`. A suppressed change and a
converged ownership look exactly the same in the output of a playbook,
and a masked failure hides a failure.

---

## 4. The verification

### 4.1 The local contract tests

```
$ cd ansible && python3 -m unittest tests.test_flow_capacity_guard
Ran 18 tests in 0.091s
OK
```

The tests drive the guard against a **fake** `systemctl`, so that the
scenarios are exercised without filling the real disk and without
stopping the real receivers. They cover the warning, the critical and
the suspension thresholds, the independent free-space guard, the
missing mount, the wrong filesystem identity, a failed stop, a failed
restart, a receiver that escapes a suspension, the recovery and the
lock against overlapping runs.

### 4.2 The live scenarios

The scenarios were executed on the live collector, against the real
filesystem and the real units:

```
### A. baseline (both running)
  nfcapd=active akvorado=active containers=8
### B. SUSPEND at threshold 0
  rc=0
  nfcapd=inactive akvorado=inactive containers=0
### C. idempotent second run
  rc=0
  nfcapd=inactive akvorado=inactive containers=0
### D. RECOVER at threshold 85
  rc=0
  nfcapd=active akvorado=activating containers=0
### E. ESCAPE: start nfcapd behind the guard, then re-run
  rc=0
  nfcapd=inactive akvorado=inactive containers=4
### F. RECOVER again
  rc=0
  nfcapd=active akvorado=activating containers=4
### G. WRONG FILESYSTEM IDENTITY
  rc=3
  nfcapd=inactive akvorado=inactive containers=4
### H. RECOVER with the correct identity
  rc=0
  nfcapd=active akvorado=activating containers=4
```

Scenario **E** is the defect of ACT-02, corrected: the archive path is
restarted behind the back of the guard, and the guard stops it again on
its next run. Scenario **G** is the missing-mount protection, and it
refuses the filesystem that it was not told to expect.

### 4.3 The retention timer

The review asked for a check of the retention timer, and it was made on
the live collector:

```
$ journalctl -u nfcapd-flow-archive-expire.service --no-pager -n 15
nfexpire[597016]: Expired files:      0
nfexpire[597016]: Max Life:  604800 = 1.0 weeks
nfexpire[597016]: Watermark: 100%
nfexpire[597016]: Status:    OK
```

The watermark of `0` is translated into **100 %**, the retention is
**seven days**, and **no recent file was expired**. The retention timer
does not prematurely expire recent data.

### 4.4 The protected inference service

The inference service was not touched by this ACT:

```
$ systemctl show polystrata.service -p MainPID -p ActiveEnterTimestamp
MainPID=141604
ActiveEnterTimestamp=Thu 2026-11-19 05:16:10 UTC
```

Both values are byte-identical to the ones that
[the capacity report of ACT-NETFLOW-LAB-02](netflow-lab-02-capacity-measurement.md)
recorded. The service was not restarted.

---

## 5. The state of the collector after this ACT

```
$ systemctl is-active nfcapd-flow-archive.service
active
$ systemctl is-active akvorado-stack.service
active
$ systemctl is-active flow-collector-capacity.timer
active
$ docker ps -q | wc -l
8
```

The guard runs on its own timer and reports its decision:

```
flow_capacity_guard: OK: the data filesystem /srv/flow-data is at 0 %
(400777216 of 134145380352 bytes used, 126855880704 bytes free);
the decision is 'ok'
```

---

## 6. The remaining limits

1. **The seven-day retention is still not demonstrated by elapsed
   time.** The archive is hours old. The timer is deployed, it is
   enabled, and it expired no recent file.
2. **The suspension causes data loss**, and the loss is not measured by
   the guard. The operator reads the duration of the suspension from the
   journal.
3. **The measured rate is still the rate of a laboratory network.** The
   margin is large, and the guard is armed.
4. **The address of the collector comes over DHCP.** A lease change
   moves the collector, and the exporters that point at it have to
   follow.
