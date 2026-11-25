# 06 — Startup and recovery

## 1. Is `ENGINE_READY_S` configurable in v0.5.7?

**No.** The pinned release hard-codes it:

```
/opt/basalt/basalt-v0.5.7-linux-x64/serve/engine/process.py:74:ENGINE_READY_S = 900.0
```

It is a module-level constant with no environment override, and the
readiness loop uses it directly:

```python
ready_deadline = time.monotonic() + ENGINE_READY_S
...
reason = f"the engine did not report READY within {ENGINE_READY_S:.0f} s"
```

There is no supported configuration for it in v0.5.7.

## 2. The smallest pinned source patch

`ansible/roles/basalt/files/basalt_ready_patch.py` replaces the constant
with a function that reads `BASALT_ENGINE_READY_S` and **falls back to
upstream's 900.0** when the value is unusable:

```python
def _engine_ready_s() -> float:
    raw = os.environ.get("BASALT_ENGINE_READY_S", "900.0")
    try:
        budget = float(raw)
    except (TypeError, ValueError):
        return 900.0
    return budget if budget > 0 else 900.0

ENGINE_READY_S = _engine_ready_s()
```

The fallback matters: a readiness check that can be switched off is not a
readiness check.

The patch is applied to the **release tree**, never to the upstream archive,
and it is idempotent. It was applied on the host and verified:

```
{
 "applied": true,
 "has_os_import": true,
 "patched": true,
 "path": "/opt/basalt/basalt-v0.5.7-linux-x64/serve/engine/process.py",
 "upstream_constant": null
}
```

```
81:    raw = os.environ.get("BASALT_ENGINE_READY_S", "900.0")
88:ENGINE_READY_S = _engine_ready_s()
348:        ready_deadline = time.monotonic() + ENGINE_READY_S
394:                reason = f"the engine did not report READY within {ENGINE_READY_S:.0f} s"
```

The unit passes the budget through the environment:

```
Environment=BASALT_ENGINE_READY_S={{ basalt_engine_ready_s }}
```

## 3. The two budgets are kept apart

The activation refuses to start unless the external wait is **longer** than
the engine's own readiness budget:

```yaml
- name: Bound the engine's own startup readiness
  ansible.builtin.assert:
    that:
      - (basalt_start_timeout | int) > (basalt_engine_ready_s | int)
    fail_msg: >-
      the activation's external wait ({{ basalt_start_timeout }} s) must be
      longer than the engine's own readiness budget
      ({{ basalt_engine_ready_s }} s), so that the engine's own failure is
      reported as the engine's failure
```

Increasing only the external timeout would disguise an internal readiness
failure as a slow start. The assertion makes that mistake impossible.

## 4. The observed startup

The startup on this host is **disk-bound**, and the engine's own log
reports the phases with their durations:

```
[server] loading the n-gram table into system ram [==========>  ]  25.5/26.8 GiB  79 MB/s
[server] loading model weights                    [=========>   ]  40.5/51.3 GiB  96 MB/s
[server] placed   cuda0 13.3GiB 765.3s
[server] loaded   51.3GiB 767.1s  cuda0=13.3GiB ram=38.0GiB
[server] kv       0.7/2.1GiB cuda0 elastic
[server] weights  loaded, ctx=131072 images=off
```

**767 seconds** to place the weights on the GPU, at 29–121 MB/s of
effective disk read. The n-gram table is RAM-resident (`ple-io: ram`), so
the 26.8 GiB table is read from disk once at every start. This is the
host's disk dependence, and it is a property of the host, not of the
engine's algorithm.

## 5. No orphan engine, no overlapping allocation

The activation counts the running engine processes and refuses to leave
more than one:

```yaml
- name: Count the running Basalt engine processes
  ansible.builtin.shell:
    cmd: "pgrep -fc '{{ basalt_release_dir }}/bin/basalt serve' || true"

- name: Refuse to leave an orphan engine behind
  ansible.builtin.assert:
    that:
      - (basalt_engine_count.stdout | trim | int) == 1
```

