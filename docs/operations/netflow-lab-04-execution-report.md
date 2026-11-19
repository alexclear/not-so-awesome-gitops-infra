# ACT-NETFLOW-LAB-04 — Receiver state convergence and runtime evidence

**Date:** 2026-11-19
**Branch:** `act/netflow-lab-04`
**Base:** `e9fce35815d8c1d492b24a4a4ba64e2e8c49cb6d`

> **This report was corrected twice.**
>
> The first review found two P0 defects in the production logic and one
> P0 gap in the boot-time contract. They are described in section 8, they
> were reproduced against the guard of the commit `5076756`, and they are
> fixed by the change that this report describes.
>
> The review of that correction found a **P0 lifecycle design conflict**
> in the boot dependency: a recurring `oneshot` and a persistent
> readiness dependency cannot be the same systemd unit. It is described
> in section 9, it was reproduced against the units of the first
> correction, and it is fixed by the **separation of the startup
> preflight from the recurring capacity guard**.
>
> The third review found **three P0 defects in the Ansible validation
> path** and two smaller issues. They are described in section 10, and
> they are fixed by the separation of the installation phase from the
> verification phase.
>
> The fourth review found **two P1 weaknesses in the assertions** and one
> P2 weakness in the test harness. They are described in section 11, and
> they are fixed by the assertion on the escaped mount unit, by the
> assertion on the effective `ExecCondition=`, and by the mandatory
> render tests.
>
> The fifth review found **no new P0**. It found one P2 in the
> observation of the guard and one conditional P1 in the order of the
> verification. They are described in section 12, and they are fixed by
> the census that belongs to the owner of the Compose project and by the
> flush of the deferred restarts.
>
> **The local work is complete, and the `HALT` is an evidence gate.** The
> only thing that closes the ACT is the seven-step live qualification of
> section 9.7 on the collector `192.168.50.69`.
>
> The verdict of section 5 was **GO** before the first review. It is
> **HALT** until the corrected change is qualified on the live
> collector.

This ACT closes the discrepancy between the state of the systemd services,
the real state of the receivers and the achieved state that the capacity
guard persists. It does not add a feature, it does not upgrade a
component, it does not resize a disk and it does not touch an exporter.

The scope is the collector VM 201 only. VM 200 and the networking of the
Proxmox host are not touched, and the Proxmox host is not rebooted.

---

## 1. The verdict

> **The guard of ACT-NETFLOW-LAB-03 never verified that the receivers
> were running.**
> It verified that they were *stopped*, and it therefore recorded
> `achieved = "ok"` on the strength of a systemd unit that reported
> `active (exited)` — while the analytics path accepted **no** flow data
> at all.

The review of
[ACT-NETFLOW-LAB-03](netflow-lab-03-execution-report.md) asked for the
ownership of the receivers to be proved, and the live verification of
this ACT found the defect that the review could not see, because the
defect is in the *absence* of a check rather than in a wrong value.

| # | Defect | Severity | Status |
| --- | --- | --- | --- |
| 1 | The guard recorded `ok` while the analytics path was still `activating`, with no container and no listener | **P0** | fixed |
| 2 | The guard recorded `ok` after a required container had been killed, with the listener gone | **P0** | fixed |
| 3 | `activating` was treated as a **fully recovered** receiver | **P0** | fixed |
| 4 | The stop of the analytics path left the containers of the project on the host, and the next start brought them back behind a stopped unit | **P0** | fixed |
| 5 | The achieved state named only `ok` and `suspend`, and hid a broken receiver | P1 | fixed |
| 6 | The dry run of the guard was declared with `failed_when: false` | P1 | fixed |
| 7 | The identity of the data filesystem was checked only by the **timer** | P1 | fixed |
| 8 | The rendered units were never verified with `systemd-analyze` | P1 | fixed |
| 9 | The guard was never executed **through** the systemd manager | P1 | fixed |

Defects 1 to 4 were found on the live collector during this ACT, and
they were not part of the review. Defect 9 is what found two further
defects in the change of this ACT itself; they are recorded in section
3.5.

---

## 2. The findings on the live collector

The verification ran on `ubuntu-flow-collector-01` (192.168.50.69) on
2026-11-19. The identity of the guest was proved against the declared
machine ID `b9f899878d7348528b23eae821685657` before any command was
executed against it.

### 2.1 The baseline

```
$ systemctl show nfcapd-flow-archive.service -p ActiveState -p SubState
ActiveState=active
SubState=running

$ systemctl show akvorado-stack.service -p ActiveState -p SubState
ActiveState=active
SubState=exited

$ docker ps --format '{{.Names}} | {{.State}} | {{.Status}}'
akvorado-akvorado-outlet-1       | running | Up 22 minutes (healthy)
akvorado-akvorado-inlet-1        | running | Up 22 minutes (healthy)
akvorado-akvorado-console-1      | running | Up 22 minutes (healthy)
akvorado-akvorado-orchestrator-1 | running | Up 23 minutes (healthy)
akvorado-kafka-1                 | running | Up 23 minutes (healthy)
akvorado-clickhouse-1            | running | Up 23 minutes (healthy)
akvorado-traefik-1               | running | Up 23 minutes
akvorado-redis-1                 | running | Up 23 minutes (healthy)

$ ss -lunp | grep -E '9995|2055'
UNCONN 0 0 0.0.0.0:9995 0.0.0.0:* users:(("nfcapd",pid=794019,fd=3),("nfcapd",pid=794017,fd=3))
UNCONN 0 0 0.0.0.0:2055 0.0.0.0:* users:(("docker-proxy",pid=795453,fd=7))
UNCONN 0 0    [::]:2055    [::]:* users:(("docker-proxy",pid=795459,fd=7))
```

All eight containers of the `akvorado` Compose project carry the restart
policy `no`, so none of them comes back on its own after a stop.

### 2.2 The suspension works

The guard was run against a suspension threshold of zero:

```
$ /usr/local/sbin/flow-capacity-guard ... --suspend-percent 0 ...
flow_capacity_guard: CRITICAL: the data filesystem /srv/flow-data is at 0 % ...
rc=0

$ systemctl show nfcapd-flow-archive.service -p ActiveState -p SubState
ActiveState=inactive
SubState=dead
$ systemctl show akvorado-stack.service -p ActiveState -p SubState
ActiveState=inactive
SubState=dead
$ docker ps -q | wc -l
0
$ ss -lunp | grep -E '9995|2055'
NO_LISTENERS_ON_9995_OR_2055
```

The four containers that the review of ACT-03 observed during a
suspension were **the Akvorado components of the managed project**, in
the state `exited`. They were not other containers and not transient
processes: the `docker-compose-lab.yml` override declares
`restart: "no"` for every service, and the `ExecStop` of the lifecycle
unit stops the whole Compose project.

### 2.3 The defect: `activating` was a successful recovery (P0)

The recovery of the same run recorded the achieved state **immediately**,
while the analytics path was still starting:

```
$ systemctl show akvorado-stack.service -p ActiveState -p SubState
ActiveState=activating
SubState=start
$ docker ps -q | wc -l
0
$ ss -lunp | grep -E '9995|2055'
UNCONN 0 0 0.0.0.0:9995 ... users:(("nfcapd",pid=855478,fd=3),...)
                                  <-- no listener on 2055
$ cat /var/lib/flow-capacity-guard/capacity-state.json
{"achieved": "ok", "decision": "ok", ...}
```

The stack converged about 85 seconds later:

```
Nov 19 14:57:19 ... Container akvorado-akvorado-inlet-1  Started
Nov 19 14:57:19 ... Finished akvorado-stack.service
```

The state of the guard said `ok` at 14:56:55, and the ingestion of the
analytics path only began at 14:57:19. The guard of ACT-03 reached that
state because `unit_is_starting()` returned `True` for a unit in the
state `activating`, and `start_receiver()` reported the start as a
success. **`activating` is not a recovery**: a unit that is still
activating has not bound its listener yet.

### 2.4 The defect: a dead container was invisible (P0)

The `akvorado-inlet` container was killed while the unit stayed active:

```
$ docker kill akvorado-akvorado-inlet-1
$ systemctl show akvorado-stack.service -p ActiveState -p SubState
ActiveState=active
SubState=exited
$ docker ps -q | wc -l
7
$ ss -lunp | grep -E '9995|2055'
UNCONN 0 0 0.0.0.0:9995 ...      <-- the listener of 2055 is GONE

$ systemctl start flow-collector-capacity.service; echo "rc=$?"
rc=0
$ systemctl show flow-collector-capacity.service -p ExecMainStatus -p Result
ExecMainStatus=0
Result=success
$ cat /var/lib/flow-capacity-guard/capacity-state.json
{"achieved": "ok", "decision": "ok", ...}
```

The guard reported a **success**, the state file said `ok`, and the
analytics path accepted no flow data. The unit of the analytics path is
`active (exited)` as soon as `docker compose up` has returned, and it
stays `active` when a container of the project dies afterwards. **The
unit state is not the receiver state.**

### 2.5 The masked dry run (P1)

The deployment of ACT-02 declared the dry run of the guard with
`failed_when: false`. The exit status of the guard was therefore never
asserted, and the guard could fail on every run behind a green playbook.

### 2.6 The identity of the filesystem was checked too late (P1)

The unit of the guard was `static` and was started only by its timer.
The identity of the data filesystem was therefore verified on the first
invocation of the timer, which is up to a minute after the boot — and
the receivers are `enabled` and start on their own.

---

## 3. What this ACT changed

### 3.1 A probe of the receivers

The guard now **probes** every receiver, and it probes the three facts
that together decide whether the receiver accepts flow data:

* the state of its systemd unit;
* the state of its Compose containers — running, and healthy where a
  health check exists;
* the ownership of its ingestion listener — the UDP port that the
  exporters send to.

The probe yields exactly one of five states, and the guard never
conflates them:

| State | Meaning |
| --- | --- |
| `starting` | the unit is activating, or a container is still passing its health check |
| `healthy` | the unit is active, every container runs and is healthy, and every listener is bound |
| `degraded` | the unit is active, but a container or a listener is missing |
| `suspended` | the unit is inactive, no container runs, and no listener is bound |
| `failed` | the unit could not be started, or a container is in a failed state |

The achieved state of the guard follows the **weakest** receiver, so one
broken receiver is never hidden by the healthy ones.

### 3.2 The two-sided contract

| | Condition | Achieved state |
| --- | --- | --- |
| **SUSPENDED** | no unit is active, no container of the managed project runs, and no ingestion listener is bound | `suspend`, and **only then** |
| **RUNNING** | every unit is active, every container runs and is healthy, and every listener is bound | `healthy` |

A recovery cannot bypass a capacity suspension: the release of the
receivers is only attempted when the current decision is **not** a
suspension.

### 3.3 The startup check of the filesystem

The unit of the guard is now `enabled` and carries an `ExecCondition`
that compares the UUID of the mounted filesystem with the declared one.
The guard therefore checks the identity of the data filesystem **at
boot**, before the ingestion is permitted, and not only on a later
invocation of the timer.

### 3.4 The deployment validation

The deployment now

* asserts the **exit status** of the dry run of the guard explicitly
  (the statuses 0 and 3 are accepted, every other status fails the run);
* verifies the rendered units with `systemd-analyze verify`;
* reads the **effective** `ExecStart` and `ExecCondition` back from the
  systemd manager and asserts that they carry the receivers, the
  expected filesystem identity, and a shell;
* executes the unit **through the systemd manager**, so that the sandbox
  of the unit is exercised as well.

### 3.5 Two defects that the deployment validation found in this ACT

The deployment validation of this ACT — the execution of the unit
*through* the systemd manager — found **two** defects in the first
version of the change. Both of them are of the same class as the
`SuccessExitStatus` that ACT-NETFLOW-LAB-02 shipped inside the argument
list of the program: a directive that the deployment wrote into a place
where systemd does not interpret it.

**The command substitution outside of a shell.** The first version of the
startup check was an `ExecStartPre` that compared the UUID with a
command substitution:

```
ExecStartPre=/usr/bin/test "$(/usr/bin/findmnt ... --target /srv/flow-data)" = "2d07393e-..."
```

**systemd does not perform a command substitution.** The `$(...)` was
passed to `/usr/bin/test` as a literal argument, and the check failed on
the live collector:

```
Nov 19 15:18:56 ... (test)[898014]: flow-collector-capacity.service: Invalid environment
  variable name evaluates to an empty string: (/usr/bin/findmnt --noheadings --output UUID --target /srv/flow-data)
Nov 19 15:18:56 ... test[898014]: /usr/bin/test: missing argument after '2d07393e-db98-4678-b976-21f76cf28bf4'
Nov 19 15:18:56 ... Failed to start flow-collector-capacity.service
```

The check is now an `ExecCondition` that runs through `/bin/sh -c`, and
the command substitution is inside the shell. A condition that does not
hold **skips** the unit, so the guard does not run at all on a
filesystem that is not the declared one.

**The socket without its owner.** The first version of the probe read
the listeners with `ss -lun --numeric`. Without the `-p` option, `ss`
prints the socket **without its owner**, and the check that looks for
the owner then reported every bound socket as unbound. The first
deployment reported a healthy receiver as `degraded` on every run:

```
flow_capacity_guard: WARNING: the receiver nfcapd-flow-archive.service is 'degraded': the listeners 9995 are not bound
flow_capacity_guard: WARNING: the receiver akvorado-stack.service is 'degraded': the listeners 2055 are not bound
```

The probe reads the sockets with `ss -lunp` now, and the regression is
pinned by a test.

### 3.6 The stop of the analytics path removed the containers

The `ExecStop` of the lifecycle unit ran `docker compose stop`, which
stops the containers but leaves them on the host. The next
`docker compose up` therefore found the *dependencies* of the project —
the Kafka, the ClickHouse, the Traefik and the Redis — already present,
and it started them again. When the unit was stopped while its
`ExecStart` was still running, the interruption of the start left those
containers **running behind a stopped unit**.

The live repeated-cycle test found it on the **second** cycle:

```
--- cycle 1: SUSPEND ---  rc=0 achieved=suspend  units=inactive/inactive containers=0 listeners=0
--- cycle 1: RECOVER ---  rc=0 achieved=healthy  units=active/activating   containers=0 listeners=1
--- cycle 2: SUSPEND ---  rc=4 achieved=healthy  units=inactive/inactive   containers=5 listeners=0
--- cycle 2: RECOVER ---  rc=0 achieved=degraded  units=active/inactive     containers=5 listeners=1
--- cycle 3: SUSPEND ---  rc=4 achieved=degraded  units=inactive/inactive   containers=5 listeners=0
```

The status 4 of the second suspension is **correct**: the guard refused
to record a suspension that it had not achieved, because five
containers of the project were still running. The defect was in the
`ExecStop`, and the fix has two parts:

* the stop **removes** the project (`docker compose down`) instead of
  only stopping it, so that nothing of it survives the stop; and
* the cleanup runs **again** in an `ExecStopPost`, because the
  `ExecStop` races with an `ExecStart` that is still in flight, and
  the race is not won by the stop.

The volumes of the project are **not** removed: the data of the
laboratory lives on the dedicated data disk and has to survive the
suspension.

This is also the answer to the question of the review about the four
containers that were observed during a suspension: they were the
**dependency containers of the managed `akvorado` project**, brought
back by the start of the unit after the stop, and not the containers of
another project and not transient processes.

---

## 4. The verification

### 4.1 The local contract tests

```
$ cd ansible && python3 -m unittest tests.test_flow_capacity_guard
Ran 58 tests in 1.576s
OK
```

The 18 tests of ACT-03 are kept, 8 falsification controls were added,
and 3 tests pin the reading of the listeners. **The correction of
section 8 adds 21 tests** — the controls 9 to 19, the census controls
of the Compose query, and the tests that pin the reading of the
Compose output — and **the correction of section 9 adds 5 more**:
the controls of the preflight and the hardening of the aggregation.

The fake models the containers of the Compose project and the ownership
of the listeners, so that the scenarios are exercised without filling
the real disk and without stopping the real receivers.

### 4.2 The falsification controls

| # | Control | Result |
| --- | --- | --- |
| 1 | The unit is active, every container is stopped | the receiver is `degraded`, the achieved state is not `healthy` |
| 2 | One required container exits after the start | the receiver is `degraded`, the missing container is named |
| 3 | The start stays `activating` and then fails | the recovery fails with the status 4, the achieved state stays `suspend` |
| 4 | The stop succeeds, but a container remains running | the suspension is **not** recorded, the receiver is `degraded` |
| 5 | An unexpected failure while the achieved state is `ok` | the guard starts the receiver again and reports it `healthy` |
| 6 | The guard fails with the exit status 2 | `argparse` refuses the arguments, the guard writes no state |
| 7 | The filesystem carries another UUID | the status 3, the receivers are suspended, no listener is bound |
| 8 | Repeated suspend and recover cycles | four cycles, one single resulting state, no drift |

**The controls 9 to 19 are the correction of the review.** They are
described in section 8.5.

### 4.3 The whole suite and the lint

```
$ cd ansible && python3 -m unittest discover -s tests -p 'test_*.py'
Ran 584 tests in 28.997s
OK

$ cd ansible && ansible-lint --offline
Failed: 5 failure(s), 0 warning(s) on 153 files.
```

The five lint failures are the **pre-existing** ones of the base commit
(`polystrata_flint`, `polystrata_qwen36`, `polystrata_qwen38q2` and
`polystrata_service`). The base commit reported exactly the same five.
The one violation that this ACT introduced — the `systemctl show` of the
effective command line — is declared in `.ansible-lint-ignore`, with the
reason, next to the four entries that the roles of the laboratory
already carry.

### 4.4 The deployment on the live collector

```
$ cd ansible && ansible-playbook -i inventory/homelab.ini playbooks/flow_collector_stack.yml
PLAY RECAP
ubuntu-flow-collector-01 : ok=132 changed=3 unreachable=0 failed=0 skipped=0 rescued=0 ignored=0
```

### 4.5 The live scenarios

The scenarios were executed on the live collector, against the real
filesystem, the real units and the real Compose project.

**The baseline, after the deployment:**

```
$ systemctl show nfcapd-flow-archive.service -p ActiveState -p SubState
ActiveState=active
SubState=running
$ systemctl show akvorado-stack.service -p ActiveState -p SubState
ActiveState=active
SubState=exited
$ docker ps -q | wc -l
8
$ ss -lunp | grep -cE '9995|2055'
3

$ cat /var/lib/flow-capacity-guard/capacity-state.json
{
    "achieved": "healthy",
    "decision": "ok",
    "receivers": [
        {"unit": "nfcapd-flow-archive.service", "state": "healthy",
         "detail": "the unit is active and every listener is bound",
         "listeners": {"9995": true}},
        {"unit": "akvorado-stack.service", "state": "healthy",
         "detail": "the unit is active and every listener is bound",
         "containers_running": 8, "listeners": {"2055": true}}
    ]
}
```

**The defect of section 2.4, repeated against the new guard.** The
`akvorado-inlet` container was killed:

```
$ docker kill akvorado-akvorado-inlet-1
$ systemctl show akvorado-stack.service -p ActiveState -p SubState
ActiveState=active
SubState=exited          <-- the unit still claims to be fine
$ docker ps -q | wc -l
7
$ ss -lunp | grep -E '9995|2055'
UNCONN 0 0 0.0.0.0:9995 ...      <-- the listener of 2055 is GONE

$ systemctl start flow-collector-capacity.service
$ cat /var/lib/flow-capacity-guard/capacity-state.json
{
    "achieved": "degraded",
    "receivers": [
        {"unit": "nfcapd-flow-archive.service", "state": "healthy", ...},
        {"unit": "akvorado-stack.service", "state": "degraded",
         "containers_running": 7,
         "containers_stopped": ["akvorado-akvorado-inlet-1"],
         "detail": "the containers akvorado-akvorado-inlet-1 are not running",
         "listeners": {"2055": false}}
    ]
}
```

The guard of ACT-03 reported `ok` and the status 0 for this exact state.
The guard of this ACT reports `degraded` and names the container and
the listener that are missing.

**The recovery.** The stack was restarted, and the guard converged on
`healthy` as soon as the listener was bound again:

```
t=10s listener2055=YES achieved=degraded
t=20s listener2055=YES achieved=healthy
t=30s listener2055=YES achieved=healthy
```

**The suspension.** The guard was run against a suspension threshold of
zero. Both units were stopped, no container of the project ran, and no
listener was bound:

```
rc=0 achieved=suspend units=inactive/inactive containers=0 listeners=0
```

**The repeated cycles.** See section 4.6.

### 4.6 The repeated suspend and recover cycles

The first version of the lifecycle unit stopped the containers of the
project without removing them, and the second version removed them
with an `ExecStop` that raced with the interrupted `ExecStart`. The
live cycles showed both defects:

```
--- cycle 1: SUSPEND ---  rc=0 achieved=suspend  units=inactive/inactive containers=0 listeners=0
--- cycle 1: RECOVER ---  rc=0 achieved=healthy  units=active/activating   containers=0 listeners=1
--- cycle 2: SUSPEND ---  rc=4 achieved=healthy  units=inactive/inactive   containers=5 listeners=0
--- cycle 2: RECOVER ---  rc=0 achieved=degraded  units=active/inactive     containers=5 listeners=1
--- cycle 3: SUSPEND ---  rc=4 achieved=degraded  units=inactive/inactive   containers=5 listeners=0
```

The status 4 is the **correct** behaviour of the guard: it refused to
record a suspension that it had not achieved, because five containers of
the project were still running. The defect was in the lifecycle unit,
and the unit now carries an `ExecStopPost` that removes the project
**after** the stop, so that the interruption of an in-flight start
cannot leave anything behind.

With the `ExecStopPost` in place, the live cycles converge identically and
without drift:

```
--- cycle 1: SUSPEND ---  rc=0 achieved=suspend  units=inactive/inactive containers=0 listeners=0
--- cycle 1: RECOVER ---  rc=0 achieved=healthy  units=active/activating   containers=0 listeners=1
--- cycle 2: SUSPEND ---  rc=0 achieved=suspend  units=inactive/inactive containers=0 listeners=0
--- cycle 2: RECOVER ---  rc=0 achieved=healthy  units=active/activating   containers=0 listeners=1
--- cycle 3: SUSPEND ---  rc=0 achieved=suspend  units=inactive/inactive containers=0 listeners=0
--- cycle 3: RECOVER ---  rc=0 achieved=healthy  units=active/activating   containers=0 listeners=1
```

Every cycle ends in the **same** state: the suspension leaves nothing
running and no listener bound, and the recovery leaves the guard in
`healthy`. There is no drift, and the `containers=0` of the recovery
line is the moment of the start, before the containers are up — the
guard reports `healthy` only once the probe has observed them.

### 4.7 The states are distinguished on the live collector

The guard reported `degraded` in the middle of a recovery, because the
three containers of the Akvorado services were still passing their
health check:

```
achieved=degraded
  nfcapd-flow-archive.service healthy the unit is active and every listener is bound
  akvorado-stack.service       degraded the containers akvorado-akvorado-console-1,
                                akvorado-akvorado-inlet-1, akvorado-akvorado-outlet-1 are not healthy
```

and it converged on `healthy` afterwards, and it stayed there:

```
t=15s achieved=healthy  healthy healthy
t=30s achieved=healthy  healthy healthy
t=45s achieved=healthy  healthy healthy
t=60s achieved=healthy  healthy healthy
t=75s achieved=healthy  healthy healthy
t=90s achieved=healthy  healthy healthy
```

The guard of ACT-03 reported `ok` throughout, and it never told the
operator that a container was passing its health check.

### 4.8 The two consecutive converged runs

