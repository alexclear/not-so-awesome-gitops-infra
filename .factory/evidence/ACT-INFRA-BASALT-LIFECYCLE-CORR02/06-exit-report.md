# 06 — the exit report

## Verdict

`PARTIAL_SOURCE_QUALIFICATION`

## What was established

* one authoritative Nim implementation of the lifecycle, with five
  commands and one machine-readable answer for each of them;
* one durable recovery record, written, synchronised and renamed into
  place before the incumbent is interrupted;
* one exclusive ownership mechanism, an advisory whole-file lock that
  the kernel releases when the process dies;
* one reconciliation path, shared by the explicit restoration and by the
  recovery of an interrupted operation, which never resumes a forward
  activation;
* the eight invariants I1–I8, each with a witness in the source and in
  the behavioural fixture;
* the nine mandatory scenarios, all of them passing on Linux amd64;
* the elimination of 1533 lines of Python lifecycle, of the shell
  wrapper and of the recovery unit.

## What was not established

* **No live activation.** The ACT forbids it, and the incumbent Strata
  is untouched. The dispositions of I1–I8 are the dispositions of the
  source and of the fixture.
* **The residency contract needs the engine's own report.** The
  controller requires the status surface of the engine to report the
  residency of the `experts` and of the `ple` components. The surface of
  the pinned release does not expose them in a documented form, so the
  readiness cannot be qualified live. The controller fails closed: an
  unreported component is not a resident component, and the activation
  would be refused rather than declared ready.
* **The behaviour of the host changes.** The engine's unit no longer
  restarts itself: the failure of the engine now restores the incumbent
  instead of resuming the activation. This is the safe direction, and it
  is an operational change that the next live qualification must observe.

## The next step

A single live qualification on the inference host, with the residency
surface of the engine confirmed first. The verdict of this ACT does not
authorise it.
