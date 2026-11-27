# 01 - The exit report

**Verdict: `PARTIAL_SOURCE_QUALIFICATION`.**

The Linux qualification was **executed**: a disposable Ubuntu 24.04 amd64 runner, booted
from the repository's own pinned Canonical cloud image, executed the complete focused
lifecycle fixture with **71 scenarios and 0 failures**, and the disposable-systemd witness
of the recovery lifecycle **passed** on it. The production recovery boundary was exercised
on the same runner with the **rendered production units** and harmless substitutes, and
the core of the defect is closed there: the failed activation restores the incumbent
under **its own** unit, and the incumbent is alive in the control group of that unit after
the activation's unit and after the reconciliation's unit are gone. The baseline v2 report
is recomputed and conserved, and the dogfood contract is corrected, frozen and
identity-bound.

The exit is **partial** for two reasons that are disclosed rather than hidden: three of
the seven production recovery witnesses are not established by their own harness (the
production behaviour of one of them is established by the journal of the runner and the
other two are defects of the harness), and the admissibility witnesses of the dogfood
oracles were still running when this report was written.

## What was executed

| item | outcome |
|---|---|
| the focused lifecycle fixture on Linux (71 scenarios) | **71 pass, 0 fail, 0 skipped** |
| the disposable-systemd witness of the recovery lifecycle | **PASS** on Linux |
| the production recovery boundary (the rendered units, the production controller) | W1, W3, W4 **PASS**; W2 **PASS** in one run; W7's production behaviour established (the activation exited with the code 10); W5 and W6 not established by the harness |
| the capture-bound witness (a sustained producer of four gigabytes, an independent sampler) | the peak of the capture file is bounded and measured; the exit status, the signal and the timeout classifications hold; no descendant retains a capture descriptor |
| the admissibility witnesses of the dogfood oracles | **executed and NOT satisfied**: the guard of the frozen commit is broadly red on the disposable runner, the pristine oracle did not fail, and the solutions did not apply |
| the recomputation of the baseline v2 | **PASS**; the report is conserved and the historical comparison is classified |

## The corrections of the source

* the capture of a command is read in **bounded** pieces, the capture file is cut back to
  the limit, and the write that follows a cut lands **at** the cut (the capture is opened
  in append mode);
* a **persistent launcher** inherits the null device and never a temporary capture;
* the disposable-systemd witness of the fixture was corrected three times, and each
  correction is a defect of the witness that the Linux execution exposed: the path of the
  incumbent's program carries a space and the unit quotes it, the pattern of the discovery
  is the `argv[0]` of the program, the units of the witness are unique and the leftovers of
  an earlier witness are removed, and the control program reports the **real** state of the
  incumbent.

## The artefacts

| artefact | identity |
|---|---|
| the production-only review patch | `bundle/production-review.patch`, sha256 in `results/qualification.json` |
| the source HEAD of the patch | `3829047c8328c904e8198152cb450c5b9c9a99eb` |
| the Linux amd64 controller | `a6d522f1c22253f30a2633e15eebbd898e5dc3d138c1b200c298b2347042aa70` |
| the Linux amd64 fixture | `8d2c71710dc59ad454c392eba14b17bf09862e57b7292cb3f5e248a9103db2b6` |
| the frozen oracles, the reference solutions and the defective solutions | `dogfood/`, identity-bound in the contract |
| the pre-existing failures of the frozen commit | `dogfood/known-failures.txt` (18 tests, excluded from the guard by name) |

## What is not established

* three of the seven production recovery witnesses (W2 in one of its runs, W5 and W6) are
  not established by their harness; the witnesses must be corrected before the next ACT;
* the admissibility witnesses of the three dogfood oracles were **executed** on the
  disposable runner and they did **not** hold: the regression guard of the frozen
  commit is broadly red on that runner (the approval census, the cancellation and
  the closure gates among the failures, and not only the eighteen failures that the
  predecessor measured), the task oracle of the pristine checkout did not fail as it
  must, and the reference and the defective solutions did not apply to the
  runner's copy of the tree. The receipts are in `raw/oracle-witnesses.log`. The
  oracles, the solutions and their identities exist and are frozen outside the
  worktree, but their **admissibility is not established**;
runs the controlled dogfood with the schedule of the contract. **A successful closure does
not authorise a live engine activation.** Strata remains the incumbent.
