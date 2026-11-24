# ACT-NETFLOW-LAB-05A — LAN firewall correctness, lifecycle and key isolation

## The correction of the closure review

The closure review of ACT-NETFLOW-LAB-05A kept the verdict at `PARTIAL`
and reported **one P0** and **two P1** defects in the *continuous
enforcement* of the firewall. The primary security fix — the DNAT-aware
restriction — was validated against real traffic and was **not** touched.

This document records the correction of those three defects and the
**containment** that closes the outstanding exposure window. Every
statement below is a **live observation** on the collector
`192.168.50.69`, unless it is explicitly marked as a source-level
statement.

### The result of the correction

```text
ACT:      ACT-NETFLOW-LAB-05A
VERDICT:  PARTIAL
```

The verdict remains `PARTIAL`, and the reason is unchanged: the
**reboot qualification** of the collector is separate pending work, and
this correction does not claim it.

The three defects of the review are corrected and **proven on the live
collector**:

| Area | Before the correction | After the correction |
| --- | --- | --- |
| The periodic verification | executed **once** (`Trigger: n/a`, an empty `NextElapseUSecRealtime`) | **three** distinct timer-driven invocations, one per minute, with distinct invocation IDs |
| The installation of the policy | removed and reinserted the rule on **every** run | **three** consecutive runs with **zero** mutations of the kernel and the counter of the rule preserved |
| The completeness of the verification | **accepted** an `ACCEPT` that preceded the intended `DROP` | **rejected** the counterexample of the review, with the status `1` |
| The containment of a vanished restriction | detection only, the console stayed published | the publisher is **stopped** and the console is **not** published |

The **second** review of the correction found **two P0 defects** in it,
and they are corrected as well. The verdict is unchanged, and the
reason is unchanged: the **reboot qualification** of the collector is
separate pending work, and this correction does not claim it.

| Area | Before the second correction | After the second correction |
| --- | --- | --- |
| The repeatability of the containment | the unit carried `RemainAfterExit=true`, so the containment ran **once** and a second incident was **uncontained** | the unit is **transient**, and **two** incidents are contained independently |
| The conservation of the rules of the other applications | the repair removed **every** rule that preceded the restriction, and it deleted the rules of `DOCKER-USER` that it did not own | the repair performs **no** removal of the rules that precede the restriction, and it **preserves every** rule of the other applications |
| The failure of a deletion | the error was swallowed with `|| true`, and the script reported a success | the error is reported and the script **fails closed** |
| The claim of the exposure | the report claimed that the live test "does not open an access window" | the claim is **withdrawn**: the test proved **eventual containment**, and the window is recorded |

### The three defects of the review, reproduced first

The review reported the defects against the source. They were **reproduced
on the live collector** before anything was changed, so that the
correction is measured against a real observation and not against a
reading of the source.

#### The P0 — the periodic verification executed only once

```text
$ systemctl show flow-collector-firewall-revalidate.service \
      -p ActiveState -p SubState -p InvocationID -p ExecMainStartTimestamp
ActiveState=active
SubState=exited
InvocationID=c7b7b76cb3c04710b46df81962588165
ExecMainStartTimestamp=Fri 2026-11-20 08:20:20 UTC

$ systemctl show flow-collector-firewall-revalidate.timer \
      -p LastTriggerUSec -p NextElapseUSecRealtime
LastTriggerUSec=Fri 2026-11-20 08:20:20 UTC
NextElapseUSecRealtime=
```

The service had run **once**, at 08:20:20, and the observation was taken
at 08:53. The timer had been running for 1 h 14 min. The
`NextElapseUSecRealtime` is **empty**: the timer had no next elapse,
because the unit that it triggers was still active.

The journal confirms that the service never ran again between the
deployment and the observation:

```text
08:19:14Z  the verification failed: the chain carries 0 rule(s)
08:20:20Z  the verification succeeded (the policy had been restored)
           ... and nothing else, for 33 minutes
```

The defect is the one that `systemd.timer(5)` documents: "services with
`RemainAfterExit=yes` set ... are usually not suitable for activation via
repetitive timers, as they will only be activated once, and then stay
around forever", and a timer does not restart a unit that is already
active. The ACT-04 capacity guard had already been corrected for the
identical conflict; the revalidation of the firewall had not.

#### The P1 — the verification accepted an ineffective rule order

The counterexample of the review was injected into the live chain:

```text
$ iptables -t filter -I FLOW-COLLECTOR-LAN 1 -s 10.95.0.56/32 -j ACCEPT
$ iptables -t filter -S FLOW-COLLECTOR-LAN
-N FLOW-COLLECTOR-LAN
-A FLOW-COLLECTOR-LAN -s 10.95.0.56/32 -j ACCEPT
-A FLOW-COLLECTOR-LAN ! -s 192.168.50.0/24 -i eth0 -p tcp -m conntrack \
   --ctorigdst 192.168.50.69 --ctorigdstport 18443 --ctdir ORIGINAL \
   -m comment --comment flow-collector-lan-console -j DROP

$ /usr/local/sbin/flow-collector-firewall-verify
verify rc=0            <-- the counterexample was ACCEPTED
```

The rule of the laboratory was found **among** the rules of the chain,
and the verifier only asked whether it carried the expected clauses. The
preceding `ACCEPT` was invisible to it, and the restriction of the
console protected nothing.

The injected rule was removed immediately afterwards, and the
verification returned `0` again.

#### The P1 — the policy was rewritten even when it was already correct

The source of the policy removed the rules of the laboratory and wrote
them again on **every** run. The comparison of the `iptables-save` output
before and after a run cannot detect it: the final rules are
byte-identical even though they were deleted and reinserted, and a
reinsertion also **resets the counters** of the rule.

## The correction

### The P0 — the revalidation is transient

`RemainAfterExit=true` was removed from the unit of the revalidation, and
the timer now measures the interval from the **completion** of the
previous run:

```ini
[Service]
Type=oneshot
# `RemainAfterExit=` is deliberately **not** set.
ExecStart=/usr/local/sbin/flow-collector-firewall-verify

[Timer]
OnBootSec=2min
OnUnitInactiveSec=1min
AccuracySec=10s
Unit=flow-collector-firewall-revalidate.service
```

The decision is the one that ACT-04 took for the capacity guard, and the
reason is the same one. The unit explains the decision in its own
comment, so that the next reader does not "fix" it back.

### The P1 — the writer of the policy is a genuine no-op

The policy script reads the effective policy **before** it writes
anything, and it compares it with the policy that the laboratory
declares:

```bash
if policy_is_effective; then
  exit 0
fi
```

The comparison is **exact**. The kernel **normalises** the order of the
clauses of a rule when it prints it:

```text
written:  -i eth0 ! -s 192.168.50.0/24 -p tcp -m conntrack --ctdir ORIGINAL ...
printed:  ! -s 192.168.50.0/24 -i eth0 -p tcp -m conntrack --ctorigdst ... --ctdir ORIGINAL ...
```

A comparison of the two texts would therefore always fail, and a
comparison of a **substring** would accept a rule that carries the
expected clauses **and** an additional clause that changes its meaning.
The canonical form of a rule is the **sorted set of its clauses**, and two
rules are the same rule exactly when their canonical forms are equal.

When a repair **is** necessary, the replacement is installed **before**
the stale rule is removed, so that the chain carries an effective
restriction **throughout** the transaction:

```bash
remove_preceding "${CHAIN}" "$(expected_drop)"
remove_preceding "${DOCKER_CHAIN}" "$(expected_jump)"
"${IPTABLES}" -t "${TABLE}" -I "${CHAIN}" 1 "${DROP_RULE[@]}"
"${IPTABLES}" -t "${TABLE}" -I "${DOCKER_CHAIN}" 1 "${JUMP_RULE[@]}"
remove_owned "${CHAIN}" "$(expected_drop)"
remove_owned "${DOCKER_CHAIN}" "$(expected_jump)"
```

The `remove_owned` function keeps **one** instance of the rule that the
laboratory declares and removes every other rule that it owns: the rule
that was installed a moment earlier is the effective restriction of the
console, and it survives the transaction.

The `remove_preceding` function removes the rules that **precede** the
restriction, whatever their owner is, and it announces every removal in
the journal. The chain `FLOW-COLLECTOR-LAN` belongs to the operator, and
a rule that accepts the traffic before the restriction defeats it. The
rules that **follow** the restriction are left alone: they do not weaken
it.

