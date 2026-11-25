# 01 — the architecture and what it consolidated

## Before

| Component | Lines | Role |
| --- | --- | --- |
| `basalt_transaction.py` | 1131 | the activation authority, with an adapter layer and a request/acknowledgement protocol |
| `basalt_recovery.py` | 331 | an independently running supervisor that owned the rollback |
| `activate_basalt.sh` | 71 | a third front end with its own timeouts |
| `tasks/activate.yml` | 320 | installed the two units, started the unit directly, checked the status itself |
| `basalt_recovery.service.j2` | 28 | the supervisor's unit |

Four owners of the lifecycle, a detached watchdog that the predecessor had
already removed once, and a protocol in which an acknowledgement could be
stale.

## After

| Component | Role |
| --- | --- |
| `nim/basaltctl/src/lifecycle.nim` | the single authority: `activate`, `performRestore`, `reconcile`, `validate`, `status` |
| `nim/basaltctl/src/store.nim` | the single durable recovery record and the single exclusive ownership |
| `nim/basaltctl/src/backend.nim` | the host observations, typed |
| `nim/basaltctl/src/exec.nim` | the bounded execution of an external command |
| `nim/basaltctl/src/http.nim` | the bounded client of the engine's own surface |
| `nim/basaltctl/src/sha256.nim` | the verification of the installed pack |
| `ansible/roles/basalt/tasks/*.yml` | distribute, render, install, invoke |

The four owners became one. The request/acknowledgement protocol
disappeared because the durable record **is** the acknowledgement: the
record carries the contract and the operation identity, it is written
before the incumbent is interrupted, and it is the thing that the
reconciliation reads.

The independently running supervisor disappeared because the service
manager supervises the reconciliation unit, and because the
reconciliation is a procedure of the same program that performs the
activation. There is no second process that could own the restore.

The wrapper disappeared because there is nothing left to wrap.

## The new shape

```
$ basaltctl validate  --config /opt/basalt/basaltctl.json
$ basaltctl status    --config /opt/basalt/basaltctl.json
$ basaltctl activate  --config /opt/basalt/basaltctl.json
$ basaltctl restore   --config /opt/basalt/basaltctl.json
$ basaltctl reconcile --config /opt/basalt/basaltctl.json
```

Every command answers with one JSON document and with an exit code that
is the machine-readable result. The exit codes are documented in
`nim/basaltctl/README.md`.
