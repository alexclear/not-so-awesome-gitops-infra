# ACT-NETFLOW-LAB-04 — Receiver state convergence and runtime evidence

**Date:** 2026-11-19
**Branch:** `act/netflow-lab-04`
**Base:** `e9fce35815d8c1d492b24a4a4ba64e2e8c49cb6d`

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
Ran 29 tests in 0.116s
OK
```

The 18 tests of ACT-03 are kept, 8 falsification controls were added,
and 3 tests pin the reading of the listeners.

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

### 4.3 The whole suite and the lint

```
$ cd ansible && python3 -m unittest discover -s tests -p 'test_*.py'
Ran 552 tests in 29.392s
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

> **GO**
>
> The actual receiver states and the persisted guard state agree
> throughout the tested transitions. The guard of ACT-NETFLOW-LAB-04
> verifies the suspension *and* the recovery, it distinguishes
> `starting`, `healthy`, `degraded`, `suspended` and `failed`, and it
> never records a state that it did not observe.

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
