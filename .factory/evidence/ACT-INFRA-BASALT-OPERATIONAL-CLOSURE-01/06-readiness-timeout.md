# 06 — P2: the readiness timeout hardening

## 1. The defect

The predecessor's patch resolved the engine's readiness budget with a
bare `float()` conversion and a fallback:

```python
try:
    budget = float(raw)
except (TypeError, ValueError):
    return 900.0          # <- a silent fallback
return budget if budget > 0 else 900.0
```

That has three defects:

1. every unusable value was **silently replaced** by the upstream
   default, so the budget the engine actually used was never the budget
   the operator configured;
2. an **infinity** passed the `> 0` test, and an infinite readiness
   budget is exactly the unbounded wait the patch exists to prevent;
3. a value **outside the approved operational range** was accepted, so
   the budget could be made to wait for a day.

The ACT requires the effective readiness timeout to be **finite, positive
and bounded**, and every unusable value to be **rejected loudly**.

## 2. The repair

`basalt_ready_patch.resolve_ready_seconds()` is the strict resolver, and
the patched source raises at import time for an unusable value — so a
misconfigured host fails at the start rather than hanging for ever.

| Input | The predecessor | The repair |
|---|---|---|
| absent | 900.0 | 900.0 |
| `"1200"` | 1200.0 | 1200.0 |
| `""` | 900.0 | **rejected** |
| `"   "` | 900.0 | **rejected** |
| `"abc"` | 900.0 | **rejected** |
| `"0"`, `"0.0"` | 900.0 | **rejected** |
| `"-1"`, `"-0.5"` | 900.0 | **rejected** |
| `"nan"` | 900.0 | **rejected** |
| `"inf"`, `"-inf"` | **inf** — unbounded | **rejected** |
| `"86401"` (out of range) | accepted | **rejected** |
| `"1.0"` (the lower bound) | accepted | accepted |
| `"86400.0"` (the upper bound) | accepted | accepted |

The approved range is `[1.0, 86400.0]` seconds, and it is a **constant**
of the module, not a parameter of the call.

## 3. The identities of the patched file

The patch records **both** identities:

| | |
|---|---|
| the original file's SHA-256 | recorded by `--check` and by the report |
| the patched file's SHA-256 | recorded after the patch |
| the upstream constant | recorded (`900.0`) |

The report is written to `--report <path>` and carries the whole
identity. The patch is **idempotent**: a second application changes
nothing.

## 4. The monotonic overall deadline

The patch's budget is the **engine's own** readiness budget. It is not
the transaction's deadline and it is not the service manager's start
deadline. The three are kept apart:

| Budget | Owner | Value | The relation |
|---|---|---|---|
| the engine's readiness budget | the engine | `basalt_engine_ready_s` = 900 s | — |
| the service manager's start deadline | systemd | `TimeoutStartSec=3600` | longer than the engine's |
| the transaction's load budget | the transaction | `load_timeout_s` = 1800 s | longer than the engine's |

The activation **asserts** the ordering **before** anything is started:

```yaml
- (basalt_engine_ready_s | int) > 0
- (basalt_engine_ready_s | int) < 86400
- (basalt_start_timeout | int) > (basalt_engine_ready_s | int)
- (basalt_start_timeout | int) < 86400
- (basalt_start_delay | int) > 0
```

The predecessor validated the budget **after** the service had already
been started — and therefore already holding the GPU. The assertion is
now the **first** thing the activation does.

## 5. The measurement, and the budget it forces

The live cycle established that upstream's 900-second budget is
**shorter than this host's real start**:

```
[server] loading the n-gram table into system ram   26.8 GiB   374.1 s
[server] loading model weights                        51.3 GiB   ~1 600 s
[server] error: the engine did not report READY within 900 s
```

The engine's own log reports the failure as its own, and the engine
exits. This is exactly the defect the readiness patch exists to repair:
*a slow-but-successful start that is indistinguishable from a hung
one*. The patch made the budget configurable; the budget now has to be
set from the **measurement** and not from upstream's default.

| The budget | Before | After |
|---|---:|---:|
| `basalt_engine_ready_s` — the engine's own readiness budget | 900 | **3600** |
| `basalt_start_timeout` — the activation's external wait | 1200 | **4200** |
| the transaction's model-load budget | 1800 | **4200** |

The ordering is preserved and is still asserted **before** anything is
started: the external wait is longer than the engine's own budget, so
the engine's failure is reported as the engine's failure and the
activation's own budget does not expire first.

The measurement is recorded in the role's defaults, next to the value,
with the reasoning — so that the next operator reads the *reason* and
not only the number.

## 6. The qualification

The 20 tests in `ansible/tests/test_basalt_closure_readiness.py` are
behavioural: they execute the **actual** resolver and the **actual**
patched source, and they compile and execute the patched module with
each unusable value to prove that it raises.

The startup-failure and timeout handling are qualified through the
transaction's synthetic service adapters: the failed engine start, the
failed readiness, the failed inference and the failed residency are
each injected, and each one drives the transaction into the rollback.