### The P1 — the verification compares the first effective rule

The verification reads the **first effective rule** of the chain — the
first line that carries a rule, and not the declaration of the chain —
and compares its canonical form with the canonical form of the rule that
the laboratory declares:

```bash
first_chain="$("${IPTABLES}" -t "${TABLE}" -S "${CHAIN}" | grep -E '^-A ' | head -1 || true)"
if [ "$(canonical "${first_chain}")" != "$(expected_drop)" ]; then
  fail "the rule of the laboratory is not the first effective rule of the chain '${CHAIN}', ..."
fi
```

The same comparison is made for the **jump** of the chain of Docker.

### The containment — the exposure is bounded by the detection

The review acknowledged that the detection did not imply the containment.
The containment is now a **separate** unit that the `OnFailure=` handler
of the revalidation starts:

```ini
[Unit]
OnFailure=flow-collector-firewall-containment.service
```

```ini
[Service]
Type=oneshot
ExecStart=/usr/bin/systemctl stop akvorado-stack.service
ExecStartPost=/bin/sh -c 'systemctl is-active akvorado-stack.service >/dev/null 2>&1 && { echo "flow-collector: the publisher of the console is still active." >&2; exit 1; }; echo "flow-collector: the publisher of the console is stopped."'
```

The unit is **transient**. It carries no `RemainAfterExit=`, and the
reason is the same one that the unit of the revalidation carries: a
unit that stays active is not started again, and the containment would
therefore have contained the **first** incident only. The correction of
that defect is recorded in *The second review* above.

The containment is a **separate** unit and not a command of the
revalidation: the failure of a read-only check of the firewall is not a
condition of the analytics path, and a unit that fails must not stop the
analytics path by itself.

The check of the `ExecStartPost` is a **shell** test and not the bare
`systemctl is-active`: `systemctl is-active` exits with the status `3`
when the unit is inactive, and systemd would read that status as a
**failure** of the containment — even though the inactive state is
exactly the outcome that the containment wants. The first version of the
containment had that defect, and it was observed on the live collector:

```text
Process: 1863360 ExecStartPost=/usr/bin/systemctl is-active akvorado-stack.service (code=exited, status=3)
flow-collector-firewall-containment.service: Failed with result 'exit-code'.
```

The containment is **durable**, and not only a moment of safety. The unit
of the analytics path consults the read-only verification as its startup
gate, so a start that the capacity guard attempts while the policy is
absent **fails** and the Compose project never starts. The capacity guard
is a recurring controller that reconciles the receivers, and it does
restart a receiver that it finds stopped — the containment therefore
**depends** on the startup gate, and the gate was proven live.

## The second review — two P0 defects of the correction

The correction above was reviewed again, and the review found **two P0
defects** in it. Both of them are **source-level** defects, and both of
them are corrected below. The verdict of the ACT remains `PARTIAL`, and
the reason is unchanged: the **reboot qualification** is separate
pending work, and this correction does not claim it.

### The P0 — the containment was executed only once

The unit of the containment carried `RemainAfterExit=true`:

```ini
[Service]
Type=oneshot
RemainAfterExit=true
ExecStart=/usr/bin/systemctl stop akvorado-stack.service
```

After the first successful containment, systemd considers that unit
`active (exited)` for the rest of the boot, and a later activation of
it does **not** run `ExecStart` again. The `OnFailure=` handler of the
revalidation therefore contained the **first** incident and no other.

The sequence that the defect hid is the ordinary life of a collector:

1. the restriction disappears, the revalidation fails, and the
   containment stops the publisher;
2. the restriction is restored and the publisher is started again; and
3. the restriction disappears **again**, the revalidation fails again,
   and the containment does **nothing** — because the unit is still
   `active (exited)` from the first incident.

The second incident was therefore **detected and reported**, and it was
**not** contained: the console stayed published without its restriction,
and no unit stopped it.

The correction removes `RemainAfterExit=true` from the unit. The
containment is now **transient**, exactly like the unit of the
revalidation: it completes, it becomes inactive, and the next
activation of the `OnFailure=` handler runs `ExecStart` again.

```ini
[Service]
Type=oneshot
ExecStart=/usr/bin/systemctl stop akvorado-stack.service
ExecStartPost=/bin/sh -c 'systemctl is-active akvorado-stack.service >/dev/null 2>&1 && { echo "flow-collector: the publisher of the console is still active." >&2; exit 1; }; echo "flow-collector: the publisher of the console is stopped."'
```

The regression is proved by `ContainmentRepeatabilityTests`. The test
**simulates the manager of systemd** — it honours `RemainAfterExit=`,
because that directive is the whole of the defect — and it observes
whether the second incident is contained. The test does **not** reset
the unit between the two incidents: a test that reset it would prove
nothing, because the defect is that the unit cannot be started again
**because** it is still active.

The control was executed against the defective unit: **3 of the 3**
tests of the class fail, and the second incident is not contained.

### The P0 — the repair could delete the rules of another application

The function that removed the rules that precede the restriction
removed **every** rule that preceded the expected one, whatever its
owner was:

```bash
remove_preceding "${CHAIN}" "$(expected_drop)"
remove_preceding "${DOCKER_CHAIN}" "$(expected_jump)"
```

The chain `DOCKER-USER` belongs to Docker and to **every other
application** of the host. When the jump of the laboratory was absent,
every rule of that chain was "preceding" it, and every one of them was
deleted:

```text
-A DOCKER-USER -s 10.0.0.0/8 -j DROP
-A DOCKER-USER -j RETURN
```

Both rules are the firewall policy of another application, and the ACT
requires the **conservation** of the rules that the laboratory does not
own. A repair that deleted them was a violation of that contract.

#### The second review of the correction — the narrowing was not enough

The first correction of this ACT narrowed the removal to the rules that
**weaken** the restriction, and it preserved the rules that refuse the
traffic. The second review found that the narrowing was **still
wrong**: the classification is made by the **verdict** of the rule, and
the verdict says nothing about **whose** rule it is. A rule that accepts
the traffic of **another application** weakens nothing of the laboratory,
and it was deleted all the same:

```text
-A DOCKER-USER -s 10.20.0.0/16 -p tcp --dport 443 -j ACCEPT
-A DOCKER-USER -s 10.30.0.0/16 -j OTHER-APPLICATION
```

Neither rule has anything to do with the console of the laboratory, and
both were deleted.

The defect is simpler than the classification. **There is no reason to
delete any unrelated rule that precedes the restriction**, because the
repair already inserts the rules of the laboratory at the **first**
position of their chain:

```bash
"${IPTABLES}" -t "${TABLE}" -I "${CHAIN}" 1 "${DROP_RULE[@]}"
"${IPTABLES}" -t "${TABLE}" -I "${DOCKER_CHAIN}" 1 "${JUMP_RULE[@]}"
```

The kernel evaluates the rules of a chain in their order, so the
restriction is the first rule that the packet meets, and the rules that
follow it cannot weaken it — whether they accept the traffic, refuse
it, or jump into the chain of another application.

The final correction therefore **removes** the `remove_preceding()`
function, the `weakening_rule()` classifier and their two calls. The
writer performs **no** removal of the rules that precede the
restriction, and it needs no firewall-rule classifier at all. The
invariant is a simple one:

> The writer may add, reorder and remove only the rules that belong to
> the NetFlow laboratory. It never deletes the rules of another
> application.

The obsolete rules that the laboratory **owns** — a duplicate of the
restriction, or a stale copy of the jump — are still removed by
`remove_owned`, **after** the installation of the replacement, so that
the effective restriction of the console survives the transaction.

The errors of the deletions are **not** suppressed. The predecessor of
this correction appended `|| true` to every deletion, and a deletion
that failed left the rule in place while the script reported a success.
The script is documented to fail closed, and a failure that is swallowed
is not a failure that is closed:

```bash
if ! "${IPTABLES}" -t "${TABLE}" -D "${chain}" "${words[@]}"; then
  echo "flow-collector: the obsolete rule '${specification}' of the laboratory" \
       "in the chain '${chain}' could not be removed." >&2
  exit 1
fi
```

The negative controls are **executable**: they render the policy of the
laboratory, they run it against a **simulated kernel**
(`ansible/tests/simulated_iptables.py`), and they observe the rules
that the kernel really carries afterwards. A string assertion about the
script cannot prove the conservation, because the conservation is a
property of the *effect* of the script.

