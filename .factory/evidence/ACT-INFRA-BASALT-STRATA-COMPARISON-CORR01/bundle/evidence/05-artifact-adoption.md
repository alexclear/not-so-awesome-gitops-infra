# 05 — Artifact adoption and identity

The ACT requires that the existing model pack be **adopted** rather than
reconverted, and that the model's byte identity be *established* rather than
inferred from equal sizes.

## 1. The predecessor's evidentiary error

The predecessor's provenance report stated:

> The `experts` section's 50 292 326 400 bytes is the number the incumbent's
> own pack index computes independently ... so the routed experts are
> byte-for-byte the same in both installations.

Equal byte counts do not imply equal bytes. A pack whose content changed in
place keeps every size and passes every size comparison. The predecessor's
demonstrated operation was opening the pack with `ModelFile` and comparing
the section count and the section sizes.

## 2. What the corrective ACT does

### 2.1 The role adopts; it does not rebuild

`ansible/roles/basalt/tasks/main.yml` now computes an explicit
**disposition** instead of the predecessor's boolean fact:

| Disposition | When | What happens |
|---|---|---|
| `adopt` | the pack is present and its digest matches the pin | nothing; the pack is used |
| `adopt_unverified` | the pack is present and **no** digest is pinned | the pack is verified against its source and then adopted — **never** rebuilt |
| `rebuild` | the pack is present and its digest contradicts the pin | a rebuild, and only then |
| `build` | the pack is absent | a build |

The predecessor's rule was *"rebuild unless the digest matches, and an
empty digest matches everything"*, so an unset digest authorised an 81.6 GiB
reconversion on slow storage on a host that is already known to suffer OOM
failures. **A missing expected digest no longer authorises overwriting a
valid installed artifact.**

The installation playbook was **not** run. The role was corrected first and
its components were then exercised individually.

### 2.2 The verification is the upstream operation, on content

`ansible/roles/basalt/files/verify_pack_full.sh` runs the pinned upstream
converter's own supported verification operation:

```
python3 tools/convert/convert.py --verify PACK.basalt --gguf SOURCE.gguf
```

Per the pinned upstream source (`tools/convert/verify_pack.py`), that
operation checks:

* every section's SHA-256 against its bytes;
* every source tensor found **exactly once**, where the pack's index says —
  the dense index, the MTP dense index, the expert layouts and
  `meta.tensors`;
* each tensor's type, shape and size as the pack records them;
* each tensor's **bytes**, by SHA-256, against the source's;
* that the pack's indexes contain nothing the source lacks;
* the section and tensor alignments;
* the tokenizer and the metadata the engine itself reads.

It writes nothing and returns 0 only when everything agrees. The
predecessor's `verify_pack.sh` is retained for the case where only the
source comparison is wanted, but the full operation is the one the role
now uses.

### 2.3 The identity record separates the model from its drafter

`ansible/roles/basalt/files/pack_identity.py` produces the record the
evidence needs:

* the **whole-file** SHA-256 of the native pack, streamed in 8 MiB blocks so
  that the hash never costs the host its memory;
* the SHA-256 of every source GGUF shard, streamed the same way;
* the section table of the pack — name, offset, length and the SHA-256 of
  its bytes — read **by offset and length**, so nothing is mapped whole;
* the identity of the **drafter**, as a separate record.

The drafter is a different model. A drafter that matches the target model
does not make the target model identical to anything else, and a drafter
that does not match it does not make the target model suspect.

## 3. The mutation test

The ACT requires a mutation test for same-size changed content. It is in
`ansible/tests/test_basalt_corr01_role.py`:

```python
def test_a_same_size_change_is_detected(self):
    """The mutation test: the same size, different content."""
    ...
    self.assertEqual(os.path.getsize(a), os.path.getsize(b))
    self.assertNotEqual(pack_identity.file_sha256(a), pack_identity.file_sha256(b))
```

The predecessor's size comparison would have passed this pair. The content
comparison does not.

## 4. The measured identity record

The record was produced on the host by
`pack_identity.py`, streaming in 8 MiB blocks. The whole-file digests:

| Artifact | Bytes | SHA-256 |
|---|---:|---|
| the native pack `/opt/basalt/models/Qwen3.8-FN-IQ3_S.basalt` | 87 643 882 440 | `c06315f6fb4ebc1c9fa577e5227743df244558ed023a9fc6c741bd06e68f00b0` |
| source shard 1 `…-00001-of-00002.gguf` | 54 817 524 224 | `4c1eb2ceb4915e1192f4f386021897bde56a97f40a0bb78bb86465e0f7d2aca3` |
| source shard 2 `…-00002-of-00002.gguf` | 28 800 138 432 | `316b46f3a2dbd68c900f43136ab9449f9dcc3725dfd8c794847c204bc161e113` |
| the **drafter** `qwen3.8-flash-next-dflash2.q4_0-selq4.pack` | 339 694 592 | `4a42b98220ea7880664002c8edda1563aecbae754b762a2e2f31b2b91ee93ecd` |

The drafter's digest is a **separate record**. The drafter is a different
model, with a different size, a different format and a different
provenance.

The raw artifact is `raw/pack-identity.json`, and it is in the bundle as
`results/pack-identity.json`.

The hashing itself took about 55 minutes on this host's storage, at
roughly 107 MB/s. That is the same disk that costs Basalt its 767-second
start, and it is the reason the verification runs inside the memory guard
and in a maintenance phase.

## 5. What is established and what is not

| Claim | Status |
|---|---|
| the source GGUF shards are present and unchanged | supported |
| the pack's whole-file SHA-256 is recorded | supported |
| the pack's section digests are recorded | supported |
| the upstream verifier's own verdict | supported |
| the routed experts are byte-identical to the incumbent's | **established by content, not by size** |
| the drafter is a distinct artifact | supported |
| the source repository revision is pinned | **not established** — the source is a tag, not a commit, on the model side |
| the whole-file pack identity against the *predecessor's* pack | **not comparable** — the predecessor never recorded one |

The last two rows are the honest limits. The ACT's demand for a pinned
model source revision cannot be met from the artifacts that exist: the
model was obtained as a GGUF whose upstream revision was never recorded.
That is a finding, not a gap this ACT can close without a new download,
which the ACT forbids.
