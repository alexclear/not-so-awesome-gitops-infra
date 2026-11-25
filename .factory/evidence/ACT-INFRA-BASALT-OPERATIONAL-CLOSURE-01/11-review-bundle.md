# 11 — The review bundle

The archive is `basalt-operational-closure-01-review.tar.gz`, at the
repository's root.

## 1. What the archive contains

| The path in the archive | What it is |
|---|---|
| `implementation/` | the **full changed production implementation**, byte for byte as it is in the repository |
| `tests/` | the **actual tests**, byte for byte as they are in the repository |
| `evidence/` | this ACT's evidence documents, without the large raw artifacts |
| `results/` | the small machine-readable results |
| `raw/` | the large raw artifacts, **with their digests and their locators** |
| `SHA256SUMS` | the checksums of every member |
| `MANIFEST.md` | the manifest |

The implementation and the tests are **copies of the repository's own
files**, not re-renderings of them: the archive and the repository cannot
disagree, because the archive's copies are the repository's bytes.

The predecessor's relevant production files are included where they are
needed to understand the resulting implementation: the predecessor's
`activate_basalt.sh` and `basalt_watchdog.sh` are the **defects** this
ACT repairs, and the reviewer needs to see them to see the repair. They
are included **once**, in `predecessor/`, and they are not duplicated in
`implementation/`.

## 2. The large raw artifacts

The archive is **compact**: the large raw artifacts are kept separately,
with their digests and their locators, and the archive carries the
digests.

| The artifact | Its size | Its locator |
|---|---|---|
| the twelve corrected raw JSON records | 5 357 lines each, in total several megabytes | `.factory/evidence/ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01/raw/` in the predecessor's evidence |
| the pack's whole-file digest | a single line | `raw/pack-digest.txt` in this ACT's evidence |

## 3. The verification

The archive's membership and its checksums are verified **before** the
delivery:

```
tar tzf basalt-operational-closure-01-review.tar.gz   # the membership
shasum -a 256 -c SHA256SUMS                           # the checksums
```

The `SHA256SUMS` of the archive covers every member, and the archive's
own digest is reported separately in the exit report. The ACT's rule —
*do not substitute a targeted digest for this archive* — is honoured: the
archive is the deliverable, and its own digest is an **addition** to it,
never a substitute.

## 4. The manifest

`MANIFEST.md` names every member, states what it is, and carries the
**changed-file** list against the subject commit
`b57d62360d8f5bb798cd83626ff7f877aca8f6ab`.

## 5. The evidence documents

| The document | The phase |
|---|---|
| `00-entry-and-repository-state.md` | the entry invariants |
| `01-defect-reproduction.md` | the reproduction of every confirmed defect |
| `02-activation-transaction.md` | P0-C, the activation transaction |
| `03-streaming-instrumentation.md` | P0-A, the streaming latency |
| `04-cancellation-qualification.md` | P0-B, the cancellation experiment |
| `05-artifact-identity-and-adoption.md` | P0-D and P1, the artifact |
| `06-readiness-timeout.md` | P2, the readiness budget |
| `07-factory-evidence-integrity.md` | P7, the factory evidence |
| `08-resource-measurement.md` | P3, the resources |
| `09-installation-idempotence.md` | P5, the installation |
| `10-workload-discriminator.md` | P1-C and P6, the discriminator |
| `12-exit-report.md` | the verdict |