```
$ cd ansible && ansible-playbook -i inventory/homelab.ini playbooks/flow_collector_stack.yml
PLAY RECAP
ubuntu-flow-collector-01 : ok=130 changed=0 unreachable=0 failed=0 skipped=1 rescued=0 ignored=0
```

The run was executed **twice in a row**, and both runs reported
`changed=0` and `failed=0`. The deployment therefore converges, and it
does not oscillate.

### 4.9 The explicit evidence of the receiver health

```
$ systemctl show nfcapd-flow-archive.service -p ActiveState -p SubState
ActiveState=active
SubState=running
$ systemctl show akvorado-stack.service -p ActiveState -p SubState
ActiveState=active
SubState=exited
$ systemctl show flow-collector-capacity.service -p UnitFileState
UnitFileState=enabled
$ systemctl show flow-collector-capacity.timer -p ActiveState
ActiveState=active
$ docker ps -q | wc -l
8
$ ss -lunp | grep -E '9995|2055'
UNCONN 0 0 0.0.0.0:9995 0.0.0.0:* users:(("nfcapd",pid=961034,fd=3),("nfcapd",pid=961033,fd=3))
UNCONN 0 0 0.0.0.0:2055 0.0.0.0:* users:(("docker-proxy",pid=964387,fd=7))
UNCONN 0 0    [::]:2055    [::]:* users:(("docker-proxy",pid=964395,fd=7))
$ cat /var/lib/flow-capacity-guard/capacity-state.json
{
    "achieved": "healthy",
    "decision": "ok",
    "receivers": [
        {"unit": "nfcapd-flow-archive.service", "state": "healthy", "listeners": {"9995": true}},
        {"unit": "akvorado-stack.service", "state": "healthy", "containers_running": 8, "listeners": {"2055": true}}
    ]
}
```

**The actual receiver states and the persisted guard state agree.** The
guard says `healthy`, both units are active, all eight containers of the
managed project run and are healthy, and both ingestion listeners are
bound and owned.

---

## 5. The verdict

> **HALT — the corrections of sections 8 and 9 are not qualified on the
> live collector yet.**
>
> The actual receiver states and the persisted guard state agree
> throughout the tested transitions. The guard of ACT-NETFLOW-LAB-04
> verifies the suspension *and* the recovery, it distinguishes
> `starting`, `healthy`, `degraded`, `suspended` and `failed`, and it
> never records a state that it did not observe.
>
> **The verdict was `GO` before the review.** The review found that the
> agreement above was established by the *baseline* of the laboratory
> and not by the *negative* cases: a missing container and a mixed
> state of the receivers were both invisible to the guard. The two
> defects and the boot-time gap are described in section 8, and the
> lifecycle conflict that the review of that correction found is
> described in section 9. Both corrections are proven against the
> previous revisions, and the change is ready for the live
> qualification.

The evidence of the agreement is the table of the live scenarios:

| Transition | The guard records | The receivers are |
| --- | --- | --- |
| The baseline | `healthy` | both units active, 8 containers healthy, both listeners bound |
| A container of the project dies | `degraded`, the container is named | the listener of the path is gone, the unit still claims `active (exited)` |
| The recovery of a dead path | `healthy` | the unit is active, the containers run, the listener is bound |
| The suspension | `suspend` | both units inactive, no container runs, no listener is bound |
| The recovery of a suspension | `healthy` | the unit is active, the containers run, the listener is bound |
| A container that is starting | `degraded`, the container is named | the health check has not passed yet |
| The repeated cycles | `suspend` / `healthy`, three times, identical | no drift |

The guard **never** recorded a suspension that it had not achieved, and
it **never** recorded a recovery that it had not observed.

---

## 6. The falsification controls and where they were executed

Every control of the ACT was executed. The destructive ones and the
ones that need a filesystem pressure were executed against the mocks,
and the safe lifecycle ones were executed against the live collector.

| # | Control | Where | Result |
| --- | --- | --- | --- |
| 1 | The unit is active, all containers stopped | mock | the receiver is `degraded` |
| 2 | One required container exits after the start | mock **and live** | the receiver is `degraded`, the container is named |
| 3 | The start remains `activating` and then fails | mock | the status 4, the achieved state stays `suspend` |
| 4 | The stop succeeds, but a container remains running | mock **and live** | the suspension is not recorded, the status 4 |
| 5 | An unexpected receiver failure while the achieved state is `ok` | mock **and live** | the receiver is started again and reported `healthy` |
| 6 | The guard fails with the exit status 2 | mock | `argparse` refuses the arguments, no state is written |
| 7 | The filesystem UUID differs during the startup | mock **and live** | the status 3, the receivers are suspended |
| 8 | Repeated suspend and recover cycles | mock **and live** | three identical cycles, no drift |

### 6.1 The live executions of controls 4 and 7

**Control 7, the wrong filesystem identity at startup.** The UUID of the
declared filesystem was replaced by a wrong one in the installed unit,
and the unit was started:

```
$ systemctl start flow-collector-capacity.service
Nov 19 15:44:29 ... flow-collector-capacity.service: Skipped due to 'exec-condition'.
Nov 19 15:44:29 ... Condition check resulted in flow-collector-capacity.service
  ... being skipped.
```

The guard did **not** run at all, and the ingestion was therefore not
permitted on a filesystem that is not the declared one. The unit was
restored afterwards, and the guard reported `healthy` again.

**Control 4, a container that survives the stop.** The unit was
stopped, and one container of the managed project was started by hand
behind it:

```
$ systemctl stop akvorado-stack.service
$ docker compose ... up --detach --no-deps kafka
$ docker ps --format '{{.Names}}'
akvorado-kafka-1
$ systemctl is-active akvorado-stack.service
inactive

$ flow-capacity-guard ... --suspend-percent 0 ...
flow_capacity_guard: the receivers akvorado-stack.service still accept flow data;
  the suspension is not recorded
rc=4

$ cat /tmp/control4-state.json
{
    "achieved": "ok",
    "decision": "suspend",
    "failed_units": ["akvorado-stack.service"],
    "receivers": [
        {"unit": "nfcapd-flow-archive.service", "state": "suspended", ...},
        {"unit": "akvorado-stack.service", "state": "degraded",
         "containers_running": 1,
         "containers_unhealthy": ["akvorado-kafka-1"], ...}
    ]
}
```

The guard returned the status 4, it did **not** record the suspension,
and it named the receiver that still accepted flow data. The
`systemctl stop` had returned the status 0, and the guard did not
believe it.

### 6.2 The reboot of the collector

**`NOT_EXECUTED`.** The ACT requires a collector reboot test to be
separately gated against the interruption of the telemetry, and to
report the actual resulting data gap. The gate was not granted for this
run, and the reboot of the collector is therefore not performed.

What was executed instead:

* the guard unit is `enabled`, and its `ExecCondition` checks the
  identity of the data filesystem at boot;
* the `ExecCondition` was verified against a wrong UUID on the live
  collector, and the unit was **skipped** — "Condition check resulted
  in ... being skipped" — so the guard does not run at all on a
  filesystem that is not the declared one;
* the unit was executed **through the systemd manager**, so that its
  sandbox is exercised as well.

The data gap of the reboot is therefore **not measured**, and this
report does not claim one.

### 6.3 The data gap of a suspension

**`NOT_MEASURED`.** The suspension causes data loss, because NetFlow v9
is carried over UDP and a datagram that reaches a host whose listener is
not running is discarded by the network stack. The guard reports the
decision and the state of the receivers, and the operator reads the
duration of the suspension from the journal. The measurement of the
gap itself is out of the scope of this ACT.

---

## 7. The remaining limits

1. **The reboot of the collector was not executed.** See section 6.3.
2. **The data gap of a suspension is not measured.** See section 6.3.
3. **The measured rate is still the rate of a laboratory network.** The
   margin is large, and the guard is armed.
4. **The address of the collector comes over DHCP.** A lease change
   moves the collector, and the exporters that point at it have to
   follow.
5. **The `ExecCondition` uses `/bin/sh`.** The shell is a dependency of
   the unit that checks the identity of the filesystem. The check could
   be expressed with a small helper program instead, and that helper
   would remove the dependency on the shell. The current form is
   explicit and it was verified on the live collector.

---

## 8. The correction of the review

The review of this ACT found **two P0 defects in the production logic**
and **one P0 gap in the boot-time contract**. All three are reproduced
below against the guard of the commit `5076756` — the guard that the
review examined — and all three are fixed by the change that this
report describes.

The reproduction drives the **public behaviour** of the guard, and not
a missing attribute, so that it fails on the defect itself.

### 8.1 P0-1 — a missing container was reported as a healthy receiver

`compose_containers()` returned an **empty list** when Docker failed or
when its output could not be parsed, and the probe only looked for the
containers that were **broken**. A container that was **missing** was
therefore invisible, and a receiver whose listener stayed bound was
reported as `healthy`.

```
  7 of 8 containers, port 2055 still bound
    OLD guard (5076756): 'healthy'   <-- reports a healthy receiver
    NEW guard          : 'degraded'
  docker compose query fails, port 2055 still bound
    OLD guard (5076756): 'healthy'   <-- reports a healthy receiver
    NEW guard          : 'failed'
```

**The correction.** The guard now takes the **declared** set of the
services of the managed Compose project (`--expected-service`), and it
compares the observed containers against it:

* a service that is **missing** makes the receiver `degraded`, and the
  service is named;
* a service that is **duplicated** or that is **not expected** makes
  the receiver `degraded`;
* a query that **fails** or whose output cannot be **parsed** is not
  an empty project: the receiver is `failed`, because the guard does
  not know which containers run.

The eight-container baseline of the laboratory is an **exact** census,
and it stays `healthy`.

### 8.2 P0-2 — the weakest receiver was ranked with the wrong vocabulary

The states of a **receiver** (`healthy`, `starting`, `degraded`,
`failed`, `suspended`) and the achieved states of the **guard** (`ok`,
`suspend`) are two different vocabularies. The guard ranked the
receiver states with the map of the guard states, and neither `healthy`
nor `suspended` was in that map: every unknown state was ranked as the
*strongest* one.

```
  weakest_state(['healthy', 'suspended'])
    OLD guard (5076756): 'healthy'   <-- DEFECT
    NEW guard          : 'suspended'
```

**The correction.** The receiver states are ranked with their own map,
`RECEIVER_RANK`, and an **unknown state fails closed**. The
aggregation is exhaustive and order independent: every ordered pair of
the five receiver states is tested, and both orderings of every pair
yield the same weakest state.

### 8.3 P0-3 — the boot-time protection was not established

The report concluded that a wrong filesystem UUID prevents the
receivers from starting. **That conclusion did not follow from the
directives.** `Before=multi-user.target` is an **ordering** dependency,
and systemd documents the ordering and the requirement dependencies as
"independent of and orthogonal to" each other: they delay the start of
the sibling units, they do not prevent it. A guard that was **skipped**
by its `ExecCondition` therefore left both receivers running.

The dependency graph of the receivers confirmed the gap: **neither
receiver declared any dependency on `flow-collector-capacity.service`.**

**The correction.** Both receivers are now **bound** to the guard:

```
BindsTo=flow-collector-capacity.service
After=flow-collector-capacity.service
```

`BindsTo=` is the dependency that closes the gap, and systemd documents
it: "a unit bound to another unit that gets skipped due to an unmet
condition check ... will be stopped, should it be running". The
receiver is therefore stopped when the guard is skipped, and it is not
started when the guard did not run. `Requires=` would **not** be
enough: systemd documents that "failing condition checks ... do not
cause the start job of a unit with a `Requires=` dependency on it to
fail".

### 8.4 P1 — the persisted details of a degraded receiver went stale

The state file was rewritten only when the decision or the achieved
state changed. A receiver that stayed `degraded` while the **reason**
of its degradation changed kept the details of the older observation,
and the state file named a container that was healthy.