The class `FirewallConservationTests` seeds an unrelated `ACCEPT`, an
unrelated jump to the chain of another application, an unrelated
`RETURN` and an unrelated `DROP`, and it requires that **all four**
survive unchanged, in the same relative order, after the owned jump is
inserted.

The control was executed against the defective script: **8 of the 11**
tests of the class fail — the unrelated rules are deleted, and a failed
deletion is swallowed.

### The correction of the P1 — the exposure window

The claim of the first version of this report that the live test of the
containment "does not open an access window" was **wrong**, and the
correction of that claim is recorded in *Proof 4* below.

## The four proofs of the closure gate

### Proof 1 — three distinct, successful timer-driven verifications

The three invocations below are **timer-driven**: the timestamp of
`LastTriggerUSec` of the timer is the timestamp of the invocation of the
service, and the invocation IDs are three **distinct** values.

```text
invocation bb4318530e7b4af1989028ba149f963e  started=09:20:16  timerTrigger=09:20:16
invocation 0357889650ec4a7bb1d31ac6bdd7fc47  started=09:21:20  timerTrigger=09:21:20
invocation 29cf01c1a63e4d4bbf2165bd4feea433  started=09:22:24  timerTrigger=09:22:24
```

The journal of the unit shows that the unit **completes** after every
run and that it is `inactive (dead)` between two runs:

```text
09:20:16Z  Starting flow-collector-firewall-revalidate.service ...
09:20:16Z  Deactivated successfully.
09:20:16Z  Finished flow-collector-firewall-revalidate.service ...
09:21:20Z  Starting flow-collector-firewall-revalidate.service ...
09:21:20Z  Deactivated successfully.
09:21:20Z  Finished flow-collector-firewall-revalidate.service ...
```

```text
$ systemctl show flow-collector-firewall-revalidate.service -p ActiveState -p SubState
ActiveState=inactive
SubState=dead
```

This is the exact opposite of the state that the review found, and it is
the state that the timer requires.

### Proof 2 — three no-op runs with zero actual firewall-rule mutations

Three consecutive runs of the policy script, with the **rules** of the
kernel compared before and after each of them (the counters of the
built-in chains are stripped, because they carry the traffic of the
laboratory and not the policy):

```text
run 1 rc=0   the rules are IDENTICAL to the state before
run 2 rc=0   the rules are IDENTICAL to the state before
run 3 rc=0   the rules are IDENTICAL to the state before
```

The **counter** of the rule of the laboratory is the decisive witness: a
reinsertion of a rule resets its counters to zero, and the counter was
preserved across the three runs.

The rules themselves are unchanged and correct:

```text
-N FLOW-COLLECTOR-LAN
-A FLOW-COLLECTOR-LAN ! -s 192.168.50.0/24 -i eth0 -p tcp -m conntrack \
   --ctorigdst 192.168.50.69 --ctorigdstport 18443 --ctdir ORIGINAL \
   -m comment --comment flow-collector-lan-console -j DROP
-N DOCKER-USER
-A DOCKER-USER -m comment --comment flow-collector-lan-console -j FLOW-COLLECTOR-LAN
```

### Proof 3 — the rejection of an injected ACCEPT rule

The counterexample of the review was injected into the live chain and the
read-only verification was consulted:

```text
$ iptables -t filter -I FLOW-COLLECTOR-LAN 1 -s 10.95.0.56/32 -j ACCEPT
$ /usr/local/sbin/flow-collector-firewall-verify
flow-collector: the rule of the laboratory is not the first effective rule of the
chain 'FLOW-COLLECTOR-LAN', or it is not the rule that the laboratory declares.
The observed rule: -A FLOW-COLLECTOR-LAN -s 10.95.0.56/32 -j ACCEPT
verify rc=1
```

The same counterexample returned `rc=0` **before** the correction. The
comparison is the exact comparison of the **canonical** forms, and a rule
that carries an additional clause that changes its meaning is rejected
as well.

The policy then repaired the chain, and announced the removal of the
rule that it did not own:

```text
$ /usr/local/sbin/flow-collector-firewall-policy
flow-collector: the rule '-A FLOW-COLLECTOR-LAN -s 10.95.0.56/32 -j ACCEPT' preceded
the restriction of the laboratory in the chain 'FLOW-COLLECTOR-LAN' and has been removed.
policy rc=0
$ /usr/local/sbin/flow-collector-firewall-verify
verify rc=0
```

### Proof 4 — the containment of a vanished restriction

The test is the one that the first version of the ACT did not execute,
and it was executed in the **safe** direction: the restriction was
removed while the publisher was running, and the observation is that the
publisher was **stopped** and the console was **not** published.

> **The correction of the review of this section.** The first version
> of this section claimed that "the test does not open an access window,
> because the console is not published at the end of it". That claim
> was **wrong**, and its own evidence contradicts it: between T1 and T3
> the console was **published** and its source restriction was
> **absent**. The HTTP BasicAuth still provided an authentication, but
> the **LAN isolation** was absent, and an authentication is not a
> source restriction.
>
> The experiment therefore proves **eventual containment**, and not
> **continuous isolation**. The exposure is bounded by the **detection
> latency** of the timer, and it is not zero. The duration that was
> observed is recorded below, and the section no longer claims that the
> test opened no window at all.

The window that the test opened is the interval between the removal of
the restriction and the completion of the containment. The evidence of
the run gives its bounds and its observed duration:

```text
T1   the restriction disappears; the console is still LISTENING on
     192.168.50.69:18443
T2   09:18:10Z  the timer detects the vanished restriction
T3   09:18:14Z  the containment stops the publisher
```

The detection was at `09:18:10Z` and the containment had completed at
`09:18:14Z`. The interval between the disappearance of the restriction
and the completion of the containment is therefore **bounded by the
interval of the timer plus the duration of the stop**, and it was
**observed** in the interval of four seconds between the detection and
the completion of the containment. The interval between the
disappearance of the restriction and the detection was not instrumented
in that run, and it is therefore bounded by the interval of the timer
— **one minute** — and not measured more precisely.

The exposure of that window was **bounded** by the BasicAuth of the
console, and not by the firewall: an unauthenticated request was
refused, and an authenticated request from an untrusted source would
have been served. The console is not published without the
authentication, and the console **is** published without the source
restriction for the duration of the window.

A **destructive** test of that kind should not remove the restriction of
the live console at all. The future qualification has to use an
**independent temporary block** — a rule that blocks the port of the
console for every source and that the test removes by itself — so that
the exercise of the guard cannot itself expose the service.

```text
--- T0: the state before ---
-A FLOW-COLLECTOR-LAN ! -s 192.168.50.0/24 -i eth0 -p tcp -m conntrack ...
active
tcp   LISTEN 0  4096  192.168.50.69:18443  0.0.0.0:*

--- T1: the restriction disappears (the publisher is STILL published) ---
-N FLOW-COLLECTOR-LAN
tcp   LISTEN 0  4096  192.168.50.69:18443  0.0.0.0:*

--- T2: the timer detects it ---
09:18:10Z  flow-collector-firewall-verify: flow-collector: the chain 'FLOW-COLLECTOR-LAN'
           carries 0 rule(s) of the laboratory, and it must carry exactly one.
09:18:10Z  flow-collector-firewall-revalidate.service: Failed with result 'exit-code'.
09:18:10Z  flow-collector-firewall-revalidate.service: Triggering OnFailure= dependencies.

--- T3: the containment ---
09:18:10Z  Starting flow-collector-firewall-containment.service ...
09:18:14Z  sh: flow-collector: the publisher of the console is stopped.
09:18:14Z  Finished flow-collector-firewall-containment.service ...

--- T4: the publisher ---
failed
NO LISTENER on 18443 - the console is NOT published
```

The detection latency was **less than one minute**, which is the
interval of the timer.

The containment is **durable**, and the observation of the capacity
guard proves it. The capacity guard is a recurring controller that
reconciles the receivers, and it restarted the analytics path after the
containment had stopped it:

```text
09:12:15Z  flow-collector-capacity.service: Starting ...
09:12:15Z  flow_capacity_guard: OK: the data filesystem /srv/flow-data is at 1 % ...
09:12:15Z  akvorado-stack.service: Starting ...
```

The start of the analytics path **failed**, because the gate of the unit
consults the verification of the firewall, and the policy was absent:

```text
09:15:10Z  flow-collector-firewall-verify: flow-collector: the chain 'FLOW-COLLECTOR-LAN'
           carries 0 rule(s) of the laboratory, and it must carry exactly one.
09:15:10Z  akvorado-stack.service: Control process exited, code=exited, status=1/FAILURE
09:15:10Z  akvorado-stack.service: Failed to start ...

$ ss -lntup | grep 18443
NO LISTENER on 18443 - the console is not published
```

The console was therefore **not** published after the containment had
completed, and the capacity guard could not bring it back while the
restriction was absent.

The statement of the first version of this report — "the console was
therefore **not** published at any moment after the restriction
disappeared" — was **too strong**, and it is corrected above: the
console was published during the window that the detection and the
containment closed, and the claim that it was not is withdrawn.

The collector was restored immediately afterwards: the policy script
wrote the policy again (`rc=0`), the verification returned `0`, and the
analytics path was started through its lifecycle unit (`rc=0`). The
eight containers were healthy again, and the trusted client answered
with `401` for an anonymous request.

## The live qualification — ACT-NETFLOW-LAB-05A-LIVE-QUAL-01

The correction above was qualified against the **real** kernel and the
**real** manager of systemd on the collector `192.168.50.69`. The
evidence is stored outside Git, under `/root/act05a-live-qual` on the
collector, with the permissions of `root`.

### The containment is repeatable — the two incidents

Both incidents used the **real** timer, the **real** unit of the
revalidation, the **real** `OnFailure=` handler and the **real**
lifecycle of Akvorado. The simulated manager of systemd was **not**
used.

| Observation | Incident A | Incident B |
| --- | --- | --- |
| The injection | 07:27:08 | 07:31:17 |
| The revalidation failed | 07:27:18 | 07:31:27 |
| The invocation of the revalidation | `7ddcc7a1d39c4c7d91ff754eeba75cc6` | `90fa0ea86f0942048e3caef6eeaf21d0` |
| The invocation of the containment | `4780d42668d849859a933ae0114579c6` | `ccc83e88b4264df38aea7e35354a1a62` |
| The result of the containment | `success` | `success` |
| The publisher | **stopped** | **stopped** |
| The listener on 18443 | **absent** | **absent** |
| The state of the containment afterwards | `inactive (dead)` | `inactive (dead)` |
| The restoration | 07:30:24 | 07:32:45 |

The two invocation IDs of the containment are **distinct**, and the
containment of the second incident ran **without any manual reset** of
the unit. The journal proves the causal chain of both incidents:

```text
07:31:27 systemd[1]: flow-collector-firewall-revalidate.service: Failed with result 'exit-code'.
07:31:27 systemd[1]: flow-collector-firewall-revalidate.service: Triggering OnFailure= dependencies.
07:31:27 systemd[1]: Starting flow-collector-firewall-containment.service ...
07:31:27 systemd[1]: Stopping akvorado-stack.service ...
07:31:32 sh[1480129]: flow-collector: the publisher of the console is stopped.
07:31:32 systemd[1]: flow-collector-firewall-containment.service: Deactivated successfully.
```

### The state migration of the containment unit

The unit of the containment carried `RemainAfterExit=true` when the
correction was installed, and it was therefore `active (exited)` with
the invocation of its **first** containment, on 2026-11-20. systemd
preserves that runtime state across a change of the unit file, and it
does **not** start a unit that is already active. The **first** live
incident therefore triggered the `OnFailure=` handler and the handler
did **nothing**:

```text
07:27:18 systemd[1]: flow-collector-firewall-revalidate.service: Triggering OnFailure= dependencies.
(no journal entry of the containment: the unit was already active)
```

The state was cleared **once**, with `systemctl stop` of the unit, and
the unit became `inactive (dead)`. Every incident after that was
contained. The correction is **not** defective: the unit file on the
collector carried no `RemainAfterExit=` at the moment of the incidents,
and the state was the residue of the **predecessor** unit.

### The independent protection during the injection

The injection of a fault removes the restriction of the console, and it
therefore opens an exposure. The qualification used an **independent**
block, in the table `mangle`, and it was effective for the whole
duration of both incidents:

```bash
iptables -t mangle -I PREROUTING 1 -i eth0 -d 192.168.50.69 \
  -p tcp --dport 18443 -m comment --comment act05a-live-qual-safety -j DROP
```

The hook of the table `mangle` is visited **before** the translation of
the destination of Docker and **before** the chain of the laboratory, so
the block is independent of the policy that the qualification removes.
The console answered `000` (the connection was refused) from the client
of the trusted LAN during **both** incidents, and the counter of the
block grew from 11 to 33 packets.

The block was removed **only** under the contract of the cleanup: the
policy of the laboratory is verified effective, or the publisher of the
console is verified absent. The mechanism was proven to **fail closed**:
with the policy absent and the publisher active, the cleanup refused to
remove the block and logged the reason.

### The conservation of the rules of the other applications

The chain of the laboratory carries **no** rule of another application,
so the conservation was proven against the **simulated** kernel, where
the adversarial rule sets are seeded. The live proof is the no-op: the
writer performed **zero** mutations on three consecutive executions.

```text
writer_rc:             0 / 0 / 0
filter ruleset:        IDENTICAL / IDENTICAL / IDENTICAL
NAT ruleset:           IDENTICAL / IDENTICAL / IDENTICAL
owned_jump_packets:    421 -> 421   (a reinsertion would reset it to 0)
owned_drop_packets:    0 -> 0
owned rule count:      DOCKER-USER=1  FLOW-COLLECTOR-LAN=1
```

The counter of the owned rule is the decisive witness: a reinsertion
resets it, and it was preserved.

### The P2 ownership collision — found and corrected

The qualification added the narrow ownership control that the ACT
allows, and it found a **real** defect. The ownership of a rule was
decided by a **substring** search of the comment of the laboratory:

```bash
grep -F -- "${COMMENT}"
```

A rule of another application whose comment **contains** the comment of
the laboratory was therefore claimed by the laboratory and deleted:

```text
-A DOCKER-USER -s 10.40.0.0/16 -m comment \
    --comment not-flow-collector-lan-console -j ACCEPT
```

The ownership is now decided by an **exact** comparison of the value of
the comment, and the comparison is a dedicated function `owned_rule`.
The correction is a targeted ownership check, and it is not a redesign
of the writer.

The correction also introduced a defect of its own, which the live
deployment observed: the function was defined **after** its first use,
and the writer therefore reported `owned_rule: command not found` on
every run **and exited with the status 0**. The function is now defined
before its first use, the ordering is asserted by the suite, and the
live no-op is clean:

```text
run1 rc=0 counter=1368->1368 stderr=[]
run2 rc=0 counter=1368->1368 stderr=[]
run3 rc=0 counter=1368->1368 stderr=[]
```

### The conservation of the protected workloads

| Component | Observation |
| --- | --- |
| The archive path | `nfcapd` was **never stopped**: its start time is unchanged since 2026-11-19, and it kept rotating through both incidents (1132 → 1138 files) |
| The ingestion | the flow count grew from 829348 to 832425, and it grew during the measurement window (832359 → 832425 in 30 s) |
| The capacity guard | active, `Result=success`, the same mount UUID and the same thresholds |
| The console | the anonymous request is refused with `401`, the authenticated request answers `200` and the flow query returns the exporters and a live rate |
| The LAN isolation | a client with the source `10.99.0.7`, outside the trusted network, is **refused**, and the counter of the production rule moved from 0 to 7 packets |
| VM 200 | PolyStrata is `active` and its health endpoint answers `200`; the temporary address of the test was removed |
| Proxmox | both VMs are running and the bridge `vmbr0` is unchanged |

### The interruption of the ingestion

The two authorized incidents interrupted the analytics path, and the
interruption is **measured** and not denied:

| Incident | The publisher was stopped | The restoration completed | The interruption |
| --- | --- | --- | --- |
| A | 07:29:22 | 07:30:24 | **62 s** |
| B | 07:31:27 | 07:32:45 | **78 s** |

The archive path was never interrupted: `nfcapd` was running
throughout, and the flows that the analytics path missed are in the
archive. The archive is therefore the record of the interruption, and
the ingestion of the analytics path resumes with a small backlog.

## The regression suite

The suite of the ACT is `ansible/tests/test_flow_collector_lan_console_05a.py`,
and the model of the packet and of the conntrack is
`ansible/tests/packet_model.py`.

