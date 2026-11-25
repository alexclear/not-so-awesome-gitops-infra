# 12 — The review bundle

The bundle is at `.factory/evidence/ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01/bundle/`.

It is **compact by construction**: the raw benchmark JSON does not consume the
digest budget. The raw artifacts are preserved **separately**, under the
evidence root's `raw/` directory, with their content hashes recorded.

## 1. The bundle's contents

| Directory | Contents |
|---|---|
| `implementation/` | every changed and new implementation file: `harness.py`, `promptlib.py`, `make_suite.py`, `memguard.py`, `pack_identity.py`, `basalt_ready_patch.py`, `cancel_probe.py`, `compare.py`, `activate_basalt.sh`, `basalt_watchdog.sh`, `verify_pack_full.sh`, plus the retained `build_pack.sh`, `verify_pack.sh`, `agentic.py` and `collect.py` |
| `role/` | the **whole** Basalt role (`defaults/`, `tasks/`, `templates/`, `files/`, `handlers/`, `meta/`) and both playbooks, `basalt.yml` and `basalt_activate.yml` |
| `tests/` | the new negative-fixture suite `test_basalt_harness_corr01.py`, the role and guard suite `test_basalt_corr01_role.py`, and the predecessor's suite `test_basalt_role.py` as it now stands |
| `results/` | the compact per-repetition counters for A, B and A′, the comparison, the two defect reproductions, the cancellation probe and the memory-guard and readiness-patch records |
| `evidence/` | this ACT's evidence documents, including the P0 counter audit and the exit report |
| `SHA256SUMS` | the bundle's own manifest |

## 2. The compact per-repetition counters

`results/per-repetition-counters.json` carries, for each of the three runs
and each of the fourteen cells, every repetition's status, terminal stream
state, finish reason, prompt tokens, cached tokens, newly processed tokens,
the engine's own prefill count, the completion tokens, the timings, the
engine's decode rate, the drafted and accepted token counts, the
**transmitted request's** SHA-256 and the cold-validation verdict.

It does **not** carry the prompt bodies, which are what made the
predecessor's files large and what a reviewer does not need to judge a
counter.

## 3. The verification

`verify_bundle.py` checks the bundle **before** publication, and it
exits non-zero when the bundle is not publishable. It checks that:

* every required implementation, role, test, evidence and result file is
  present — the ACT's explicit requirement that the bundle "actually
  contains the implementation files";
* the bundle's own `SHA256SUMS` verifies, entry by entry;
* the bundle stays inside its 16 MiB budget;
* the raw results do not consume more than 60 % of it.

Observed:

```
manifest: 58 entries verified
bundle size: 594715 bytes (0.6 MiB)
raw results share: 22.5 %
the bundle is publishable
```

The verifier was itself exercised against a deliberately broken bundle:
its first run **failed**, because the manifest carried absolute paths and
the raw results took 87.2 % of the bundle. Both defects were real and both
were fixed. The verifier is not decorative.

## 4. The raw evidence, preserved separately

| Artifact | Path | Size |
|---|---|---:|
| Strata, corrected | `raw/strata-corrected.json` | 254 049 B |
| Basalt, corrected | `raw/basalt-corrected.json` | 264 845 B |
| Strata, restored, corrected | `raw/strata-restored-corrected.json` | 253 132 B |
| the frozen suite | `raw/suite.json` | 2 970 181 B |
| the defect reproduction | `raw/repro-legacy.json`, `raw/repro-fixed.json` | 12 325 B, 11 796 B |
| the cancellation probe | `raw/cancel-probe-basalt.json` | 3 906 B |
| the comparison | `raw/comparison.json` | 19 745 B |
| the readiness patch record | `raw/ready-patch.json` | 162 B |
| the memory-guard failure record | `raw/memguard-failure.json` | 68 B |

The suite's SHA-256 is `5449af4792c8a08d3cac53cf8a5476001ca0260e1d92fe4579fd5c38b31af67c`,
and it is recorded in every result file's `suite_sha256` field.

## 5. The predecessor's evidence

The predecessor's evidence is **not** in this bundle. It is in its own
directory, `.evidence/ACT-INFRA-BASALT-STRATA-COMPARISON-01/`, and it is
byte-for-byte unchanged: 37 of 37 files verify against its `SHA256SUMS`.
The two directories are separate so that a reviewer can diff the
predecessor's conclusion against this ACT's conclusion without the
predecessor's files having been touched.