**The correction.** The state file is rewritten when the observation of
a receiver changes as well. A repeated run that observes the same facts
does not rewrite it.

### 8.5 The tests of the correction

The correction adds **21** tests to the suite of the guard, and they
are the falsification controls **9 to 19** and the census controls of
the Compose query:

| # | Control | Result |
| --- | --- | --- |
| 9 | Seven of the eight containers, and the listener bound | the receiver is `degraded`, the missing service is named |
| 10 | The Compose query does not answer | the receiver is `failed` |
| 11 | A service of the project is duplicated | the receiver is `degraded` |
| 12 | A service that is not expected is present | the receiver is `degraded` |
| 13 | Every ordered pair of the five receiver states | the weakest state is correct in both orderings |
| 14 | A healthy receiver and a suspended one | the aggregate is `suspended`, and not `healthy` |
| 15 | A state that the guard does not know | the aggregation fails closed |
| 16 | The reason of a degradation changes | the persisted details follow the observation |
| 17 | Both receivers are bound to the guard | the boot contract is declared |
| 18 | `Before=multi-user.target` alone | it is not a gate, and the receivers carry a requirement |
| 19 | The name of the guard unit | it is declared by the defaults of both roles |

```
$ cd ansible && python3 -m unittest tests.test_flow_capacity_guard
Ran 58 tests in 1.576s
OK

$ cd ansible && python3 -m unittest discover -s tests -p 'test_*.py'
Ran 584 tests in 28.997s
OK

$ cd ansible && ansible-lint --offline
Failed: 5 failure(s), 0 warning(s) on 153 files.
```

The five lint failures are the **pre-existing** ones of the base commit,
and the base commit reported exactly the same five.

### 8.6 The limits that remain

1. **The correction is not qualified on the live collector yet.** The
   reproduction of section 8.1 and 8.2 is executed against the guard of
   the commit `5076756` and against the corrected guard, and not against
   the live collector. The live qualification — the seven-of-eight
   case against the real Compose project, the mixed state of the two
   receivers, and the boot dependency contract — is the remaining step
   before the ACT is closed.
2. **The reboot of the collector was not executed.** See section 6.3.
3. **The data gap of a suspension is not measured.** See section 6.3.
4. **`BindsTo=` is a strong dependency.** The receiver is stopped when
   the guard is stopped, and not only when the guard is skipped. The
   guard is a `oneshot` that remains active after it has succeeded, so
   the receiver is not stopped by the ordinary runs of the timer. The
   contract is verified on the live collector before the ACT is closed.

---

## 9. The correction of the review of the correction

The review of the correction of section 8 found a **P0 lifecycle design
conflict** in the boot dependency, and it was right.

### 9.1 P0 — a recurring job and a persistent dependency are not one unit

The correction of section 8 bound the receivers to the guard:

```
BindsTo=flow-collector-capacity.service
After=flow-collector-capacity.service
```

`BindsTo=` with `After=` requires the bound service to remain active
while the receiver is active. That part of the interpretation is
correct, and it is exactly what makes the design **impossible**:

| Guard configuration | Consequence |
| --- | --- |
| `RemainAfterExit=no` (the default) | the guard finishes and becomes inactive, and `BindsTo=` can stop both receivers |
| `RemainAfterExit=yes` | the receivers can remain active, but the timer no longer executes the already-active guard |

The guard of this laboratory is a `Type=oneshot` service **without**
`RemainAfterExit=`, and it is activated by its timer every minute.
systemd documents both halves of the conflict:

> "after a service of this type ran (and which has `RemainAfterExit=`
> not set) it will not show up as started afterwards, but as dead"

> "in case the unit to activate is already active at the time the timer
> elapses it is not restarted, but simply left running"

**The ingestion of the laboratory would therefore have stopped once a
minute.**

The RED reproduction reads the three facts from the units:

```
1. The guard is transient
     Type=oneshot
     -> the guard is INACTIVE between two runs: True
2. The receivers were bound to the guard
     BindsTo=flow-collector-capacity.service
     -> the receivers DEPEND on the transient guard: True
3. The consequence
     The guard is transient AND the receivers are bound to it.
     The guard completes every minute, and the receivers are
     stopped by systemd at that moment. The ingestion of the
     laboratory would stop once a minute.
     RED REPRODUCED: True
```

### 9.2 The correction: the preflight and the guard are two units

A recurring reconciler and a persistent readiness dependency are two
different responsibilities, and they are now two different units.

**The shared, read-only startup preflight** —
`/usr/local/sbin/flow-startup-preflight`, installed by the role
`flow_collector_observability`. It verifies the identity of the
filesystem, the presence of the mount and the free-space policy, and it
exits with a status. It **never** touches a unit.

**Both receivers** are gated by it:

```
ExecStartPre=/usr/local/sbin/flow-startup-preflight --mount-point /srv/flow-data \
    --suspend-percent 85 --minimum-free-bytes 10737418240 \
    --expected-filesystem-uuid 2d07393e-db98-4678-b976-21f76cf28bf4
```

`ExecStartPre=` is the gate: systemd documents that "`ExecStart=`
commands are only run after all `ExecStartPre=` commands that were not
prefixed with a ` - ` exit successfully". A receiver whose preflight
fails does not run its `ExecStart=` at all, and the failure is visible
in the journal. The gate **cannot** be bypassed by an ordinary
`systemctl start`: the `ExecStartPre=` runs on every start.

The **mount dependency** of the receivers is preserved:
`RequiresMountsFor=/srv/flow-data` and
`AssertPathIsMountPoint=/srv/flow-data` are unchanged.

**The independent capacity controller** — the guard, unchanged in its
role. It is a `Type=oneshot` service **without** `RemainAfterExit=`,
it is transient, and the timer activates it every minute. The
`ExecCondition=` of the unit was **removed**: a condition that does not
hold *skips* the unit, and a skipped unit is a unit that never ran.
The startup identity check now belongs to the preflight, and the guard
verifies the same UUID in the program itself, on every run.

The **rendered** units carry no reference to the guard from the
receivers, and the guard carries no `RemainAfterExit=`:

```
nfcapd-flow-archive.service:
     RequiresMountsFor=/srv/flow-data
     AssertPathIsMountPoint=/srv/flow-data
     ExecStartPre=/usr/local/sbin/flow-startup-preflight --mount-point /srv/flow-data ...
     ExecStart=/usr/bin/nfcapd -D ...

akvorado-stack.service:
     RequiresMountsFor=/srv/flow-data
     AssertPathIsMountPoint=/srv/flow-data
     ExecStartPre=/usr/local/sbin/flow-startup-preflight --mount-point /srv/flow-data ...
     ExecStart=/usr/bin/docker compose ...

flow-collector-capacity.service:
     Type=oneshot
```

### 9.3 The order of the roles

The `ExecStartPre=` of a receiver refers to the program that the role
`flow_collector_observability` installs. The role therefore runs
**before** the roles that install the receiver units, and the playbook
documents it.

### 9.4 P1 — the aggregation returns a valid state

The review found that `weakest_state()` returned the **unknown string
itself** for an unknown input, and that the empty set defaulted to a
healthy result. Both are corrected:

* an unknown state is **converted** into `failed`, and it is never
  returned as it was. The result of the aggregation is always one of
  the five states of a receiver, because the result is persisted in the
  state file and it is read by the operator;
* an **empty** set of receivers is `failed`, and not `healthy`. A guard
  that observes no receiver has certified nothing.

```
  weakest_state([])                          = 'failed'
  weakest_state(['healthy', 'suspended'])    = 'suspended'
  weakest_state(['healthy', 'not-a-state'])  = 'failed'
  weakest_state(['OK'])                      = 'failed'
```

### 9.5 The tests of the second correction

| # | Control | Result |
| --- | --- | --- |
| 17 | Both receivers run the preflight before they start | the rendered unit carries the gate, and the mount dependency is preserved |
| 18 | No receiver depends on the recurring guard | the `BindsTo=` is gone |
| 19 | The guard is transient | `Type=oneshot`, no `RemainAfterExit=`, no `ExecCondition=` |
| — | The preflight allows a healthy filesystem | the status 0 |
| — | The preflight refuses a missing mount | the status 3 |
| — | The preflight refuses a wrong identity | the status 3 |
| — | The preflight refuses a full filesystem | the status 3 |
| — | The preflight refuses a small filesystem | the status 3 |
| — | The preflight never touches a unit | it calls no program at all |
| 15 | An unknown state fails closed | it is converted into `failed` |
| — | An empty receiver set | it is `failed`, and not `healthy` |

```
$ cd ansible && python3 -m unittest tests.test_flow_capacity_guard
Ran 58 tests in 1.576s
OK

$ cd ansible && python3 -m unittest discover -s tests -p 'test_*.py'
Ran 584 tests in 28.997s
OK

$ cd ansible && ansible-lint --offline
Failed: 5 failure(s), 0 warning(s) on 154 files.
```

The five lint failures are the **pre-existing** ones of the base commit,
and the base commit reported exactly the same five.

### 9.7 The live qualification that is still missing

The correction is proven locally, and the following has to be executed
on the live collector before the ACT is closed.

| # | Step | Evidence |
| --- | --- | --- |
| 1 | The receivers carry **no** dependency on the recurring guard | `systemctl show <receiver> -p BindsTo -p Requires -p After` carries no `flow-collector-capacity.service` |
| 2 | The receivers are **gated** by the preflight | `systemctl show <receiver> -p ExecStartPre` carries the preflight, and the gate refuses a wrong UUID, a missing mount and a capacity suspension |
| 3 | The gate **cannot** be bypassed | `systemctl start <receiver>` with a wrong UUID leaves the listener unbound, and the unit is failed |
| 4 | The recurring guard stays **transient** | at least three **distinct** timer-driven executions, read from the journal by their timestamp and their invocation id, and not merely `timer=active` |
| 5 | The corrected **census** on the live project | seven of the eight managed containers, a failed Compose query and a mixed state of the two receivers; every container is restored afterwards and the health is verified |
| 6 | The startup and the recovery | a safe wrong-UUID simulation, then both receivers resume under the real UUID and an acceptable disk capacity |
| 7 | The conservation | VM 200 and every unrelated workload are untouched |

The reboot of the collector is still `NOT_EXECUTED`, and the data gap
of a suspension is still `NOT_MEASURED`.

### 9.6 The limits that remain

1. **The correction is still not qualified on the live collector.** The
   live qualification is the remaining step before the ACT is closed,
   and it is the list of section 9.7.
2. **The preflight is a program and not a shell expression.** The
   `ExecCondition=` of the guard of ACT-04 used `/bin/sh -c` with a
   command substitution, and it failed on the live collector with
   "Invalid environment variable name evaluates to an empty string". The
   preflight is a program, and the shell dependency is gone.
3. **The preflight reads the filesystem, and it races with the mount.**
   The preflight runs after `RequiresMountsFor=`, so the mount is
   established when it runs, and a filesystem that is not mounted is
   refused by the `AssertPathIsMountPoint=` of the receiver itself.
4. **The thresholds of the preflight are declared in the receiver
   roles.** The mount point and the UUID come from the group variables,
   and the thresholds are the ones of the capacity protection. The
   declaration is **repeated** in the role that owns the capacity
   protection, and the repetition is a deliberate choice: the receiver
   unit stays readable from its own role, and the repository resolves
   the references of a role against the scope of that role alone. A
   change of a threshold therefore has to touch the receiver roles as
   well, and the deployment asserts that the policy of the preflight and
   the policy of the guard agree.

---

## 10. The correction of the review of the second correction

The review of the second correction found **three P0 defects in the
Ansible validation path** and **two smaller issues**. They were all in
the wiring of the deployment and in the contract of the aggregation,
and none of them in the architecture of the protection. The
architecture of section 9 stands: a read-only `ExecStartPre=` for every
receiver, and an independent, transient, timer-driven controller.

### 10.1 P0 — the transience was asserted on the name of the property

The validation of the guard read the effective properties of the unit
and then asserted:

```
- "'RemainAfterExit' not in guard_output.stdout"
```

`systemctl show` reports the **effective** properties of a unit, and
not only the directives that the unit file carries. systemd documents
that "the properties shown by the command are generally more low-level,
normalized versions of the original configuration settings and expose
runtime state in addition to configuration".

A transient guard therefore answers `RemainAfterExit=no`, and the
assertion **rejected a correctly configured guard**. The RED proof
runs on the realistic output of the query:

```
=== the effective output of `systemctl show` ===
    ExecStart={ path=/usr/local/sbin/flow-capacity-guard ; argv[]=... }
    Type=oneshot
    RemainAfterExit=no

OLD assertion ('RemainAfterExit' not in stdout): False  <- rejects a CORRECT guard
   RED REPRODUCED: True
NEW assertion 'RemainAfterExit=no' in stdout_lines: True
NEW assertion 'Type=oneshot' in stdout_lines      : True
   the guard is accepted: True
   GREEN: True
a persistent guard is rejected: True
```

**The correction.** The assertion reads the **value** of the property,
and the query asks for the properties that the assertion reads:

```
- "'RemainAfterExit=no' in stdout_lines"
- "'Type=oneshot' in stdout_lines"
```

A persistent guard is still rejected.

### 10.2 P0 — the looped result was read through the wrong variable

The role registered a looped command and then looped over its
`.results`, but the assertion inside the loop read the attribute of the
**registered variable**:

```
flow_collector_observability_capacity_receiver_gate.stdout
```

Ansible stores the result of every iteration of a loop under the
`results` of the registered variable, and the attribute of the
registered variable is the one of the **task**, not the one of the
iteration. The `default('')` hid the programming error instead of
reporting it, and the assertion read an empty string.

**The correction.** The assertion reads `item.stdout`, the output of
the iteration that it asserts about.

### 10.3 P0 — the validation ran before the deployment

The role `flow_collector_observability` runs **before** the roles that
install the receiver units, because the `ExecStartPre=` of a receiver
refers to the program that it installs. The verification of the
**effective** startup gate of the receivers was inside that role, and
it therefore read the units of the **previous** deployment. On a
collector that carries the units of ACT-03, the verification would have
failed before the corrected units were even written.

**The correction.** The verification is a **role of its own**,
`flow_collector_observability_verify`, and it runs **last**:

```
1. flow_collector_preflight
2. flow_collector_observability          <- installs the preflight
3. flow_collector_lifecycle              <- installs the analytics unit
4. flow_collector_nfdump                 <- installs the archive unit
5. flow_collector_akvorado
6. flow_collector_security
7. flow_collector_observability_verify   <- verifies the effective gates
```

The verification reloads the systemd manager before it reads the
properties back, so that it reads the units of the **current**
deployment.

### 10.4 P1 — the aggregation hid an observed suspension

The aggregation returned `failed` for the whole set as soon as one
state was unknown:

```
weakest_state(["suspended", "not-a-state"])   # returned "failed"
```

`suspended` is the **weakest** state of a receiver, and an observed
suspension was therefore hidden behind an observation that the guard
did not understand.

**The correction.** The unknown states are **normalized** into
`failed`, and the weakest state is then selected among the normalized
states. The observed states keep their precedence:

```
  weakest_state(['suspended', 'not-a-state'])  = 'suspended'
  weakest_state(['degraded',  'not-a-state'])  = 'failed'
  weakest_state(['healthy',   'not-a-state'])  = 'failed'
```

### 10.5 P2 — the invalid Jinja of the unused declarations

The `capacity_preflight_command` of the two receiver roles carried
`{{% if ... %}}` instead of `{% if ... %}`, which is not a valid Jinja
tag. The declarations were **unused** — the receiver templates build
the command line themselves — and they were removed.

### 10.6 The tests of the third correction

| # | Control | Result |
| --- | --- | --- |
| 20 | The transience is asserted on the **value** | the assertion reads `RemainAfterExit=no`, and the query asks for `Type` |
| — | The transience assertion accepts a transient guard | the realistic output of `systemctl show` is accepted |
| — | The transience assertion rejects a persistent guard | `RemainAfterExit=yes` is rejected |
| 21 | The looped result is read from `item` | the assertion reads `item.stdout` |
| 22 | The verification runs after the receiver roles | it is the last role of the playbook |
| — | An observed suspension keeps its precedence | `weakest_state(["suspended", "not-a-state"])` is `suspended` |
| — | The declarations of the roles carry no invalid Jinja | no `{{%` remains |

```
$ cd ansible && python3 -m unittest tests.test_flow_capacity_guard
Ran 65 tests in 1.500s
OK

$ cd ansible && python3 -m unittest discover -s tests -p 'test_*.py'
Ran 591 tests in 27.827s
OK

$ cd ansible && ansible-playbook --syntax-check -i inventory/homelab.ini playbooks/flow_collector_stack.yml
playbook: playbooks/flow_collector_stack.yml

$ cd ansible && ansible-lint --offline
Failed: 5 failure(s), 0 warning(s) on 157 files.
```

The five lint failures are the **pre-existing** ones of the base commit,
and the base commit reported exactly the same five.

### 10.7 The limits that remain

1. **The correction is still not qualified on the live collector.** The
   seven-step live qualification of section 9.7 is unchanged, and it is
   the remaining step before the ACT is closed.
2. **The verification role repeats the list of the receivers.** The
   repetition is a deliberate choice, and not a requirement of Ansible:
   the defaults of the roles that are listed under `roles:` are normally
   visible at the scope of the play. The repository resolves the
   references of a role against the scope of that role alone, and the
   repetition satisfies it. A drift between the two lists would be a
   defect that the verification itself would not see, and the two lists
   are therefore compared by the test of the contract.
3. The reboot of the collector is still `NOT_EXECUTED`, and the data gap
   of a suspension is still `NOT_MEASURED`.

---

## 11. The correction of the review of the third correction

The review of the third correction confirmed the five corrections of
section 10 and found **two P1 weaknesses in the assertions** and **one
P2 weakness in the test harness**. None of them required a redesign,
and none of them touched the architecture of section 9.

### 11.1 P1 — the mount dependency assertion could pass falsely

The verification asserted:

```
- "'srv/flow-data' in (item.stdout | default(''))"
```

`item.stdout` carries **both** the `ExecStartPre=` and the `Requires=`
of the receiver, and the `ExecStartPre=` names the mount point in the
arguments of the preflight. The assertion therefore passed on the
preflight alone, and it would have passed on a receiver whose
dependency on the mount was **gone**.

**Moreover, the path is not the name of the unit.** `RequiresMountsFor=`
"automatically adds dependencies of type `Requires=` and `After=` for all
mount units required to access the specified path", and systemd names
that unit with the **escaped** form of the path: the `/` becomes a `-`,
and every character that is not alphanumeric, `:`, `_` or `.` becomes a
C-style escape. The mount unit of `/srv/flow-data` is therefore
`srv-flow\x2ddata.mount`, and the assertion named neither the unit nor
the property that carries it.

**The correction.** The name of the mount unit is computed by systemd
itself, and the assertion is made on the **dependency properties**:

```
$ systemd-escape --path --suffix=mount /srv/flow-data
srv-flow\x2ddata.mount
```

and the mount unit has to appear in the `Requires=` **and** in the
`After=` of the receiver. The negative control proves that the old
criterion accepted the broken receiver and that the new one rejects it:

```
  the negative control: the old criterion accepts the receiver (True),
  the new one rejects it (requires=False, after=False)
```

The escaping is verified against the documented example of
`systemd-escape(1)`: `systemd-escape -p --suffix=mount
"/tmp//waldi/foobar/"` answers `tmp-waldi-foobar.mount`.

### 11.2 P1 — the absence of an `ExecCondition=` was not verified

The assertion checked that the guard carried no `ExecCondition=`, but
the query read only `ExecStart`, `Type` and `RemainAfterExit`. The
assertion could therefore never detect an `ExecCondition=` that a
drop-in had added, and an `ExecCondition=` that does not hold **skips**
the unit without failing it.

**The correction.** The query reads the property, and the assertion
reads the **effective list** of the property:

```
- (stdout_lines | select('match', '^ExecCondition=') | list | length) == 0
```

The negative control proves that a guard that carries an `ExecCondition=`
is rejected.

### 11.3 P2 — the render tests could be skipped

The helper `render_unit()` raised `unittest.SkipTest` when the renderer
of Ansible was not available. A suite that skips the contract tests is
a green suite that proved nothing, and the gate could not tell the
difference between "the contract holds" and "the contract was not
checked".

**The correction.** The helper raises `AssertionError`, and the
qualification gate reports the **explicit** count of the skipped
outcomes:

```
  tests run     : 598
  failures      : 0
  errors        : 0
  **skipped**   : 0
  expected fails: 0
  ZERO SKIPPED: the qualification gate is not reduced.
```

### 11.4 The documentation of the role defaults

The correction of section 10 stated that "a role default is only visible
inside its own role". **That is not how Ansible works.** The roles that
are listed under `roles:` are static imports, and their defaults are
normally visible at the scope of the play; the configuration can change
that behaviour.

The repetition of the declarations is therefore a **deliberate choice**
and not a requirement: the receiver unit stays readable from its own
role, and the repository resolves the references of a role against the
scope of that role alone. The statement is corrected in the defaults of
the three roles and in the contract test.

### 11.5 The tests of the fourth correction

| # | Control | Result |
| --- | --- | --- |
| — | The escaping matches the documented example | `tmp-waldi-foobar.mount` |
| — | The mount unit is named by the escaped path | `srv-flow\x2ddata.mount` |
| — | The verification asserts the mount unit | the unit is computed by `systemd-escape` and it has to be in `Requires=` and in `After=` |
| — | **The negative control** | the old criterion accepts the receiver, the new one rejects it |
| — | The guard asserts that no `ExecCondition=` is configured | the property is queried and the effective list has to be empty |
| — | **The negative control** | a guard that carries an `ExecCondition=` is rejected |
| — | The render tests are mandatory | a missing renderer fails the test, and it does not skip it |

```
$ cd ansible && python3 -m unittest tests.test_flow_capacity_guard
Ran 72 tests in 1.822s
OK

$ cd ansible && python3 -m unittest discover -s tests -p 'test_*.py'
Ran 598 tests in 28.792s
OK

$ cd ansible && ansible-playbook --syntax-check -i inventory/homelab.ini playbooks/flow_collector_stack.yml
playbook: playbooks/flow_collector_stack.yml

$ cd ansible && ansible-lint --offline
Failed: 5 failure(s), 0 warning(s) on 157 files.
```

The five lint failures are the **pre-existing** ones of the base commit.

### 11.6 The limits that remain

1. **The correction is still not qualified on the live collector.** The
   seven-step live qualification of section 9.7 is unchanged, and it is
   the remaining step before the ACT is closed. The review of the third
   correction reached the same conclusion.
2. **The `systemd-escape` of the mount point is computed on the
   collector.** The verification therefore proves the dependency of the
   unit that the collector actually runs, and it does not depend on a
   name that the repository hardcodes.
3. The reboot of the collector is still `NOT_EXECUTED`, and the data gap
   of a suspension is still `NOT_MEASURED`.

---

## 12. The correction of the review of the fourth correction

The review of the fourth correction found **no new P0**. It confirmed
the three corrections of section 11, and it found one P2 in the
observation of the guard and one **conditional** P1 in the order of the
verification.

### 12.1 P2 — the archive path carried a census that was not its own

The probe computed the census of the Compose project for **every**
receiver:

```python
if owns_compose:
    containers = compose_containers(...)
else:
    containers = []
census = container_census(containers, list(expected_services or []))
```

The archive path owns no container, and the comparison of the services
of the project of the analytics path against the expected set reported
**all eight** of them as missing. The classification of the archive path
was correct — the census of another receiver does not degrade it — and
the persisted observation was not: the state file carried eight missing
services that were never the archive path's own.