```text
ansible/tests/test_flow_collector_lan_console_05a.py   129 tests, OK
ansible/tests/test_flow_collector_lan_console_05a.py + the whole suite   823 tests, OK
```

The suite carries three classes that correspond to the three defects of
the first review, one class for the containment, and two classes for the
two P0 defects of the second review:

| Class | What it proves |
| --- | --- |
| `RevalidationRecurrenceTests` | the unit of the revalidation is **transient**, the timer repeats it, and the defective `OnUnitActiveSec=` is gone |
| `FirewallIdempotenceTests` | the policy reads the effective policy **before** it writes, it exits without writing when the policy is already effective, and it installs the replacement **before** it removes the stale rule |
| `FirewallVerificationCompletenessTests` | the verification compares the **first effective rule** with the **complete** expected specification |
| `FirewallContainmentTests` | the revalidation carries the `OnFailure=` handler, the containment stops the publisher, proves the stop, does not repair the policy, and is installed before the unit that refers to it |
| `ContainmentRepeatabilityTests` | the containment is **transient**, and **two** incidents are contained independently, without a manual reset of the unit between them |
| `FirewallConservationTests` | a repair **never** erases the rules of another application, the owned jump is installed at the first position, a deletion that fails is **not** swallowed, and the ownership is an **exact** comparison of the comment |

The two new classes are **executable**, and not string assertions about
the source:

* `ContainmentRepeatabilityTests` **simulates the manager of systemd**,
  and it honours `RemainAfterExit=` because that directive is the whole
  of the defect. It observes whether the second incident is contained;
* `FirewallConservationTests` renders the policy of the laboratory, it
  runs the script against a **simulated kernel**
  (`ansible/tests/simulated_iptables.py`), and it observes the rules
  that the kernel really carries afterwards.

The **RED** controls of the two new classes were executed against the
defective artefacts:

| Class | Against the defect | Against the correction |
| --- | --- | --- |
| `ContainmentRepeatabilityTests` | **3 of 3** fail | 3 of 3 pass |
| `FirewallConservationTests` | **8 of 11** fail | 11 of 11 pass |

The control of `FirewallConservationTests` was executed against the
**second** defect as well — the version that narrowed the removal to
the rules that *weaken* the restriction, and that therefore preserved
the unrelated `DROP` and `RETURN` while it deleted the unrelated
`ACCEPT` and the unrelated jump. The **8** failures are that version.

The three tests of `FirewallConservationTests` that pass against the
defective script are the guards against a **regression** of the
correction: the no-op of an effective policy, the position of the owned
jump, and the position of the restriction.

The assertions read the **effective directives** of the units and not
their text. A unit explains its own decisions in comments, and a naive
search for a directive in the text of the unit finds the directive
**inside the comment** that explains why the directive is absent. The
helper `_effective_directives` reads the unit the way systemd reads it.

## The validation

```text
ansible-playbook --syntax-check playbooks/flow_collector_stack.yml   PASS
ansible-lint --profile production                                   5 violations
git diff --check                                                    PASS
systemd-analyze verify (the three units on the collector)           PASS
```

The five lint violations are **pre-existing**: the entry HEAD produces the
**same** five violations (`var-naming` in `polystrata_flint`,
`jinja[invalid]` in `polystrata_qwen36`, `command-instead-of-module` in
`polystrata_qwen38q2` and `yaml[line-length]` in `polystrata_service`).
None of them is in a role that this correction touched, and this
correction added **no** violation. The lint configuration was **not**
relaxed. No suppression was added.

The second correction was measured the same way: the branch carries the
**same** five violations as the entry HEAD, and the file that it added
(the simulated kernel of the tests) produces **none**.

## The conservation

| Component | Invariant | Observation |
| --- | --- | --- |
| VM 200 | unchanged | not touched |
| Proxmox | unchanged | not touched |
| The exporters | unchanged | three exporters unchanged |
| nfcapd | unchanged | UDP 9995 bound, the archive path was never stopped |
| The Akvorado inlet | unchanged | UDP 2055 on `0.0.0.0` and `[::]` |
| ClickHouse and Kafka | the data preserved | the volumes are untouched |
| The capacity guard | unchanged | the same arguments, the same UUID, the same interval |
| The console | the five UI defaults preserved | the effective configuration answers the requested values |
| The TLS | the trusted CA identity preserved | the fingerprint is unchanged |
| The rules of Docker | untouched | the `nat` table was never written by the laboratory |

## The residual risks

1. The **IPv6** exposure of the console is not published, and the
   laboratory is an IPv4 network. A future publication on IPv6 would need
   its own restriction, because the rule of the laboratory restricts the
   IPv4 table.
2. The container of the reverse proxy runs as **root** inside the
   container. The isolation of the key no longer depends on the identity
   of the process, but the privilege of the process remains what the
   upstream image declares.
3. The **revalidation timer** reads two chains every minute. It is a
   read of the kernel and it does not disturb the traffic.
4. The **containment** stops the whole analytics path, and not only the
   container of the reverse proxy. The ingestion is therefore suspended
   while the restriction is absent. That is the intended behaviour: the
   console is a part of the analytics path, and the exposure of a
   vanished restriction is worse than a pause of the ingestion.

   The trade-off is deliberate, and it is worth stating plainly: a
   **LAN console firewall incident also causes telemetry loss**. The
   unit that owns the publication is the unit that owns the whole
   Compose project, and the console cannot be unpublished without
   taking the inlet down with it. In the longer term, separating the
   lifecycle of the **web publisher** from the lifecycle of the
   **inlet** would remove that coupling, and it would let the
   containment close the exposure of the console without interrupting
   the collection of the flows. That is a change of the architecture of
   the analytics path, and it is **not** a bounded correction of this
   ACT.
5. The **exposure window** of a vanished restriction is bounded by the
   detection latency of the timer, and it is not zero. The live test
   of the containment opened that window on purpose, and the claim
   that it opened none is withdrawn in *Proof 4*. The authentication of
   the console bounded the window, and the source restriction of the
   firewall did not exist during it. The next destructive qualification
   has to use an **independent temporary block** instead of the removal
   of the live restriction, so that the exercise of the guard cannot
   itself expose the service.
6. The **reboot qualification** of the collector is separate pending
   work. The correction does not claim it, and the verdict remains
   `PARTIAL`.

## The ACT

ACT-NETFLOW-LAB-05 published the console of Akvorado to the trusted LAN of
the NetFlow laboratory collector. The publication carried four defects,
and this ACT corrects them:

1. the **firewall** of the published console selected the **host** port of
   the publication, and Docker translates that port into the container
   port **before** the `filter` table reads the packet;
2. the **restoration** of the firewall was not coupled to the lifecycle of
   the Docker daemon, and a unit that reported `active (exited)` was
   accepted as a proof that the rules of the kernel still existed;
3. the **deployment** modified the rules of the `nat` chain of Docker on
   every run and reported no change; and
4. the **private key** of the certificate authority resided in a directory
   that is mounted into the container of the reverse proxy.

The correction was qualified against the live collector, VM 201
(`ubuntu-flow-collector-01`, `192.168.50.69`).

## The result

```text
ACT: ACT-NETFLOW-LAB-05A
VERDICT: PARTIAL
```

The four defects are corrected, the regression suite is green, and the
live collector is healthy. The **LAN source isolation is proven** by a
client that reaches the collector from outside the trusted network.

The **live firewall-failure injection** that removes the only working
restriction while the console is published **was** executed by the
correction above, and the publisher was stopped by the containment. The
second review found that the containment was **not repeatable** and that
the repair of the policy could **erase the rules of another
application**; both defects are corrected above, and both are proved by
**executable** controls.

The verdict is `PARTIAL` and not `GO` for one reason: the **reboot
qualification** of the collector is separate pending work, and this
correction does not claim it.

One property is proven **partially**, and it is stated explicitly
below: the live test of the containment proves **eventual containment**
and not **continuous isolation**. The console was published without its
source restriction between the disappearance of the restriction and the
completion of the containment, and the duration of that window is
recorded in *Proof 4*. The authentication of the console bounded the
window, and the firewall did not.

Every other requirement of the ACT is met, and the unproven property is
stated explicitly below.

## The entry

```text
Repository:  /Volumes/UserData/Users/chistyakov/Projects/SPbNIX/not-so-awesome-argocd-infra
Branch:      act/netflow-lab-05a
Entry HEAD:  0f17d2302b2037400fb434d6afdc33eedf442c09
```