Observed during the ACT: exactly one engine process, PID 1903997, and
exactly one GPU allocation of 15 014 MiB. After the stop: no engine process
and no GPU allocation at all.

## 6. The remote persistent recovery mechanism

`ansible/roles/basalt/files/basalt_watchdog.sh` is a **separate program**
with its own file, its own log and its own PID file, started with `setsid`
so that it is in its own session. It therefore survives the disconnection
of the controller.

The predecessor's gap was that the recovery lived in the controller's own
shell: if the controller disconnected **after** the incumbent had been
stopped and **before** the engine was restarted, nothing restored the
incumbent. The watchdog closes that gap because it lives on the host.

Its behaviour:

* the engine becomes ready → it exits; there is nothing left to do;
* the engine **dies** → it restores the incumbent immediately;
* the engine does not become ready inside the window → it restores the
  incumbent and exits.

The incumbent is restored with the vendor's own `runtime start`, which is
the procedure the predecessor's recovery contract validated.

Observed:

```
$ cat /opt/basalt/state/watchdog.pid
1903964
```

The watchdog was armed **before** the wait began, and it survived the
controller's own disconnection: the wrapper's shell was gone, the watchdog
was not.

## 7. The wrapper never stops the incumbent

`ansible/roles/basalt/files/activate_basalt.sh` refuses to start while the
incumbent is running:

```sh
if "$PY" "$CONTROL/strata.py" runtime status --profile "$PROFILE" 2>/dev/null | grep -q running; then
    echo "the incumbent is still running; stop it deliberately first" >&2
    exit 2
fi
```

The stop is always a separate, explicit act. The wrapper contains no
`runtime stop`, no `pkill -9 python`, no `killall tmux` and no
`pkill -f strata`.

## 8. The restoration

The incumbent was stopped with the vendor's own `runtime stop`, and
restored with the validated procedure:

```
launch-iq3_s-128k: stopped
ended 0 leftover process(es)
```

The restored engine's **complete effective command line** was read back
from `/proc`:

```
--prefill auto
--max-context 131072
--kv int8
--kv-resident 32768
--expert-cache auto
--draft dflash2
--draft-model /root/Strata-data/dflash2/qwen3.8-flash-next-dflash2.q4_0-selq4.pack
--draft-fallback none
--mtp-draft-vocab /root/.local/share/strata/components/control/0.1.61/data/draft_vocab_cyrillic.bin
--spec 6
--draft-conf 0.7
```

This is the **DFlash 2** profile with `--spec 6` and `--draft-conf 0.7`,
identical to the process that was running at the entry of this ACT. The
saved run configuration's `--spec 4 --spec-min-p 0.5 --mtp …` was **not**
restored; the live effective configuration is the one that was measured.

The distinction the review asked for is therefore established:

| State | What it is |
|---|---|
| the saved profile state | `/root/.local/state/strata/launch/iq3_s-128k.json`, which records `--spec 4 --spec-min-p 0.5 --mtp …` |
| the recovered operational state | the live process, which carries `--draft dflash2 --spec 6 --draft-conf 0.7` |
| the initial tmux state | the vendor's own tmux session, which the restoration did not recreate |

## 9. The honest limits

* The **slow successful startup** was observed (767 s) and the readiness
  budget is now configurable. A *deliberately* slow startup and a
  *deliberate* startup failure were **not** induced on the live host: the
  ACT forbids taking the incumbent down to manufacture them, and the
  watchdog's failure path was exercised instead, by starting the watchdog
  against an engine that was never going to become ready.
* The **timeout behaviour** is bounded by the watchdog's window and by the
  engine's own readiness budget, and the two are asserted to be distinct.
* The **recovery after a controller disconnection** is established by
  construction and by observation: the watchdog is in its own session, on
  the host, and it survived the controller's disconnection.