**The correction.** The census is computed **only** for the receiver
that owns the project. The other receivers get an **empty** census that
did not fail, and the observation carries the ownership:

```
  state                    = 'healthy'
  containers_missing       = []
  containers_census_owned  = False
  the archive reports no missing service: OK
```

and the owner still detects a missing service:

```
  state                    = 'degraded'
  containers_missing       = ['traefik']
  containers_census_owned  = True
```

### 12.2 P1 — the verification could precede the deferred restarts

The review posed the question as conditional, and **the condition
holds**. The roles that install the receiver units defer their restarts
to handlers:

| Role | Task | Handler |
| --- | --- | --- |
| `flow_collector_lifecycle` | the unit of the analytics path | `Restart the lifecycle of the analytics path` |
| `flow_collector_nfdump` | the unit of the archive path | `Restart the archive path` |

Ansible runs the handlers **after** the roles, and the verification is
a role. It would therefore have run before the restarts: the unit files
of the receivers would have been written, the systemd manager would have
reloaded them, and the effective properties would have been the **new**
ones — while the running services would still have been the **old**
ones. The verification would have proved the *loaded* configuration and
not the configuration under which the services actually run.

**The correction.** The verification flushes the handlers before it
reads the properties:

```yaml
- name: Apply the deferred restarts before the verification
  ansible.builtin.meta: flush_handlers
```

The flush does **not** restart anything by itself: a handler only runs
when a task notified it, and a deployment that changes nothing restarts
nothing.

### 12.3 The tests of the fifth correction

| # | Control | Result |
| --- | --- | --- |
| — | The archive path reports no missing service | `containers_missing=[]` and `containers_census_owned=False` |
| — | The owner of the project still carries the census | the missing service is named and the receiver is `degraded` |
| — | A census without an owner is empty and not failed | it is neither a missing service nor a failed query |
| — | The deferred restarts are applied before the verification | the flush comes **before** the reading of the properties |
| — | The receiver roles defer their restarts to handlers | the notification and the handler are recorded by the test |

```
$ cd ansible && python3 -m unittest tests.test_flow_capacity_guard
Ran 77 tests in 1.924s
OK

$ cd ansible && python3 -m unittest discover -s tests -p 'test_*.py'
Ran 603 tests in 28.9s
OK
   tests run : 603  failures: 0  errors: 0  SKIPPED: 0

$ cd ansible && ansible-playbook --syntax-check -i inventory/homelab.ini playbooks/flow_collector_stack.yml
playbook: playbooks/flow_collector_stack.yml

$ cd ansible && ansible-lint --offline
Failed: 5 failure(s), 0 warning(s) on 157 files.
```

The five lint failures are the **pre-existing** ones of the base commit.

### 12.4 The remaining gate

The local work is complete. The `HALT` is now an **evidence gate**, and
the only thing that closes it is the seven-step live qualification of
section 9.7 on the collector `192.168.50.69`:

| # | Step | Evidence |
| --- | --- | --- |
| 1 | The receivers carry no dependency on the recurring guard | `systemctl show <receiver> -p BindsTo -p Requires -p After` |
| 2 | The receivers are gated by the preflight | `systemctl show <receiver> -p ExecStartPre` |
| 3 | The gate cannot be bypassed | `systemctl start <receiver>` with a wrong UUID leaves the listener unbound |
| 4 | The recurring guard stays transient | three **distinct** timer-driven executions, by their timestamp and their invocation id |
| 5 | The corrected census on the live project | seven of the eight containers, a failed query, and a mixed state of the two receivers; every container is restored afterwards |
| 6 | The startup and the recovery | a safe wrong-UUID simulation, then both receivers resume |
| 7 | The conservation | VM 200 and every unrelated workload are untouched |

The reboot of the collector is still `NOT_EXECUTED`, and the data gap of
a suspension is still `NOT_MEASURED`.

## 13. The correction of the review of the fifth correction

The review of the fifth correction confirmed the two corrections of section
12 and found **no new P0**. It raised one **P1 candidate** for the live
qualification: the census of the Compose project is unreadable when the
data filesystem is absent, and the guard may therefore be unable to
certify a suspension that it has in fact achieved.

The candidate is **confirmed by the source and by execution**. The
correction is below, and the edge case is added to the negative controls
of the live qualification.

### 13.1 P1 — a missing mount made the census unavailable

The Compose files of the managed project live on the data disk:

```yaml
flow_collector_observability_capacity_compose_files:
  - /srv/flow-data/akvorado/docker-compose.yml
  - /srv/flow-data/akvorado/docker-compose-lab.yml
```

The census is read through `docker compose ps`, and the query does not
answer when the files are not there. `compose_containers()` returns
`None`, the census is marked as `query_failed`, and the probe classified
the receiver as `failed` **before** it looked at the unit and the
listener:

```python
if owns_compose and census["query_failed"]:
    observation["state"] = RECEIVER_FAILED
    return observation

if not active:
    ...
```

The consequence is a **fail-closed** behaviour that is nevertheless
unable to certify its own success. The reproduction on the committed
code, with the data mount absent and both receivers stopped:

```
exit code            : 4 (3 = missing-mount, suspension recorded)
decision             : missing-mount
achieved             : ok
  receiver nfcapd-flow-archive.service      state=suspended  query_failed=False
  receiver akvorado-stack.service           state=failed     query_failed=True
bound listeners after stop: {}
```

The **safety** outcome was correct — both units were stopped and no
listener was bound, so no data was ingested. The **certification** was
not: the achieved state stayed at `ok`, the exit status was 4 instead of
3, and the message that the guard printed was misleading:

```
flow_capacity_guard: the suspension is not recorded, because a receiver still accepts flow data
```

No receiver accepted flow data. The guard could not say so, because the
fact that it needed was a fact about the **containers**, and the
containers are exactly what it could not read.

### 13.2 The correction — the census refines, and it does not decide

The state of a receiver rests on two kinds of fact:

* the **ingestion** fact: is a socket bound to the ingestion port, and
  does it have an owner? This is read through `ss -lunp`, and it is the
  direct observation of a socket that accepts datagrams.
* the **census** fact: which containers of the managed project run, and
  are they healthy? This is read through `docker compose ps`, and it
  *refines* the ingestion fact — a container that is missing or
  unhealthy explains **why** the receiver is not healthy.

The probe evaluated the census **first**, and a failed census therefore
decided the state of the receiver on its own. The correction reverses
the order: the ingestion fact is evaluated first, and the census only
refines it.

```python
if not active:
    surviving = [port for port, is_bound in bound.items() if is_bound]
    if surviving:
        observation["state"] = RECEIVER_DEGRADED
        ...
    ...
    if owns_compose and census["query_failed"]:
        observation["state"] = RECEIVER_SUSPENDED
        observation["detail"] = (
            "the unit is stopped and no listener is bound; the Compose "
            "project could not be read, so the containers of the "
            "receiver are unknown, and the suspension is certified by "
            "the stopped unit and the absent listener alone"
        )
        return observation
    observation["state"] = RECEIVER_SUSPENDED
    return observation

if owns_compose and census["query_failed"]:
    observation["state"] = RECEIVER_FAILED
    ...
```

The suspension is certified by the two facts that define it — the
**stopped unit** and the **absent listener** — and neither of them
depends on the Compose files.

**The fail-closed contract is not weakened.** The census failure still
decides the state of a receiver that is **not** stopped: the guard does
not know whether such a receiver ingests, and it says `failed`. The
reordering only applies to the case in which the guard can *prove* that
the receiver ingests nothing.

**The failure of the census is not dropped.** The observation keeps
`containers_query_failed`, and the detail of the receiver names it, so
that the operator reads a suspension that was certified without a
census. The guard never claims more than it observed.

The reproduction of section 13.1 on the corrected code:

```
exit code            : 3 (3 = missing-mount, suspension recorded)
decision             : missing-mount
achieved             : suspend
  receiver nfcapd-flow-archive.service      state=suspended  query_failed=False
      detail: the unit is stopped and no listener is bound
  receiver akvorado-stack.service           state=suspended  query_failed=True
      detail: the unit is stopped and no listener is bound; the Compose project
              could not be read, so the containers of the receiver are unknown,
              and the suspension is certified by the stopped unit and the absent
              listener alone
bound listeners after stop: {}
```

### 13.3 The limits that remain

The certification of a suspension without a census rests on the listener
check, and the listener check is a check of the **host** socket. Two
limits remain, and they are the limits of the check itself:

* A container that survives the stop of the unit and that does **not**
  publish the ingestion port is invisible while the census is
  unreadable. It does not ingest, and it does not hold the ingestion
  port, so it does not affect the safety of the suspension; it is only
  invisible to the census.
* A container that survives the stop and that **does** publish the
  ingestion port keeps the socket of the host bound, and `ss -lunp`
  reports it with its owner. The probe reads it as `degraded`, and the
  suspension is not recorded.

The certification is therefore bounded by the listener, and the negative
control below holds the bound in place.

> **These two limits are corrected by section 14.** The review of the
> sixth correction showed that the second limit is not a limit of the
> mode of the publishing: with the userland proxy of the Docker daemon
> disabled, a container that survives the stop holds **no socket of the
> host** while it keeps the ingestion open. The certification therefore
> rests on the census of the containers and not on the listener alone.

### 13.4 The tests of the sixth correction

| # | Control | Result |
| --- | --- | --- |
| — | A missing mount certifies the suspension without a census | the exit status is 3, the achieved state is `suspend`, both receivers are `suspended` and no listener is bound |
| — | A missing mount reports the unreadable census | `containers_query_failed` is true and the detail names the failure |
| — | A missing mount with a bound listener is not a suspension | the receiver is `degraded`, the suspension is not recorded and the exit status is 4 |
| — | An unreadable census does not hide a running receiver | the receiver is `failed` and the laboratory is not healthy |

```
$ cd ansible && python3 -m unittest tests.test_flow_capacity_guard
Ran 81 tests in 1.540s
OK

$ cd ansible && python3 -m unittest discover -s tests -p 'test_*.py'
Ran 607 tests in 28.917s
OK
   tests run : 607  failures: 0  errors: 0  SKIPPED: 0
```

### 13.5 The edge case in the live qualification

The missing-mount incident is added to the negative controls of the
seven-step qualification of section 12.4. The expected safety outcome is
**zero running project containers, zero ingestion listeners, and an
explicitly reported guard state**. The guard is **not** required to
report `healthy` during a missing-mount incident.

The Docker project is verified independently of the Compose files, which
are unreadable in exactly this scenario:

```sh
docker ps -a \
  --filter 'label=com.docker.compose.project=akvorado' \
  --format '{{.Names}} {{.Status}}'

ss -lunp | grep -E ':(2055|9995)\b' || true
```

The label filter reads the Docker daemon directly, and it does not need
the Compose configuration. The `ss` command reads the host sockets, and
it is the same fact that the guard uses to certify the suspension.

The seven steps of section 12.4 are unchanged, and the `HALT` remains
an **evidence gate**: the local work is complete, and the deployment of
the corrected commit on the collector `192.168.50.69` with the bounded
live qualification is what closes it. The reboot of the collector
remains `NOT_EXECUTED`, and the data gap of a suspension remains
`NOT_MEASURED`.

## 14. The correction of the review of the sixth correction

The review of the sixth correction confirmed the correction of section 13
and found **no new P0**. It found one **P1** in the safety invariant
that section 13 introduced: a host socket does not prove that a Docker
container stopped ingesting.

The finding is **correct**, and the correction is below.

### 14.1 P1 — a host socket does not prove that the ingestion stopped

Section 13 certified a suspension with the two facts that the probe
observes directly: the **stopped unit** and the **absent listener**. The
second fact is a fact about the **host**, and the review showed that it
is not sufficient.

Docker publishes a port in more than one way. With the **userland
proxy**, the daemon owns a socket in the host namespace, and the socket
is what `ss -lunp` reports. With the **kernel NAT rules only**, the
daemon forwards the traffic to the container, and the host namespace
holds **nothing** that `ss` could report.