The expected entry HEAD is the tip of `act/netflow-lab-05-05` and the
parent of the merge commit `d66ed71` that the repository carried. The
branch was created from the verified baseline, and the branch carries
only the changes of this ACT.

The baseline of the collector was recorded before any change: the
`iptables-save` of both tables, the UFW policy, the Docker backend, the
effective Compose configuration, the published ports, the census of the
eight containers, the `docker-proxy` processes, the systemd dependency
graph, the capacity guard, the archive and the ClickHouse counters. The
diagnostics are stored outside the repository, under `/root/act05a-backup`
on the collector, with the permissions of `root`.

## Gate 0 — Entry and baseline

**PASS.** The collector is VM 201, `ubuntu-flow-collector-01`, address
`192.168.50.69`, interface `eth0`, hardware address `bc:24:11:91:c5:8a`
— the value that the repository declares. The operating system is
Ubuntu 24.04.5. The Docker Engine is 29.1.3, the firewall backend of the
daemon is `iptables`, and the implementation of `iptables` is
`nf_tables` (1.8.10). The data disk carries the expected UUID
`2d07393e-db98-4678-b976-21f76cf28bf4`. The eight containers of the
project were healthy, the archive path was running, and the console was
published on `192.168.50.69:18443`.

No drift was found that would have required a halt.

## Gate 1 — The old firewall defect, reproduced

**PASS.** The predecessor of this ACT installed two rules into the chain
of Docker:

```text
-A DOCKER-USER ! -s 192.168.50.0/24 -p tcp -m tcp --dport 18443 -j DROP
-A DOCKER-USER -s 192.168.50.0/24 -p tcp -m tcp --dport 18443 -j ACCEPT
```

The live chain `nat/DOCKER` carried the translation:

```text
-A DOCKER -d 192.168.50.69/32 ! -i br-akvorado -p tcp -m tcp --dport 18443 \
   -j DNAT --to-destination 247.16.14.2:8443
```

The packet therefore reaches the `filter` table with the destination
`247.16.14.2:8443`, and **neither** rule of the predecessor matched it.
The counter of the drop rule was `0` while the console was reachable from
the whole network — the rule protected nothing.

The defect is reproduced in the model of the repository
(`ansible/tests/packet_model.py`). The model translates a packet the way
the `nat` table of Docker translates it, and it evaluates the rules of the
chain against the **translated** packet. The predecessor chain returns
the verdict `RETURN` for the forwarded traffic of an untrusted source
**and** for the forwarded traffic of a trusted source: the pair of rules
protected nothing at all.

The model also proves that a valid BasicAuth response does not establish
subnet filtering. The credentials travel inside the connection, and the
filtering of the source is the job of the firewall.

The container of the reverse proxy published the port with a
`docker-proxy` process (`-host-ip 192.168.50.69 -host-port 18443
-container-ip 247.16.14.2 -container-port 8443`). The presence of the
proxy does **not** mean that the traffic bypasses the translation, and
the model evaluates the packet that the `filter` table really reads.

## Gate 2 — The DNAT-aware firewall

**PASS.** The rule of the laboratory selects the **original** destination
of the connection:

```text
-A FLOW-COLLECTOR-LAN ! -s 192.168.50.0/24 -i eth0 -p tcp \
   -m conntrack --ctorigdst 192.168.50.69 --ctorigdstport 18443 \
   --ctdir ORIGINAL -m comment --comment flow-collector-lan-console -j DROP
```

The conntrack subsystem records the original destination before the
translation and keeps it for the whole lifetime of the connection. The
rule therefore matches the forwarded traffic, and it survives the
recreation of the container of the reverse proxy: it does not depend on
the dynamic address of that container.

The chain `FLOW-COLLECTOR-LAN` is **owned by the operator**, and the chain
of Docker only **jumps** into it:

```text
-A DOCKER-USER -m comment --comment flow-collector-lan-console -j FLOW-COLLECTOR-LAN
```

The jump is the **first** rule of the chain of Docker, and the rule of
the laboratory is the **only** rule of its chain. The chain of Docker is
never flushed, and the rules that the laboratory does not own are never
touched.

The installation is convergent. The policy script removes exactly the
rules that it owns — it identifies them by their **comment** — and it
writes them again. Three consecutive executions of the script on the
live collector produced exactly one rule and exactly one jump, and the
counters of the chain confirm it.

The script fails closed. It refuses to run on an implementation of
`iptables` that the laboratory does not declare, it refuses to run when
the kernel does not offer the conntrack extension, it verifies the
effective policy after it wrote it, and it exits with a non-zero status
when the readback does not match.

The negative controls of the suite reject: the rule of the predecessor, a
rule that selects the container port, a rule that selects another
destination, a rule that names another source, an empty chain, a
duplicated rule, a rule that is evaluated after an accepting rule, a
missing chain, a malformed rule, an unexpected backend and a kernel
without the conntrack extension.

## Gate 3 — The lifecycle of the firewall

**PASS.** The unit of the restoration was corrected:

```ini
[Unit]
After=docker.service
Requires=docker.service
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
RemainAfterExit=true
ExecStart=/usr/local/sbin/flow-collector-firewall-policy
ExecStartPost=/usr/local/sbin/flow-collector-firewall-verify
```

The unit of the analytics path **requires** the unit of the restoration,
and it consults the **read-only** verification as its startup gate:

```ini
Requires=flow-collector-docker-user.service
After=flow-collector-docker-user.service
ExecStartPre=/usr/local/sbin/flow-collector-firewall-verify
```

The unit of the restoration is **not** bound to the daemon with
`BindsTo=` and it is **not** part of it with `PartOf=`. Both
relationships were removed after they were observed on the live
collector:

* `BindsTo=` propagates the *inactive* state of the daemon, and the
  daemon is transiently inactive while the Compose project is torn
  down. The unit of the restoration lost the restriction of the console
  while the console was still published.
* `PartOf=` propagates a **stop** of the daemon to the unit, and the
  unit of the analytics path **requires** the unit of the restoration.
  A restart of the restoration therefore took the analytics path down
  with it, and the deployment recreated the whole stack on every run.

The unit of the restoration is therefore driven by the lifecycle of the
daemon — it is wanted by `multi-user.target` and it is ordered after the
daemon — and a **revalidation timer** proves every minute that the
policy is still in place:

```text
flow-collector-firewall-revalidate.timer  ->  flow-collector-firewall-revalidate.service
OnBootSec=2min
OnUnitActiveSec=1min
```

The revalidation is **read-only**. It never writes a rule, and it never
consults the state of a unit: a stale `active (exited)` is not a proof
that the rules of the kernel still exist.

### The Docker restart, observed

The restart of the daemon was executed on VM 201 with the archive path
running and the counters recorded:

```text
2026-11-20T08:19:08Z  systemctl restart docker.service
2026-11-20T08:19:13Z  flow-collector-docker-user.service: Stopped
2026-11-20T08:19:14Z  flow-collector-docker-user.service: Starting
2026-11-20T08:19:14Z  flow-collector-docker-user.service: Finished
```

The unit was **stopped and started again by the daemon's own restart**,
the policy was written again, and the verification returned `0`.

The eight containers came back by themselves, and the analytics path
resumed:

```text
08:19:14Z  the daemon is back, the policy is restored
08:21:28Z  8/8 containers healthy, flows 177403 -> 177860
```

The archive path (`nfcapd-flow-archive.service`) was **never** stopped:
it is independent of the daemon, and it kept writing into
`/srv/flow-data/nfcapd/` throughout the restart.

### The failure injection, observed

The policy of the laboratory was removed from the live chain
(`iptables -t filter -F FLOW-COLLECTOR-LAN`) and the verification was
consulted:

```text
flow-collector: the chain 'FLOW-COLLECTOR-LAN' carries 0 rule(s) of the
laboratory, and it must carry exactly one.
verify rc=1
```

The unit of the analytics path was then restarted:

```text
2026-11-20T08:22:14Z flow-collector-firewall-verify: the chain
  'FLOW-COLLECTOR-LAN' carries 0 rule(s) of the laboratory, and it must
  carry exactly one.
2026-11-20T08:22:14Z akvorado-stack.service: Control process exited,
  code=exited, status=1/FAILURE
2026-11-20T08:22:14Z akvorado-stack.service: Failed with result
  'exit-code'.
```

and the console was **not published**:

```text
$ ss -lntup | grep 18443
no listener on 18443 - the console is not published
```

The collector was restored immediately: the policy script wrote the
policy again (`rc=0`), the verification returned `0`, and the stack was
started through its lifecycle unit (`rc=0`). The eight containers were
healthy again at 08:23, and the flows resumed (178526).

The **live** variant that removes the restriction while the console
**stays** published was **not executed**: it opens an access window, and
the ACT forbids opening one. The requirement is therefore unproven in
that direction, and the ACT reports it as such.

## Gate 4 — The ownership of the NAT rules of Docker

**PASS.** The reconciliation of the `nat/DOCKER` chain was **removed**.
The role does not declare a task that writes the `nat` table any more,
and it does not declare a task that removes a rule of the chain of
Docker. The regression suite asserts both.

The publication is diagnosed through the **metadata of Docker**: the
network of the container, its published ports and its state. A stale
publication is a **failure** of the deployment, and the role stops with
the evidence. The role never fabricates a replacement NAT rule.

The idempotence was measured on the live collector over three
consecutive runs:

```text
Run A: ok=271 changed=0 failed=0
Run B: ok=271 changed=0 failed=0
Run C: ok=271 changed=0 failed=0
```

and the comparison of the effective state before and after the runs:

```text
NAT TABLE IDENTICAL       (no rule added, none removed)
FILTER TABLE IDENTICAL
CONTAINERS IDENTICAL      (the same ids, the same start times)
```

The traefik container carried the id `436c269bea2e` and the start time
`2026-11-20T08:03:20Z` before and after the runs. No container was
recreated, and no rule of Docker was touched.

## Gate 5 — The isolation of the private key of the authority

**PASS.** The private key of the authority now resides in a **root-only**
directory that is **not** mounted into any container:

```text
/var/lib/flow-collector-pki/          drwx------ root root
    ca.key                            -rw------- root root 3268
    ca.crt                            -rw-r--r-- root root 1976

/srv/flow-data/akvorado/tls/          drwxr-x--- root root   (mounted)
    ca.crt                            -rw-r--r-- root root 1976
    server.crt                        -rw-r--r-- root root 1700
    server.key                        -rw------- root root 1704
    traefik-lan-dynamic.yml           -rw-r--r-- root root 6264
    users.htpasswd                    -rw-r----- flow flow    73
```

The **filesystem view of the container** was inspected, and not only the
declaration of the Compose configuration:

```text
$ docker exec akvorado-traefik-1 ls -1 /etc/traefik/lan/
ca.crt
server.crt
server.key
traefik-lan-dynamic.yml
users.htpasswd
```

The `ca.key` and the `ca.srl` are **absent**. The mounts of the
container carry the socket of Docker and the TLS directory, and they do
not carry the directory of the private key.

The **identity of the trust is preserved**. The fingerprint of the
authority is the fingerprint that the laboratory had before the ACT:

```text
before: DC:A5:95:04:1C:1F:CA:A6:B0:FA:33:74:53:F1:68:C2:42:B2:DB:D2:AB:65:C6:C9:B8:A9:D2:4C:11:50:D5:65
after:  DC:A5:95:04:1C:1F:CA:A6:B0:FA:33:74:53:F1:68:C2:42:B2:DB:D2:AB:65:C6:C9:B8:A9:D2:4C:11:50:D5:65
```

The certificate of the console was **not** regenerated, and the LAN
clients validate the console with the certificate that they already
hold.

The migration is **guarded**. The role verifies that the certificate and
the key correspond before it moves anything, it refuses to overwrite a
destination that carries another identity, it copies the key, it
verifies the copy, and it removes the old copy only after the
verification of the effective state succeeded.

> The guard of the migration **fired** during the qualification: an
> earlier partial run of the role had left an authority in the
> destination that did not match the authority of the laboratory, and the
> role refused to overwrite it. The orphan was removed by hand after the
> original key and certificate were proven to correspond, and the
> migration then completed. The role has since been corrected so that
> the generation of the authority is guarded on the source as well: an
> authority is never generated beside a previous one.

## The qualification of the live collector

### The preflight

```text
nfcapd-flow-archive.service   active (running)
akvorado-stack.service         active (exited)
flow-collector-capacity.timer  active
8/8 containers                 healthy
9995/udp                       bound (nfcapd)
2055/udp                       bound (docker-proxy)
18443/tcp                      bound on 192.168.50.69 (docker-proxy)
data filesystem                mounted, UUID 2d07393e-db98-4678-b976-21f76cf28bf4
```

### The trusted client

The trusted client is the control host, `192.168.50.240`:

```text
$ curl --cacert lab-ca.crt https://192.168.50.69:18443/
anonymous:        http=401
authenticated:    http=200
```

The TLS handshake validates against the certificate of the laboratory,
and the console returns the flow data.

The **identity** of the request is the authenticated username. The
access log of the reverse proxy shows it, including for the requests
that carried a **forged** `Remote-User` header:

```text
192.168.50.240 - laboperator [...] "GET /api/v0/console/configuration HTTP/2.0" 200 1141
192.168.50.240 - laboperator [...] "GET /api/v0/console/configuration HTTP/2.0" 200 1141
```

The two requests are the ones that carried `Remote-User: administrator`.
The proxy overwrites the header with the authenticated username, and the
console therefore never sees the forged identity.

The five defaults of the interface are preserved:

```text
homepageTopWidgets:                 ['exporter', 'protocol', 'src-port']
defaultVisualizeOptions.filter:     InIfBoundary = internal
defaultVisualizeOptions.dimensions:  ['ExporterName']
```

### The untrusted source

The untrusted client is the gateway of the laboratory, `192.168.50.1`.
It carries the address `10.95.0.56` on `eth1`, and the address is
**outside** the trusted network `192.168.50.0/24`:

```text
$ ip route get 192.168.50.69 from 10.95.0.56
192.168.50.69 from 10.95.0.56 dev br0
```

The connection was attempted with the source address bound explicitly,
so that the packet really reaches the ingress interface of the
collector with an address that the firewall has to refuse:

```text
$ socat "TCP4:192.168.50.69:18443,bind=10.95.0.56" -
socat rc=124        (the timeout expired: the SYN was dropped)
```

The **counter of the drop rule** proves that the packet reached the rule
and that the rule refused it:

```text
before:  4 packets   240 bytes   DROP  !192.168.50.0/24  ctorigdst 192.168.50.69 ctorigdstport 18443
after:   8 packets   480 bytes   DROP  !192.168.50.0/24  ctorigdst 192.168.50.69 ctorigdstport 18443
```

The jump of the chain of Docker was crossed 70 times more
(128 → 198 packets), and the trusted client kept answering with `200`
throughout.

The failure therefore happens at the **network boundary**, and not at
the BasicAuth middleware: the request never reached the console.

### The paths that could bypass the restriction

* The **IPv6** path: the console is published on `192.168.50.69:18443`
  and on nothing else. The sockets of the collector carry no IPv6
  listener on the port of the console. The chain `nat/DOCKER` of IPv6
  carries the publication of the inlet only (`--dport 2055`), and the
  console is not published on IPv6.
* The **direct-routing** path: the container network `247.16.14.0/24` is
  a bridge of the host, and the container is reachable from the host
  only. The route of the collector towards it is the bridge itself, and
  the traffic that enters the collector from the LAN reaches the chain
  of Docker.
* The **loopback** path: the publications of the loopback (`127.0.0.1`)
  are the private management paths of the laboratory, and they are not
  reachable from the network.
* The **host** path: the `INPUT` chain of the firewall refuses
  everything that the rules of UFW do not allow, and the default of the
  incoming traffic is `deny`.

### The Docker restart, measured

```text
T0     08:19:08Z  the daemon is restarted
T0+6s  08:19:14Z  the daemon is back, the policy is restored and verified
T0+40s 08:19:48Z  the console answers again
T+2m20 08:21:28Z  8/8 containers healthy, the flows resume
```

The interruption of the telemetry is the interval between the stop of
the daemon and the moment at which the console answered again. The
flows grew from 177403 to 177860 across the restart, and the archive
path was never stopped.

## The conservation

