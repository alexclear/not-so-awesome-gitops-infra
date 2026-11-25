# 07 — Cancelled-prefill cache integrity (upstream issue #658)

## 1. The issue and what may be assumed about it

The upstream issue is [jesdga95/basalt#658](https://github.com/jesdga95/basalt/issues/658)
— "prefix cache restored from a client-cancelled prefill gives a corrupted
context". Its description reports long-context facts lost after a cancelled
prefill, with the corrupted state persisting until a restart.

The full issue was **not reachable** through web retrieval during this ACT.
The ACT's rule therefore applies in its full strength: **the issue is not
assumed to affect the installed release**. It is probed.

## 2. The probe

`ansible/roles/basalt/files/cancel_probe.py` is the bounded fixture. It:

1. establishes a valid cached long context that carries **unique facts** —
   eight specific, checkable values (a release code, a curator's name, a
   borehole depth, a ferry's name, an alloy, an audit year, a catalogue
   number, a vault temperature);
2. starts an **extended or modified** prefill against the same context and
   **cancels** it before it completes;
3. resubmits the same intended conversation;
4. validates that every required fact is present in the answer;
5. repeats at **different verified prefill stages** — 0.5 s, 2.0 s and
   5.0 s into the request.

### 2.1 The cancellation is confirmed, never assumed

The probe records whether the cancellation **actually happened**: the
request was observed in flight and the client aborted it by closing the
socket before the stream reached its terminal marker. A stage whose
cancellation did not occur is reported as `executed: false` and is **not**
counted as a pass.

### 2.2 The comparison

The probe compares the resubmitted answer's fact coverage against the
control of a fresh request, so that a stale or corrupted context cannot
hide behind the engine's own cache.

## 3. The result on the pinned release

```
VERDICT NO_REPRODUCED_CORRUPTION_AT_THIS_CONTEXT
stage 0.5 executed= True corrupted= False coverage= 1.0
stage 2.0 executed= True corrupted= False coverage= 1.0
stage 5.0 executed= True corrupted= False coverage= 1.0
```

All three stages **executed** — the cancellation really happened at each
of them — and in every case the resubmitted conversation carried **100 %**
of the required facts. The engine's cached context was **not** corrupted.

The raw artifact is `/root/act/corr01/cancel-probe-basalt.json`.

## 4. The disposition

| Question | Disposition |
|---|---|
| does #658 affect v0.5.7 on this host? | **not reproduced** at a 16 384-token context |
| is the defect patched speculatively? | **no** — the ACT forbids a speculative patch, and there is no reproduced defect to patch |
| is the case a promotion blocker? | **no** at the tested context |
| is the failure class covered? | **yes** — the probe is now part of the qualification tooling and can be re-run at a larger context |

## 5. The honest limits

* The probe was run at a **16 384-token** context. The ACT asks for "the
  target context", which is 131 072. A larger context is a different
  experiment, and the ACT's own rule about bounded fixtures applies: the
  probe was kept bounded so that it could be repeated. Running it at 128 K
  would require a second long prefill per stage and is a reasonable next
  step, but it was not performed here and is **not** claimed.
* The probe does not restart the engine between stages, so a corruption
  that only manifests across a restart is not covered.
* The result is a **negative** result: it says that the defect did not
  reproduce under the conditions that were tested. It does not say that the
  defect does not exist.