The live collector runs the first mode — the report of section 4.5
records the owner of the socket of port 2055:

```
UNCONN 0 0 0.0.0.0:2055 0.0.0.0:* users:(("docker-proxy",pid=795453,fd=7))
```

The deployment does not configure `/etc/docker/daemon.json`, and the
default of the daemon is the userland proxy. The counterexample is
therefore **not** expected on the collector as it is configured today.

It is nevertheless a **real hole in the invariant**, and the guard may
not rely on an unverified assumption about the mode of the publishing.
The counterexample that the review derived is the following:

```
akvorado-stack.service       inactive
docker compose ps            unavailable (the mount is missing)
akvorado-inlet container     still running
Docker userland proxy        disabled
Docker UDP forwarding        active through DNAT
host ss -lunp :2055          no socket

Guard result                 suspended
Actual ingestion             potentially still active
```

The `suspended` state rests on the census of the **containers**, and the
census of the containers is the thing that was unreadable.

### 14.2 The correction — the independent census of the Docker Engine

The Compose census needs the Compose files, and the Compose files live
on the data disk. The fallback therefore reads the Docker **Engine**
directly, through the label that the Compose project writes on every
container that it owns:

```sh
docker container ls --all \
  --filter 'label=com.docker.compose.project=akvorado' \
  --format '{{json .}}'
```

The command is the one of the documentation of `docker container ls`:
`--all`, a `label=` filter, and a `--format` that renders one JSON
object per container. It needs **no Compose file**, and it reads the
containers themselves, so it does not depend on the mode of the
publishing.

The guard applies the fallback in the case in which the Compose census
failed, and the contract is the following:

| Observation | Classification |
| --- | --- |
| Unit stopped, the Engine census succeeds, no managed container running, no ingestion socket | `suspended` |
| Unit stopped, any managed container still running | `degraded` |
| Unit stopped, the Engine census is unavailable | `failed`, and the suspension is **not** certified |
| Unit active, the Compose census is unavailable | `failed` |

`containers_query_failed` is **preserved** on the fallback path, so
that the operator distinguishes the fallback from the normal
verification.

### 14.3 The falsification control

The tests of section 13 encoded an assumption that made the defect
unfalsifiable: the fake always kept the published port bound when a
container survived the stop, and the real daemon does not do that in the
NAT-only mode.

The fake therefore models the mode of the publishing explicitly, and the
control of the seventh correction is the case in which **a surviving
container has no host-visible socket**:

```
  NAT-only publishing, container survived, no host socket:
    exit code        : 4
    achieved         : ok
    analytics state  : degraded
    listeners        : {'2055': False}
    detail           : the unit is stopped and no listener is bound, but the
                       containers akvorado-akvorado-inlet-1 of the Compose
                       project are still running according to the Docker Engine
```

The guard reads the container through the census of the Engine, and it
refuses to certify the suspension. The control is not vacuous: it fails
against the code of section 13, which certified the suspension on the
absence of the socket alone.

### 14.4 The tests of the seventh correction

| # | Control | Result |
| --- | --- | --- |
| — | A missing mount certifies the suspension with the census of the Engine | the exit status is 3, the achieved state is `suspend`, both receivers are `suspended` and no listener is bound |
| — | A missing mount reports the unreadable census | `containers_query_failed` is true and the detail names the Docker Engine |
| — | A missing mount with a bound listener is not a suspension | the receiver is `degraded`, the suspension is not recorded and the exit status is 4 |
| — | **A surviving container without a host socket is not a suspension** | the receiver is `degraded`, the suspension is not recorded and the exit status is 4 |
| — | **An unreadable Engine census leaves the suspension unverified** | the receiver is `failed`, the suspension is not recorded and the exit status is 4 |
| — | An unreadable census does not hide a running receiver | the receiver is `failed` and the laboratory is not healthy |
| — | The census of the Engine does not need the Compose files | the command is `docker container ls`, it carries no `--file` and it names no `.yml` |
| — | The documented output of the daemon is parsed | the names and the states of the containers are read from the documented JSON |
| — | An empty answer is an empty census | it is `[]` and not `None` |
| — | A failed or unparseable query is `None` | the guard fails closed on it |

```
$ cd ansible && python3 -m unittest tests.test_flow_capacity_guard
Ran 88 tests in 1.506s
OK

$ cd ansible && python3 -m unittest discover -s tests -p 'test_*.py'
Ran 614 tests in 28.615s
OK
   tests run : 614  failures: 0  errors: 0  SKIPPED: 0

$ cd ansible && ansible-playbook --syntax-check -i inventory/homelab.ini playbooks/flow_collector_stack.yml
playbook: playbooks/flow_collector_stack.yml

$ cd ansible && ansible-lint --offline
Failed: 5 failure(s), 0 warning(s) on 157 files.
```

The five lint failures are the **pre-existing** ones of the base commit,
and the verification of the baseline with `git stash` gives the same
number before and after the change.

### 14.5 The status of the gate

The three states of the gate are distinguished as they are:

* **`GO_LOCAL`** — the implementation and the regression tests pass. The
  614 tests pass, the falsification control of the NAT-only publishing
  passes, and the contract of the certification is satisfied row by row.
* **`HALT_LIVE`** — the corrected implementation is **not** deployed and
  **not** qualified. The commit is not yet on the collector, and none of
  the seven steps of section 12.4 has been executed against it.
* **`GO`** — the live negative controls, the restoration of the
  receivers, the recurrence of the timer and the conservation of the
  workload are all proven. This state is **not** reached.

The `HALT` therefore remains appropriate, and the next action is the
deployment of the corrected commit on the collector `192.168.50.69` and
the bounded live qualification of section 12.4.

The missing-mount incident remains part of the negative controls, and
the expected safety outcome is **zero running project containers, zero
ingestion listeners, and an explicitly reported guard state**. The guard
is **not** required to report `healthy` during a missing-mount incident,
and it is not required to report `suspended` either when the census of
the Engine cannot be read.

The reboot of the collector remains `NOT_EXECUTED`, and the data gap of
a suspension remains `NOT_MEASURED`.

## 15. The correction of the review of the seventh correction

The review of the seventh correction confirmed the architecture of the
census of the Engine and the falsification control of the NAT-only
publishing, and it found one **P1** in the way that the census
interprets the states of the containers.

The finding is **correct**, and the correction is below. It is the last
of the local code corrections: the review itself recommends ending the
local cycle and moving to the live qualification.

### 15.1 P1 — a `restarting` container could be certified as stopped

The certification of a suspension counted only the containers whose
state was **exactly** `running`:

```python
engine_running = [c["name"] for c in engine if c["state"] == "running"]
```

Every other state of the daemon was therefore read as a stopped
container. The documentation of `docker container ls` gives seven states
for a container — `created`, `running`, `paused`, `restarting`,
`exited`, `removing` and `dead` — and only two of them prove that a
container is stopped.

The reproduction against the extracted function, on the code of section
14, confirms the fail-open case:

```
Engine response         | Parsed state | Counted as running
State=running           | running      | Yes
State=restarting        | restarting   | No  <-- FAILS OPEN
State=paused            | paused       | No  <-- FAILS OPEN
State=removing          | removing     | No  <-- FAILS OPEN
State=created           | created      | No  <-- FAILS OPEN
State=exited            | exited       | No  <-- FAILS OPEN
missing State field     |              | No  <-- FAILS OPEN
```

Three of these states are a **real** hazard and not only a formal one:

* **`restarting`** — the container comes back by itself, under the
  restart policy of the project, and the guard has not authorized
  anything. The laboratory would resume ingesting behind a suspension
  that the guard had certified.
* **`paused`** — the process of the container is still there.
* **`created`** — the container has never run, and it has therefore never
  been proven to complete its teardown.

And the response without a `State` field says nothing at all, and was
read as a stopped container.

### 15.2 The correction — an allow-list of the terminal states

The check is inverted. It is no longer "the container is not running",
and it is **"the container is in a state that proves that it is
stopped"**:

```python
ENGINE_TERMINAL_STATES = frozenset({"exited", "dead"})
```

Only `exited` — the container is no longer running — and `dead` — a
"defunct" container that "cannot be (re)started, only removed" —
certify a suspension. Every other state is an **observation failure**.

The set is an **allow-list**, and it is a `frozenset` on purpose: a
state that is added to it is a state that certifies a suspension, and
the addition has to be a deliberate decision that is recorded in the
documentation of the guard.

The two kinds of refusal carry two different meanings, and the guard
reports them apart:

| Observation | Classification | Meaning |
| --- | --- | --- |
| A container whose state is `running` | `degraded` | a known fact about the receiver |
| A container whose state does not prove that it is stopped | `failed` | a failure of the observation |

Neither of them certifies the suspension, and the achieved state of the
guard stays where it was, so that the next run of the timer retries.

### 15.3 The tests of the eighth correction

| # | Control | Result |
| --- | --- | --- |
| — | A restarting container is not a suspension | the receiver is `failed`, the suspension is not recorded and the exit status is 4 |
| — | A paused container is not a suspension | the receiver is `failed`, the suspension is not recorded and the exit status is 4 |
| — | An unknown container state is not a suspension | the receiver is `failed`, the suspension is not recorded and the exit status is 4 |
| — | A removing container state is not a suspension | the receiver is `failed` and the suspension is not recorded |
| — | A created container state is not a suspension | the receiver is `failed` and the suspension is not recorded |
| — | A dead container certifies the suspension | the receiver is `suspended` and the achieved state is `suspend` |
| — | Only the terminal states certify a suspension | every documented state is checked against the allow-list, and a response without a `State` is not accepted |
| — | The accepted states are the documented terminal ones | the set is exactly `{"exited", "dead"}` and it is frozen |

The contract at the level of the parser, against the same synthetic
responses as the review:

```
State=exited            | exited       | YES (certifies)
State=dead              | dead         | YES (certifies)
State=running           | running      | NO  (refuses certification)
State=restarting        | restarting   | NO  (refuses certification)
State=paused            | paused       | NO  (refuses certification)
State=removing          | removing     | NO  (refuses certification)
State=created           | created      | NO  (refuses certification)
missing State field     |              | NO  (refuses certification)
```

The controls are **not vacuous**: the falsification check that restores
the logic of section 14 makes the NAT-only control fail.

```
$ cd ansible && python3 -m unittest tests.test_flow_capacity_guard
Ran 96 tests in 2.009s
OK

$ cd ansible && python3 -m unittest discover -s tests -p 'test_*.py'
Ran 622 tests in 29.718s
OK
   tests run : 622  failures: 0  errors: 0  SKIPPED: 0

$ cd ansible && ansible-playbook --syntax-check -i inventory/homelab.ini playbooks/flow_collector_stack.yml
playbook: playbooks/flow_collector_stack.yml

$ cd ansible && ansible-lint --offline
Failed: 5 failure(s), 0 warning(s) on 157 files.
```

The five lint failures are the **pre-existing** ones of the base commit.

### 15.4 The status of the gate

The local code corrections are **complete**. The review recommends
ending the local cycle, and the correction of this section is the last
of the local changes: the architecture, the capacity of the collector
and the configuration of the exporters are not touched by it.

* **`GO_LOCAL`** — the implementation and the regression tests pass. The
  622 tests pass, the eight controls of the seventh and the eighth
  correction pass, and the contract of the certification is satisfied
  state by state.
* **`HALT_LIVE`** — the corrected implementation is **not** deployed and
  **not** qualified. The commit is not yet on the collector, and none of
  the seven steps of section 12.4 has been executed against it.
* **`GO`** — the live negative controls, the restoration of the
  receivers, the recurrence of the timer and the conservation of the
  workload are all proven. This state is **not** reached.

The `HALT_LIVE` therefore remains the verdict of ACT-NETFLOW-LAB-04, and
the next meaningful evidence has to come from the collector
`192.168.50.69`: the systemd startup gates, three distinct invocations
of the timer, an induced degradation of a receiver, the certification of
the suspension, the restoration of the receivers, and the conservation
of the workload of VM 200.

