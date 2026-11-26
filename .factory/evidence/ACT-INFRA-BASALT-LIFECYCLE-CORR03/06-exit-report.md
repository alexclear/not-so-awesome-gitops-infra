
# 06 — The exit report

**Verdict: `READY_FOR_SINGLE_LIVE_QUALIFICATION`.**

The two production counterexamples are closed in the source, and the
final linux/amd64 executable is built with the pinned compiler 2.2.4.

* **The residency integration.** The specification is normalised exactly
  once; the extraction, the evidence of the log and the merger speak the
  same names; the merger leaves exactly one observation per required
  component; the readiness is evaluated by the one shared rule; and the
  evidence is bound to the identity of the invocation that is running
  now. An unknown identity authorises nothing.
* **The restoration authorization.** Two explicit branches, and every
  other observation forbids the start of the incumbent. The unchecked
  prior process list is gone, and an unknown unit state is not an
  absence.

The four new witnesses fail against the predecessor's code and pass
against the corrected code: the reproduction is in
`raw/defect-reproduction-summary.txt`.

Thirty-four scenarios, thirty-four passes; 234 ansible tests of the role,
no failure; the linux/amd64 executable is
`cffb949a3cb38e0579461514d8396d145f2396dec279b6951999c7188870d7a5`.

**What this verdict is not.** It is not a live activation: no activation
was executed, and none is authorized by it. The residency evidence was
not exercised against a live engine, the production units were not
installed in the system manager of the host, and the linux/amd64 binary
was built here and not executed here. **Strata remains the incumbent.**