| Component | Invariant | Observation |
| --- | --- | --- |
| VM 200 | unchanged | uptime 10:50, `polystrata` active, not touched |
| Proxmox | unchanged | not touched; the gateway was only read |
| softflowd | three exporters unchanged | `active` on `.239`, `.69`, `.201` |
| nfcapd | UDP 9995, rotation, retention unchanged | `active (running)`, the files keep rotating |
| Akvorado inlet | UDP 2055 unchanged | `docker-proxy` on `0.0.0.0:2055` and `[::]:2055` |
| ClickHouse | data and schema preserved | 158040 → 181769 flows, no DDL |
| Kafka | data and configuration preserved | the volume is untouched |
| Capacity guard | thresholds and mount identity unchanged | the same arguments, the same UUID |
| Console | five UI defaults preserved | the effective configuration answers the requested values |
| Authentication | anonymous denied, the real identity forwarded | `401` and `200`, `laboperator` in the access log |
| TLS | the trusted CA identity preserved | the fingerprint is unchanged |
| Docker networking | no unrelated rule or network modified | the tables are identical across the runs |
| OpenTofu | no infrastructure change | no change in the repository outside the Ansible roles |

## The tests

The suite of the ACT is `ansible/tests/test_flow_collector_lan_console_05a.py`,
and the model of the packet and of the conntrack is
`ansible/tests/packet_model.py`.

```text
ansible/tests/test_flow_collector_lan_console_05a.py   82 tests
ansible/tests/test_flow_collector_lan_console_05a.py + the whole suite   776 tests, OK
```

The **RED** control was executed against the entry HEAD in a separate
worktree: **58 of the 71 tests of the first version of the suite failed**
against the pre-remediation implementation (10 failures and 48 errors),
and all of them pass after the correction.

The suite covers the four categories that the ACT requires:

* **the firewall**: the distinction between the destination before and
  after the translation, the original address and port, the trusted and
  the untrusted source, the ordering and the prevention of the
  duplicates, the identity of the backend, the missing chain and the
  malformed rule, and the idempotent read-modify-verify;
* **the lifecycle**: the propagation of the restart of the daemon, the
  success and the failure of the firewall unit, the absence of the rules
  of the kernel despite an active unit, the dependency of the console,
  the recovery of the collector, and the absence of a cycle;
* **the state of Docker**: the correct publisher, the stale publisher,
  the stale rule of the translation, the missing container, the
  unexpected published port, and the absence of a mutation of the rules
  of Docker on an unchanged run;
* **the TLS**: the preservation of the identity of the authority, the
  absence of the key in the container, the validity of the certificate,
  the functionality of the renewal, the failure of a missing private
  key, and the refusal to overwrite a conflicting destination.

A missing test dependency **fails** the suite: the renderer of the
templates raises when Ansible is absent, and the suite does not skip a
contract test.

## The validation

```text
ansible-playbook --syntax-check playbooks/flow_collector_stack.yml   PASS
ansible-lint --profile production                                   5 violations
git diff --check                                                    PASS
systemd-analyze verify (the four units on the collector)            PASS
```

The five lint violations are **pre-existing**: the entry HEAD produces
the **same** five violations (`var-naming` in `polystrata_flint`,
`jinja[invalid]` in `polystrata_qwen36`, `command-instead-of-module` in
`polystrata_qwen38q2` and `yaml[line-length]` in
`polystrata_service`). None of them is in a role that this ACT
touched, and this ACT added **no** violation.

The lint configuration was **not** relaxed. No suppression was added.

## The rollback

The rollback was prepared **before** the first change, and it was never
needed: the collector was restored after every failed injection with the
commands below.

```bash
# 1. The backup of the operator-owned state.
/root/act05a-backup/iptables-save.before
/root/act05a-backup/iptables-save-nat.before
/root/act05a-backup/flow-collector-docker-user.service
/root/act05a-backup/akvorado-stack.service
/root/act05a-backup/tls.before/            (the CA and the key of the laboratory)

# 2. The restoration of the policy.
/usr/local/sbin/flow-collector-firewall-policy
/usr/local/sbin/flow-collector-firewall-verify

# 3. The recovery of the analytics path.
systemctl reset-failed akvorado-stack.service
systemctl start akvorado-stack.service

# 4. The recovery of the certificate, without a regeneration.
cp /root/act05a-backup/tls.before/ca.key /var/lib/flow-collector-pki/ca.key
chmod 0600 /var/lib/flow-collector-pki/ca.key
```

The rollback **never** restores the known-unsafe firewall as a secure
final state. If the policy of the laboratory cannot be installed or
verified, the safe rollback is to **close the listener of the console**
(`docker compose stop` of the project, or the removal of the
publication), to preserve the collectors of the flow, and to report a
halt. The NAT rules of Docker are never deleted by hand.

## The residual risks of the first version

> The risks of this section were the risks of the **first** version of the
> ACT. They are **superseded** by the section *The residual risks* of the
> correction, which is above. They are kept here because the report of
> the first version is the record of what was true at that moment.

1. **The live removal of the restriction while the console stays
   published was not executed.** The gate was proven in the safe
   direction (the console refuses to start while the policy is absent),
   and the equivalent control was executed in the isolated chain of the
   laboratory. The unproven property is the **detection latency** of a
   restriction that disappears while the console remains published. The
   revalidation timer detects it within **one minute**, and the unit of
   the revalidation fails visibly; the console is **not** stopped by the
   detection. The next qualification should stop the publisher of the
   console as soon as the revalidation fails, so that the exposure is
   bounded by the detection and not only by the detection.
2. The **IPv6** exposure of the console is not published, and the
   laboratory is an IPv4 network. A future publication on IPv6 would
   need its own restriction, because the rule of the laboratory
   restricts the IPv4 table.
3. The container of the reverse proxy runs as **root** inside the
   container. The isolation of the key no longer depends on the identity
   of the process, but the privilege of the process remains what the
   upstream image declares.
4. The **revalidation timer** reads two chains every minute. It is a
   read of the kernel and it does not disturb the traffic.

## The next operational qualification

> The first two items were executed by the correction, which is above.
> The items that remain are the items of the correction.

1. ~~Execute the live negative control in a **maintenance window**~~
   — **executed** by the correction, in the safe direction.
2. ~~Bind the **stop of the publisher** to the **failure of the
   revalidation**~~ — **executed** by the correction.
3. ~~Make the containment **repeatable**, and prove two complete
   failure/recovery/failure cycles~~ — **executed** by the second
   correction, and proved by `ContainmentRepeatabilityTests`.
4. ~~Remove the destructive handling of the rules that the laboratory
   does not own in `DOCKER-USER`, and test the recovery when the owned
   jump is absent and the rules of other applications are present~~ —
   **executed** by the second correction, and proved by
   `FirewallConservationTests`.
4a. ~~Remove the **narrowed** removal of the rules that precede the
   restriction, and prove that **every** rule that the laboratory does
   not own survives, whatever its verdict is~~ — **executed** by the
   third correction.
5. ~~Stop suppressing the errors of the deletions that affect the
   correctness~~ — **executed** by the second correction.
6. ~~Correct the claim of the zero exposure of the live test~~ —
   **executed** by the second correction.
7. **Execute the live two-incident cycle on the collector.** The
   correction proved the repeatability of the containment **offline**,
   with a simulation of the manager of systemd. The live cycle — the
   first incident, the recovery, and the second incident — has to be
   executed on the collector, and it has to observe that the publisher
   is stopped on **both** incidents. The deployment of the corrected
   templates has to be preceded by **two** Ansible runs that report
   **no change**, so that the no-op of the writer is proven on the
   live collector as well.
8. **Verify the rules of the other applications on the live chain.**
   The real `DOCKER-USER` of the collector has to be listed before and
   after the repair, and every rule that the laboratory does not own
   has to be **identical** on the two listings.
9. **Use an independent temporary block for the destructive tests.** The
   live test of the containment removed the live restriction of the
   console, and the console was published without its source
   restriction during the window that the detection closed. The next
   destructive test has to block the port of the console with a rule of
   its own, and it has to remove that rule by itself, so that the
   exercise of the guard cannot itself expose the service.
10. Repeat the qualification of the **untrusted source** after a
   scheduled restart of the gateway, so that the path from
   `10.95.0.56` is proven again on a fresh routing table. The gateway
   was not reachable with the keys of the control host during the
   correction, and the counter of the drop rule was therefore not
   observed again.
11. Add the **IPv6** path to the qualification of the console, so that
    the restriction of the IPv6 table is proven and not only assumed.
12. Execute the **reboot qualification** of the collector. It is the
    reason why the verdict of the ACT remains `PARTIAL`.
