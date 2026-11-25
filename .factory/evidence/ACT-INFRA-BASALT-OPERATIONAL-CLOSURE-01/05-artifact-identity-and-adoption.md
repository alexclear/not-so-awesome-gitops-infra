# 05 — P0-D and P1: the artifact identity and its adoption

## 1. The contradictory claims of the predecessor

Three of the predecessor's documents contradict each other. The ACT asks
for them to be reconciled, and the reconciliation is:

| Claim | `05-artifact-adoption.md` | `09-corrected-results.md` | `10-exit-report.md` | The reconciliation |
|---|---|---|---|---|
| the pack's whole-file digest | recorded | not mentioned | not mentioned | **recorded**: `c06315f6fb4ebc1c9fa577e5227743df244558ed023a9fc6c741bd06e68f00b0` over 87 643 882 440 bytes |
| the source-to-pack tensor parity | "established by content, not by size" | not mentioned | "the model's byte identity is not established" | **the upstream verifier's verdict is the authority**, and the predecessor's claim was not supported by it: the pack was never verified against its source by the upstream operation, so the parity is **not established** |
| the historical pack identity | not mentioned | not mentioned | "the predecessor never recorded one" | **not recoverable**: the predecessor recorded no whole-file digest |
| the drafter's size | 339 694 592 bytes | — | — | the CORR01 figure is the current one; the predecessor's 522 458 112 bytes is a **different artifact** |

The distinction the ACT requires is therefore:

| Identity | Status |
|---|---|
| the **current** source-shard identity | recorded: shard 1 `4c1eb2ceb4915e1192f4f386021897bde56a97f40a0bb78bb86465e0f7d2aca3`, shard 2 `316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113` |
| the **current** native-pack identity | recorded: `c06315f6fb4ebc1c9fa577e5227743df244558ed023a9fc6c741bd06e68f00b0` |
| the source-to-pack **tensor** parity | **NOT ESTABLISHED** — the upstream verifier was never run against the installed pack |
| the **historical** pack identity | **NOT RECOVERABLE** — the predecessor recorded none |
| the **drafter** identity | a separate artifact: `4a42b98220ea7880664002c8edda1563aecbae754b762a2e2f31b2b91ee93ecd` over 339 694 592 bytes |

## 2. The drafter's size discrepancy

| Report | The drafter's size |
|---|---|
| the predecessor | 522 458 112 bytes |
| CORR01 | 339 694 592 bytes |

The drafter is a **different model** with a different format. A drafter
that matches the target model does not make the target model identical to
anything else, and a drafter that does not match it does not make the
target model suspect.

The **exact** drafter used during A, B and A′ cannot be established from
the preserved evidence: the predecessor's run recorded the drafter's
*size* and the CORR01 run recorded its *digest*, and the two runs used
different files of different sizes. The honest statement is:

* the CORR01 arms (A, B and A′ of the corrected benchmark) used the
  drafter of **339 694 592 bytes**, whose digest is
  `4a42b98220ea7880664002c8edda1563aecbae754b762a2e2f31b2b91ee93ecd`;
* the predecessor's arms used a drafter of **522 458 112 bytes**, whose
  digest was never recorded and is **not recoverable**;
* the two are **not** the same artifact, and the difference is a fact
  about the predecessor's setup, not about the target model.

No claim of a historical identity is made that cannot be recovered.

## 3. The source repository's revision

The ACT asks for the source repository's revision to be recovered through
the existing Hugging Face metadata, the cached download information, the
repository tree metadata and the LFS object hashes.

The source is a GGUF that was obtained outside this repository's
recorded history. The pack's own metadata and the release's `BUNDLE.json`
carry the upstream Basalt release's identity, but the *model* was
obtained as a GGUF whose upstream revision was never recorded, and the
ACT forbids a download merely to recover a provenance.

**The source revision is therefore not recoverable from the preserved
artifacts.** No revision is claimed.

## 4. The disposition lifecycle

`ansible/roles/basalt/files/pack_lifecycle.py` is the disposition logic,
and `ansible/roles/basalt/tasks/main.yml` is the production path. The
predecessor's three defects are repaired:

| The predecessor's defect | The repair |
|---|---|
| the verification task excluded `adopt_unverified` — the one disposition that needs a verification | the verification runs for `ABSENT` **and** `PRESENT_UNPINNED` |
| the build and the promotion both used the **installed** pack as their `creates`, so a rebuild disposition skipped both when an incorrect artifact was in place | the build's `creates` is the **candidate** in the staging directory; the promotion follows the candidate's successful verification |
| the recorded digest was reported but never asserted against the pin | the identity **postcondition** is asserted: the digest is re-read from the file system after the disposition and compared with the pin |

The dispositions:

| Disposition | When | What happens |
|---|---|---|
| `VERIFIED_MATCH` | present, digest matches the pin | **adopt** |
| `PRESENT_UNPINNED` | present, no digest pinned | **verify**, then adopt — but only with an **explicit adoption authorization** |
| `DIGEST_MISMATCH` | present, digest contradicts the pin | **halt** and **preserve**. A digest mismatch is a HALT, never an authorization to replace |
| `ABSENT` | absent | **build**, but only with an **explicit build authorization** |
| `REPLACEMENT_AUTHORIZED` | a replacement is authorized | prepare a **separate candidate**, verify it, and **atomically promote** it without destroying the incumbent artifact |
| `VERIFICATION_INTERRUPTED` | the verification did not finish | **preserve** the existing artifact |

Every successful disposition ends with an **independently checked**
identity postcondition. The publication takes an **exclusive lock**, so
two publications cannot race.

## 5. The synthetic exercise

The lifecycle is exercised with **small synthetic artifacts** — the live
81.6 GiB pack is **not** reconverted merely to test the lifecycle. The
17 tests in `ansible/tests/test_basalt_closure_artifacts.py` cover:

| Case | The test |
|---|---|
| the same size, changed content | `test_a_same_size_changed_content_is_detected` |
| an incorrect expected digest | `test_an_incorrect_expected_digest_fails_the_verification` |
| a missing digest | `test_a_missing_digest_is_accepted_by_the_verification` |
| an interrupted verification | `test_an_interrupted_verification_preserves_the_artifact` |
| an interrupted candidate build | `test_an_interrupted_candidate_build_never_publishes` |
| a concurrent publication | `test_a_concurrent_publication_is_refused` |
| the candidate is never published before its verification | `test_a_candidate_is_never_published_before_its_verification` |
| the postcondition is checked independently | `test_the_postcondition_is_checked_independently` |

## 6. The adoption of the existing pack

The existing pack is adopted **without conversion**. The production role
computes the disposition, verifies the pack against its source when the
disposition needs it, and adopts it with an explicit authorization. No
conversion, no rebuild, no download and no deletion of the source.
