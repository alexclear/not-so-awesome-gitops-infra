# 00 — Entry state and repository invariants

**ACT:** `ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01`
**Target:** `192.168.50.111` (`asus-x99-deluxe-ii`)
**Predecessor:** `ACT-INFRA-BASALT-STRATA-COMPARISON-01`
**Expected entry HEAD:** `d18f497c5d62dc15b2e241f1897b2599b237aeec`

## 1. The actual entry HEAD

The ACT's expected entry HEAD is `d18f497c…`, but the repository was **not** at that
commit when this ACT began. It was two commits ahead, on the predecessor's own
branch:

| Item | Value |
|---|---|
| Actual HEAD at entry | `22b09716abcb75ccf3f8dfd75085b2316ddb22c0` |
| Branch | `act/basalt-strata-comparison-01` |
| HEAD subject | `docs(basalt): bind the gate summary of the Basalt comparison` |
| Expected by the ACT | `d18f497c5d62dc15b2e241f1897b2599b237aeec` |
| Difference | two commits: `38e384a` (the Basalt role and the comparison) and `22b0971` (the gate-summary binding) |

The discrepancy is recorded rather than "corrected": `d18f497c` is the commit the
predecessor ACT started from, and the two commits on top of it **are** the
predecessor's own work. Rewinding to `d18f497c` would discard the predecessor's
implementation, which this ACT is required to *repair* rather than to delete. The
work therefore continues from the predecessor's tip, and the delta of this ACT is
the set of files listed in `13-review-bundle.md`.

## 2. The predecessor's evidence is intact and verified

| Item | Value |
|---|---|
| Predecessor evidence directory | `.evidence/ACT-INFRA-BASALT-STRATA-COMPARISON-01/` |
| `SHA256SUMS` entries | 37 |
| `sha256sum -c SHA256SUMS` | **37 of 37 OK**, exit 0 |
| Modification by this ACT | **none** — the predecessor's files are byte-identical |

The predecessor's evidence is read-only for the whole of this ACT. Every
corrected conclusion is published **separately**, under
`.factory/evidence/ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01/`.

## 3. The predecessor's verdict is suspended, not deleted

The predecessor's `17-exit-report.md` records `QUALIFIED_BASALT_PREFERRED`. That
verdict is **suspended** pending this ACT, and the predecessor's results are
preserved as *historical experimental observations* with their limitations stated
explicitly. They are not deleted, and they are not rewritten.

## 4. The host's state at entry

| Item | Value |
|---|---|
| Strata | **running**, PID 1868073 (the engine), 1868051 (the HTTP server), 1868044 (the supervisor) |
| Strata's live command line | `--draft dflash2 --spec 6 --draft-conf 0.7 --max-context 131072 --kv int8` |
| Basalt | **stopped** (`systemctl is-active basalt` → `inactive`) |
| Basalt's model pack | present, `/opt/basalt/models/Qwen3.8-FN-IQ3_S.basalt`, 87 643 882 440 bytes |
| Host memory | 96 460 MiB total, ~32 GiB available with the incumbent running |
| GPU | one RTX 5060 Ti, 16 311 MiB |
| cgroup v2 | available, with the `memory` controller delegated to the root's subtree |
| `systemd-run` | available (systemd 255) |

The entry invariants are therefore satisfied: **Strata is running and Basalt is
stopped.**

## 5. What this ACT did not do

* It did **not** reinstall Basalt, rebuild the engine, reconvert the model or
  upgrade either inference engine.
* It did **not** run the existing Basalt installation playbook. The
  predecessor's role rebuilt the model pack whenever the recorded digest was
  empty, which on this host means an 81.6 GiB reconversion on slow storage on a
  host that is already known to suffer OOM failures. The role was **corrected
  first** (`ansible/roles/basalt/tasks/main.yml`, the *disposition* logic) and
  only then were its individual components exercised.
* It did **not** change drivers, the kernel, swap, firmware, GPU clocks or
  system-wide CUDA.
* It did **not** push, merge, roll out to the fleet or migrate a client.

## 6. The connection

The controller reaches the host as `chistyakov@192.168.50.111` with
passwordless `sudo`. The SSH agent's socket is not in the environment of the
tool runner by default; it is
`/private/tmp/com.apple.launchd.d79HgW0fyF/Listeners`, and it is exported for
every remote command. The key fingerprint recorded in the predecessor's evidence
is preserved: the same API key file is used, and the harness records only its
SHA-256 prefix.
