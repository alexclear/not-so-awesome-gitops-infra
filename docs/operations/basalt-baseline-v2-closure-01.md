<!-- The operation report of ACT-INFRA-BASALT-BASELINE-V2-CLOSURE-01.
     The evidence of the ACT is in .factory/evidence/ACT-INFRA-BASALT-BASELINE-V2-CLOSURE-01/:
     the compact qualification result is results/qualification.json, the recomputed
     baseline v2 report is results/baseline-v2-report.md, the dogfood contract is
     results/dogfood-contract-v2.json, and the raw observations are under raw/.
     The raw observations of the predecessor campaign are untouched and verify
     against their own SHA256SUMS. -->

# 01 - The exit report

**Verdict: `PARTIAL_SOURCE_QUALIFICATION`.**

The recovery lifecycle of the incumbent is closed in the source, the executor and the
recovery record are closed and qualified, the baseline v2 report is recomputed from the
raw observations, and the dogfood contract is prepared and validated. The qualification
itself was executed on the host of this environment: the environment has **no Linux
host**, no container runtime and no permitted SSH to the inference host, and the
disposable-systemd witness of the recovery lifecycle needs Linux, a service manager and
root. The witness is therefore **authored and skipped**, and a skip is not a pass. The
Linux amd64 executable is built and its identity is established; it was **not deployed**
to the inference host, and no engine was activated.

## What changed

| area | the change | the witness |
|---|---|---|
| P0 | the incumbent is restored by **starting its own persistent unit**; the unit owns its processes, and the record reaches `RESTORED` only when the unit owns the incumbent and the record is durable | the fixture (ownership) and the disposable-systemd witness (skipped outside Linux) |
| P0 | the **deployment gate**: an installed controller whose digest differs from the qualified artifact may not interrupt the incumbent (exit code 10) | the fixture, and the role's own assert |
| P1 | the read of a capture is **bounded**, and the capture file is cut back to the limit | the fixture |
| P1 | a **persistent launcher** inherits the null device and never a temporary capture | the fixture |
| P1 | the arbitrary acceptance of a legacy recovery-contract identity is **removed**; a historical identity is verified byte by byte or the record needs a migration | the fixture |
| P2 | the report is **computed** from the raw A/B/A' results; `PP512` is renamed `PP1536` by its measured prompt; the historical `PP512` comparison is removed; the incremental and the replay tables carry the engine's own counters; the drift is not observable in the thirteen cells that A' did not measure | `scripts/basalt_baseline_v2_report.py` |
| P3 | three bounded tasks with a negative and a positive witness each, the oracle rule per task, the clean frozen state, the disposable worktrees, the noninteractive approval and the explicit budgets | `scripts/basalt_dogfood_contract_check.py` |
| P4 | the temporary probes are removed, the whitespace failure is corrected, the changes are committed locally | `git diff --check` is clean |

## The qualification

| item | value |
|---|---|
| the fixture (the host of this environment) | 69 scenarios, 0 failures, 2 skipped |
| the ansible witnesses | 151 scenarios, 0 failures |
| the Linux amd64 executable | `dfa4918791f3d41351c5d7651277b61b068d19b80fe44d16474a2e986a30383e` |
| the Linux amd64 fixture | `93015b876cd5f36b1fff53a8c9314b4ed4cea9aab4564c66a67172c6f178c1c4` |
| the Linux qualification | **not executed**: no Linux host, no container runtime, no permitted SSH |
| the deployment | **none**: the inference host was not touched |

## The defects of the predecessor, and their state

1. **The incumbent that the failed activation restored belonged to the activation's
   control group**, and the service manager killed it with that group. The defect is
   closed in the source: the restoration starts the incumbent's **own** unit, the
   ownership is part of the postcondition of the restoration, and the activation adopts
   an incumbent that runs outside its own unit before it interrupts it. The witness that
   observes the survival of the restored incumbent across the end of the activation's
   unit is authored and **skipped** here.
2. **An installed controller that was not the qualified build** could interrupt the
   incumbent. The identity of the installed controller is now compared with the
   identity of the qualified artifact before the lock and before every mutation, and
   the deployment refuses to install an executable whose identity differs.
3. **The capture of a command was read whole**, and a persistent launcher inherited the
   temporary capture. The read is bounded, the capture file is bounded, and the
   launcher inherits the null device.
4. **An arbitrary recovery-contract identity was accepted**, and the command vectors of
   such a record were executed. The identity is verified exactly, or the record is
   refused and it needs an explicit migration or an operator recovery.
5. **The report of the baseline v2 mis-mapped its columns**, compared a regenerated
   prompt with a historical one, and presented rates as counts. The report is now
   computed, and the corrections are visible in `results/baseline-v2-report.md`: the
   historical comparison keeps the cells whose prompt is the same prompt and **excludes**
   the regenerated case with the reason stated.

## What is not established

* The Linux execution of the qualification, and with it the disposable-systemd witness
  of the recovery lifecycle.
* The **compaction** of the context is not a cell of the frozen suite: no arm measured
  it, and nothing in the recomputed report speaks of it.
* The dogfood is **prepared and not executed**: no inference task ran in this ACT.

## The next step

The Linux amd64 executable and the fixture are qualified by their identity and by the
host's qualification. The operator runs the fixture on a Linux host with a service
manager and root, and the disposable-systemd witness is the last unexecuted witness of
the recovery lifecycle. **A successful closure does not authorise another live
activation.** Strata remains the incumbent.
