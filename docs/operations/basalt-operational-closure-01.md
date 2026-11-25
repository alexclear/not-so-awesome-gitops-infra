# The Basalt operational closure

**ACT:** `ACT-INFRA-BASALT-OPERATIONAL-CLOSURE-01`
**Target:** `192.168.50.111` (`asus-x99-deluxe-ii`)
**Predecessor:** `ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01`

## What this ACT is about

The corrected benchmark is **frozen**. This ACT is about the
**operational lifecycle**: the activation, the recovery, the artifact's
adoption, the readiness budget and the cancellation's integrity.

The predecessor had **two** activation authorities — the wrapper's
detached watchdog and the Ansible task file's direct systemd start —
and neither established the invariant the host needs:

> No operation may interrupt the incumbent until a host-local recovery
> transaction is persistently recorded, independently armed and verified.

## The activation

There is now **one** activation authority: the host-local transaction of
`ansible/roles/basalt/files/basalt_transaction.py`.

```
NEW → CONTRACT_VALIDATED → RECOVERY_ARMED → INCUMBENT_STOPPED
    → BASALT_STARTED → BASALT_READY → COMMITTED
```

with `ROLLING_BACK → ROLLED_BACK | FAILED` on every failure after the
recovery is armed.

The recovery supervisor (`basalt-recovery.service`) is the **single**
rollback owner. It is a systemd unit and not a detached shell, so the
host's service manager knows about it: it cannot be orphaned, and it
cannot race a second owner.

The wrapper `activate_basalt.sh` is a front end of the transaction, not a
second mechanism.

### The operator's procedure

```sh
# the activation, through the transaction
/opt/basalt/activate_basalt.sh

# the transaction's own state
/opt/basalt/basalt_transaction.py --state-dir /opt/basalt/state \
    --status --profile launch-iq3_s-128k \
    --control /root/.local/share/strata/components/control/0.1.61/strata.py \
    --python /root/.local/share/strata/components/control/0.1.61/python/bin/python3.12 \
    --unit basalt --recovery-unit basalt-recovery \
    --release-dir /opt/basalt/basalt-v0.5.7-linux-x64 \
    --base-url http://127.0.0.1:18081 \
    --key-file /opt/basalt/keys/basalt.key \
    --model qwen3.8-flash-next-iq3_s
```

The transaction's journal is `/opt/basalt/state/transaction.jsonl`.

### The bounds

| The budget | The value |
|---|---|
| the engine's own readiness budget | `basalt_engine_ready_s` = 900 s |
| the transaction's model-load budget | 1800 s |
| the incumbent's release budget | `basalt_stop_timeout` = 120 s |
| the incumbent's restoration budget | `basalt_start_timeout` = 1200 s |
| the service manager's start deadline | 3600 s |

The engine's start on this host is **disk-bound**: the 26.8 GiB n-gram
table is placed in about 374 s at 69–80 MB/s, and the 51.3 GiB of the
model weights follow. Nothing must compete for the disk during a
measured start.

## The artifact

The model pack is **adopted**, never rebuilt. The disposition is
explicit:

| The disposition | What happens |
|---|---|
| `VERIFIED_MATCH` | adopt |
| `PRESENT_UNPINNED` | verify, then adopt — with an explicit authorization |
| `DIGEST_MISMATCH` | **halt** and preserve |
| `ABSENT` | build — with an explicit authorization |
| `REPLACEMENT_AUTHORIZED` | a separate candidate, verified, then atomically promoted |

A digest mismatch is a **halt**, never an authorization to replace the
artifact.

## The readiness budget

`basalt_ready_patch.py` makes the engine's readiness budget
configurable, and it **rejects** every unusable value: an empty value,
an invalid string, zero, a negative value, NaN, an infinity and any value
outside `[1, 86400]` seconds. An unusable value is a loud failure at the
start, not a silent fallback to the default.

## The cancellation probe

`cancel_probe.py` requires a **structured fact/value** oracle: the
value must be present, and a stale value is a failure. The predecessor's
oracle scored eight deliberately wrong answers 8/8; the repaired one
scores them 0/8.

The probe reports `EXECUTED`, `NOT_EXECUTED` or `INDETERMINATE` for each
stage, and it exits non-zero whenever it does not qualify. A client
closing its socket is **not** sufficient proof of a cancellation during
the prefill.

## The verdict

```
PARTIAL_OPERATIONAL_QUALIFICATION
```

The two remaining items are the **operating-context cancellation cycle**
and the **upstream verifier's full content comparison**. Both are
bounded operations on the host, and both are the natural next step
before an operator-authorized ClineMM trial.

**Strata remains the incumbent.**