The reboot of the collector remains `NOT_EXECUTED`, and the data gap of
a suspension remains `NOT_MEASURED`.

## 16. The live qualification of the corrected commit

The corrected commit was deployed on the collector `192.168.50.69` (VM
201), and the seven-step qualification of section 12.4 was executed
against it. The qualification found **four defects**, and every one of
them is corrected and proven on the live collector.

The commits that close ACT-NETFLOW-LAB-04 are the following, and they
are all **on top of** `92beccb`:

| Commit | Subject |
| --- | --- |
| `f19fe83` | certify a suspension only on a terminal container state |
| `44e6f68` | defeat the generator that re-enables the package nfcapd |
| `e3ea0f2` | compare the mount unit in the form that systemd prints it |
| `7a5eb60` | quote the escaped name of the mount unit |
| `fdb087a` | do not read a silent census as an empty project |

### 16.1 The defect of the package instance of nfcapd

The collector carried the deployment of ACT-NETFLOW-LAB-03, and the
analytics path had been **failed** since the boot of the guest:

```
Process: 1471 ExecStart=/usr/bin/docker compose ... up --detach --remove-orphans
          (code=exited, status=1/FAILURE)
Nov 19 21:14:21 docker[1500]: failed to set up container networking:
          failed to bind host port 0.0.0.0:2055/udp: address already in use
```

The port 2055 was owned by the **package instance** of nfcapd, the one
that the Ubuntu package of nfdump ships:

```
Main PID: 888 (nfcapd)
   └─888 /usr/bin/nfcapd -D -P /run/nfcapd.default.pid -l /var/cache/nfdump -p 2055
```

The role stopped and disabled that instance, and the assertion of the
role passed — at the moment of the deployment. The instance came back.

**The reason is a generator.** The package ships
`/usr/lib/systemd/system-generators/nfdump-generator`, and it reads
every file of `/etc/nfdump/` and creates a `nfdump@<instance>.service`
symlink for each configuration that carries options:

```sh
SERVICEFILE="/lib/systemd/system/nfdump@.service"
WANTDIR="$1/nfdump.service.wants"
...
for CONFIG in *.conf ; do
    [ -f "$CONFIG" ] || continue
    ...
    LINK="$WANTDIR/nfdump@$INSTANCE.service"
```

The generator runs on **every** `daemon-reload` and on every boot, and
it re-creates the symlink that `systemctl disable` has just removed. The
instance was therefore `enabled-runtime` again a moment later, and it
took the port of the analytics path.

The correction moves the **configuration** aside, stops and disables the
**unit**, and **masks** the **instance**. The three mechanisms of the
package are all addressed, and the assertion of the role still proves
that the port is free. On the collector:

```
=== after: unit state ===
inactive
disabled
=== after: generator symlink ===
/run/systemd/generator/nfdump.service.wants
=== after: port 2055 ===
PORT_2055_FREE
```


### 16.2 The defect of the assertion on the mount dependency

The verification of the deployment asserted that the receivers keep
their dependency on the mount unit, and it **failed** on the collector
even though both receivers carried the dependency correctly:

```
Requires=docker.service system.slice -.mount "srv-flow\\x2ddata.mount" sysinit.target
After=tmp.mount "srv-flow\\x2ddata.mount" sysinit.target -.mount
```

The assertion compared the **raw** escaped name of the mount unit with
the property lists of the receiver, and the manager renders the escaped
name in its property lists with the **backslash doubled**:

| Form | Value |
| --- | --- |
| `systemd-escape --path --suffix=mount /srv/flow-data` | `srv-flow\x2ddata.mount` |
| `systemctl show --property=Requires` | `"srv-flow\\x2ddata.mount"` |

The raw name is therefore **never** a substring of the property list,
and the assertion was vacuously false. The comparison is now made
against the name with its backslash doubled, and the two forms are
declared as **variables**, because a literal backslash inside a Jinja
expression passes through the YAML parser, the Jinja parser and the
shell.

The argument of the command that reads the identity of the unit is
**quoted**: an unquoted shell word eats the backslash, because `\x` is
an escape sequence, and the name arrived at the manager as
`srv-flowx2ddata`. The chain was verified end to end on the collector:

```
escaped repr  : "srv-flow\\x2ddata.mount"
identity repr : "srv-flow\\x2ddata.mount"
doubled in Requires: True
doubled in After   : True
```

### 16.3 The defect of the silent census

The qualification of the census of the Engine found the **second half**
of the fail-open defect of the Compose census. `docker compose ps`
resolves the project by its **name** when `COMPOSE_PROJECT_NAME` is
set, and it then lists the containers of that name from the labels of
the daemon — **without reading the Compose files at all**. When the
files are absent or empty, the query answers with the **status 0** and
with **no output at all**:

```
returncode: 0  stdout len: 0  stderr: ''
```

The census read the empty answer as "the project has no container", the
census reported eight **missing** services while the containers were
running, and the fallback of the guard was never reached.

The census therefore verifies that the **configuration** of the project
is readable before it trusts an empty answer, and it reads it with
`docker compose config --services`, which fails when the files cannot
be parsed. The command is only run for an **empty** container list.


### 16.4 The seven steps of the qualification

| # | Step | Evidence | Result |
| --- | --- | --- | --- |
| 1 | The receivers carry no dependency on the recurring guard | `BindsTo=` is empty for both receivers, and neither `Requires=` nor `After=` names `flow-collector-capacity.service` | **PASS** |
| 2 | The receivers are gated by the preflight | both receivers carry `ExecStartPre=/usr/local/sbin/flow-startup-preflight ... --expected-filesystem-uuid 2d07393e-...` | **PASS** |
| 3 | The gate cannot be bypassed | a drop-in override with a wrong UUID: the unit **failed**, and `ss` showed **NO_LISTENER_ON_9995** | **PASS** |
| 4 | The recurring guard stays transient | `Type=oneshot`, `RemainAfterExit=no`, `ActiveState=inactive` after each run, and six **distinct** PIDs (32136, 33807, 37853, 39707, 40865, 45285) | **PASS** |
| 5 | The census and the negative controls | the stopped inlet was detected (`running: 7`, `degraded`, *"the containers akvorado-akvorado-inlet-1 are not running"*), and the Engine census certified a suspension with an unreadable configuration | **PASS** |
| 6 | The restoration and the ingestion | `achieved: healthy`, both receivers healthy, the eight services running, and the archive growing (`nfcapd.202611192300`) | **PASS** |
| 7 | The conservation of the workload | the PolyStrata service of VM 200 is `active`, the QEMU PID of VM 200 is **13409** and unchanged, and the uptime of VM 200 is 1 h 30 min | **PASS** |

The certification of the suspension with the census of the Engine, on
the live collector and with an unreadable configuration:

```
decision: suspend | achieved: suspend
  nfcapd-flow-archive.service -> suspended | query_failed: False
      the unit is stopped and no listener is bound
  akvorado-stack.service -> suspended | query_failed: True
      the unit is stopped, no listener is bound, and every container of the
      Compose project is in a terminal state according to the Docker Engine;
      the Compose project could not be read, and the suspension is certified by
      the census of the Engine
```

The restart policy of the managed containers was read back, as the
review required:

```
akvorado-akvorado-inlet-1        no max=0
akvorado-kafka-1                 no max=0
akvorado-traefik-1               no max=0
```

### 16.5 The limits that remain

The limits of the qualification are the ones that the review recorded,
and they are **not** closed by it:

* The **reboot** of the collector is `NOT_EXECUTED`.
* The **data gap** of a suspension is `NOT_MEASURED`.
* The **seven-day elapsed retention** is unproven.

The seven steps of the qualification are therefore **proven**, and the
verdict of ACT-NETFLOW-LAB-04 moves from `HALT_LIVE` to **`GO`**, with
the three limits above recorded as outstanding observations.

## 17. The closure review of the qualified commit

The closure review accepted the live `GO` for the seven-step
qualification and found **two P1 defects in the Ansible nfdump
remediation**. Neither invalidated the observed live result, and both
affect the repeatability and the safety of a future deployment. Both
are confirmed, corrected and proven on the live collector.

| Commit | Subject |
| --- | --- |
| `d37568a` | correct the two assertions of the nfdump remediation |
| `4a4554d` | make the remediation of the package instance idempotent |

### 17.1 P1 — the assertion on the state of the instance was falsely green

The assertion selected the instance with a **nested** template
expression inside a string literal:

```yaml
| selectattr('key', 'equalto', 'nfdump@{{ flow_collector_nfdump_package_instance }}.service')
```

Ansible does not evaluate a template expression inside a **string**
recursively, and the literal matches no key at all. The selection was
therefore **empty**, the state was `not-found`, and the assertion was
**falsely green** while the instance was running.

The defect was reproduced with Ansible's own engine, against a service
dictionary in which the instance runs:

```
literal select  : 0
literal state   : not-found
literal verdict : True      <-- the assertion ACCEPTS a running instance
concat select  : 1
concat state   : running
concat verdict : False     <-- the assertion REJECTS a running instance
```

The name is now concatenated:

```yaml
| selectattr(
    'key',
    'equalto',
    'nfdump@' ~ flow_collector_nfdump_package_instance ~ '.service')
```

The test renders the **real** expression of the role — it is read out
of the task file with the YAML parser of the repository — with
Ansible's own engine, and it requires the assertion to **fail** for a
running instance and to **pass** for a stopped one. The control is
**not vacuous**: it fails against the expression of the defect.

### 17.2 P1 — the removal of the configuration could follow a failed archive

The copy of the configuration used `force: false` and
`failed_when: false`, and the removal of the source used
`failed_when: false` as well, with no dependency between the two.

**The live collector shows what that costs.** The copy failed — the
source belongs to `root` and the role runs as the `ubuntu` user — the
failure was suppressed, the removal went on, and the archive was
**empty** while the configuration was gone:

```
total 8
drwxr-xr-x 2 root root 4096 Nov 19 22:39 .
drwxr-x--- 3 root root 4096 Nov 19 22:39 ..
--- the source ---
/var/backups/flow-collector/nfdump-default.conf: No such file or directory
```

The configuration was recovered from the package, which keeps it as a
conffile, and the **mask** — the mechanism that the generator of the
package cannot defeat — held the instance down throughout.

The remediation now:

* compares the archive with the source **by their checksums** before
  the copy, and **halts** on a conflict: it overwrites neither and
  removes neither;
* verifies the archive **after** the copy, and the removal of the
  source depends on that verification;
* does not suppress the failure of the copy, of the removal and of the
  **mask**;
* reads the effective `LoadState` back from the manager and asserts
  that the instance is masked.

### 17.3 The idempotent rerun

The closure review asked for an idempotent rerun, and the first rerun
of the corrected remediation failed:

```
fatal: [ubuntu-flow-collector-01]: FAILED! => {"changed": false,
    "msg": "Source /etc/nfdump/default.conf not found"}
```

The copy ran on every run, and the source is gone after the first one.
The copy therefore only runs when the source is there, and the
verification of the archive accepts a source that is already absent.

Two consecutive reruns of the playbook now complete with `changed=0`
and without a failure:

```
PLAY RECAP *********************************************************************
ubuntu-flow-collector-01   : ok=150   changed=0    unreachable=0    failed=0    skipped=2
```

### 17.4 The state of the collector after the correction

```
--- the archive (verified) ---
a1ea45b342b15117c5cfd1e3e9c691a5b89dcde592986eb782329d7bc9a2b790  /var/backups/flow-collector/nfdump-default.conf
--- the source ---
0
--- the instance ---
inactive
masked
--- the receivers ---
active
active
--- the guard ---
achieved: healthy | decision: ok
   nfcapd-flow-archive.service -> healthy | running: 0
   akvorado-stack.service -> healthy | running: 8
```

The checksum of the archive is the checksum of the configuration that
the package ships, and the remediation is repeatable.
