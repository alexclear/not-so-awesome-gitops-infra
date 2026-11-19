# The PolyStrata inference service

This document describes the running state of the inference service on the
Ubuntu inference VM 200 (`ubuntu-inference-01`, `192.168.50.239`) and the
operations that it needs. The deployment itself is in `ansible/`; see
`ansible/README.md` for the management of the secret, the authentication and
the model.

## What runs

| | |
| --- | --- |
| Service | `polystrata.service`, enabled and started at boot |
| Address | `127.0.0.1:8080`, or `0.0.0.0:8080` when it is exposed to the LAN |
| Model | Qwen3.8-Flash-Next, `Q2_0` (ISTA-DASLab GSQ-RCO) |
| Engine | `strata`, CUDA 12.9, compiled for `sm_61` |
| Context | 131072 tokens, with the K/V cache streamed to the host's memory |
| GPU | Tesla P40, compute capability 6.1, 23,040 MiB |
| Authentication | an API key, delivered through a systemd credential |

The context was raised from 32768 to 131072 tokens with an INT8 K/V cache
and a resident window of 32768 cells in VRAM. The record of that change,
with the measurement receipts, is
`docs/operations/polystrata-qwen38-context128k-01.md`.

The Qwen3.6-35B-A3B `UD-Q2_K_XL` deployment is preserved as the rollback
target. It runs on the `strata-poly` engine, whose artifacts were not
touched by the deployment of the Qwen3.8 model. The record of that
deployment is `docs/operations/polystrata-qwen38-q2-01.md`.

## The model

The model is selected declaratively. The registry in
`ansible/inventory/group_vars/inference.yml` carries the metadata of every
known model, and `polystrata_model_select` names the entry that the
deployment activates:

| Entry | Model | Engine | Artifact | Rollback |
| --- | --- | --- | --- | --- |
| `qwen38q2` | Qwen3.8-Flash-Next `Q2_0` | `strata` | `ISTA-DASLab/Qwen3.8-Flash-Next-GSQ-RCO-GGUF` | the selected one |
| `qwen36` | Qwen3.6-35B-A3B `UD-Q2_K_XL` | `strata-poly` | `unsloth/Qwen3.6-35B-A3B-MTP-GGUF` | the immediate target |
| `flint` | Flint 40B-A2.5B `UD-Q3_K_XL` | `strata-poly` | `unsloth/flint-GGUF` | the second target |

To go back to Flint, set `polystrata_model_select: flint` and run the
playbook again. The artifacts of both models and of the Coder installation
stay on the model filesystem, so the switch needs no download.

### The artifact of Qwen3.6

The artifact is fetched from `unsloth/Qwen3.6-35B-A3B-MTP-GGUF` and not from
`unsloth/Qwen3.6-35B-A3B-GGUF`, which the deployment plan named. The
headers of both files were read with the upstream GGUF reader:

| | plain repository | MTP repository |
| --- | --- | --- |
| `general.architecture` | `qwen35moe` | `qwen35moe` |
| `general.file_type` | 10 (`MOSTLY_Q2_K`) | 10 (`MOSTLY_Q2_K`) |
| `qwen35moe.nextn_predict_layers` | absent | 1 |
| `nextn.*` tensors | 0 | 4 |

The plain repository carries no MTP block, so it cannot satisfy the
embedded-MTP requirement. The MTP repository is also the artifact that the
pinned PolyStrata revision names for the `qwen36` family, and its size and
digest are the ones that revision carries:

* revision `5bc3e238d916f48a861bac2f8a1990a0e9b7e98d`;
* size `12574128416` bytes;
* SHA-256 `ed7cda7e38985b4fcff76475865135039641d2bfbac3c169df15ca770f37fb0c`.

### The engine

The engine is compiled from the pinned upstream revision
`f66f19b9244cd30da5b30a41834d46896e808c7d` ("Merge PR 87: build
strata-poly for Pascal sm_60 again"). The revision that was deployed before
this change, `f096adb0c2739b6348a5c69f94dfb09737c4b044`, carries the
model families but calls `__dp4a` and asks cuBLAS for a tensor-core
algorithm that the Tesla P40 does not have. The pinned revision replaces
both with a form that the card supports, and the difference in the engine
is seven files with 197 inserted and 60 deleted lines.

`engine-poly/BUILD.json` records the fingerprint of the source that the
engine was compiled from. The deployment compares it with the fingerprint
of the checkout and compiles the engine again when the two differ, so an
engine of an older revision is never taken for a ready one.

The API is the OpenAI-compatible one:

```sh
curl -sS http://127.0.0.1:8080/v1/models \
    -H "Authorization: Bearer $POLYSTRATA_API_KEY" | jq .
```

`/health` is the one endpoint that does not need the key. It reports
`"api_key": true` when the service requires authentication, which is what
the deployment checks before it exposes the service.

## The API key

The key is a managed secret. On the guest it is a root-owned file with mode
`0400` at `/etc/polystrata-credentials/api-key`, and systemd hands it to
the service as a credential named `polystrata-api-key`. The service
account cannot read the file.

To use the service from the host, an operator reads the key with the
account that administers the guest:

```sh
sudo -n cat /etc/polystrata-credentials/api-key
```

The key is never an argument of the unit and never in the process table.
Do not paste it into a ticket, into a chat or into a log.

## The GPU

```sh
nvidia-smi --query-gpu=name,compute_cap,temperature.gpu,memory.used,memory.total --format=csv
```

The service holds the model's experts in the VRAM of the card and reads the
rest through the OS file cache, so the memory use follows the size of the
model. The temperature is the one of the card, not of the host.

## The rollback target

The Qwen3.8 Coder installation stays in place:

* the `strata` engine in `/opt/polystrata/engine-cuda12/`;
* the run configuration `/opt/polystrata/strata-coder-iq1_m.json`;
* the two model shards in `/srv/polystrata-data/models/coder-IQ1_M/`.

To fall back to it, point the startup wrapper at the Coder run configuration
and restart the service. The wrapper is the file that names the
configuration, not the unit:

```sh
sudo -n sed -i 's|strata-flint-ud_q3_k_xl.json|strata-coder-iq1_m.json|' \
    /usr/local/sbin/polystrata-start
sudo -n systemctl restart polystrata.service
```

The Coder model answers the same request, the same API key applies and the
authentication still refuses the requests that carry no key. To return to
Flint, reverse the substitution and restart the service again, or run the
deployment, which writes the wrapper from the template.

## The automatic rollback

The deployment records the model that runs and the unit that starts it
before it touches the service. If the activation fails, the rescue of the
service role writes that unit back, restarts the service and proves the
authenticated inference on the restored model. The failure of the
activation and the result of the rollback are reported separately.

The rollback covers the **whole** activation. The model listing, the
three authentication cases, the structured tool call, the coding
completion and the long prompt are inside the same transaction as the
health check, so a model that comes up and answers the health endpoint
but refuses the authenticated requests, or that answers the wrong model,
is rolled back like any other failed activation.

The rollback restores the **engine** as well as the unit. The unit of
the previous model names the engine that ran with it, and the engine of
the failed attempt is in the way of that engine, so the previous unit
alone would start the service on the wrong engine or on nothing at all.
The engine is therefore put back before the service is restarted, and
the report says whether the restoration worked instead of claiming a
restoration that never happened.

The restoration is proved in three separate ways, because they are three
different failures:

| Proof | What it establishes |
| --- | --- |
| the engine is in place and is executable | the rollback target is usable at all |
| the **identity** of the restored engine matches the one that was preserved | the *correct* engine came back, not merely some executable |
| the restored service answers the health endpoint with the previous model and the authenticated request produces an answer | the guest really serves the previous model again |

An executable in the engine directory is not a rollback on its own, and
the deployment never reports `ROLLBACK_OK` for one. The failure of the
restoration is **not** suppressed: the deployment fails loudly and the
recovery copy stays on the guest, because it is the only copy of the
working engine.

The evidence of a failed activation is written **inside** the rescue.
The rescue ends with an explicit failure, so the tasks that follow the
transaction are never reached when the activation fails: an evidence
that is written after the transaction would never be written for a
failed activation. The record carries the outcome, the failure, the
rollback result and the state of the preserved engine.

The unit is the thing that carries the rollback. Its `ConditionPathExists`
names the run configuration of the model, so a service that is pointed at a
configuration that does not exist refuses to start instead of serving
another model. That refusal is what the rescue reacts to.

### The engine build rolls back too

The engine that runs is an open file of the running process, so the
upstream procedure cannot copy over it. The deployment therefore moves
the engine directory aside before the build and restores it when the
build or its proof fails. A move does not change the inode, so the
running process keeps the engine it already has and the service is never
stopped by a build. A failed build leaves the guest with a working
inference service on the model that ran before, and the deployment stops
with the reason of the failure.

The move is inside the transaction of the build, so that a failure of
the build or of the move itself restores the engine. The restoration is
verified before it is reported, and the preserved engine is **not**
removed when the restoration fails: it is the only copy of the working
engine, and a failed rollback has to leave it on the guest.

### The previous engine survives the activation

The preserved engine is the rollback target of the **whole deployment**,
not only of the build. A build that passes its metadata check and its
`cuobjdump` check is not a proof that the engine runs, so the previous
engine, its configuration and its model stay intact until the
replacement has passed the **authenticated functional verification** of
the service role:

* the health endpoint answers with the selected model and reports that
  the model is loaded;
* the models endpoint lists the selected model;
* the unauthenticated and the wrongly authenticated requests are
  refused with 401, and the authenticated request produces an answer;
* the tool call matches the documented schema;
* the coding completion generates at least 256 tokens;
* the long prompt is read in full.

Only then does the service role remove the preserved engine. A failure
of any of those checks restores the previous engine, the previous unit
and the previous model.

### The states of a deployment

The requirement for a preserved engine is **conditional on a replacement
transaction actually happening**. The deployment classifies itself into
one of these states before it touches the service:

| State | Meaning | Rollback target |
| --- | --- | --- |
| `fresh_installation` | the guest has no engine yet | none, and none is required |
| `unchanged` | the engine that runs is the engine that was built, and nothing was replaced | none, and none is required |
| `replacement` | the engine that runs now was built as a replacement | the preserved engine, and it is required |
| `unknown` | the state cannot be established | the deployment **halts** |

A fresh installation must not pretend that an earlier working engine
exists, and an unchanged deployment must not be refused for the lack of
a rollback target. An **unconditional** requirement would break both: a
fresh installation could not be activated at all, and the second run of
a deployment that had already succeeded would fail, because the first
run removed its preserved engine when it committed. The same condition
applies to the **build** transaction: a fresh installation has no engine
to move aside, so the build proceeds without a rollback target and the
rescue does not pretend to have restored an engine that never existed.

A replacement whose preserved engine is **unusable** is still a
replacement, and the deployment refuses it **before** the activation
starts: the engine was moved aside, so there has to be something to roll
back to.

### The transaction record is the authority

The classification is driven by the **transaction record** that the
deployment writes next to the preserved engine, and not by the
filesystem alone. The record carries the phase of the transaction
(`fresh`, `preserving`, `built`, `activated` or `restored`), the
**kind** of the transaction (`fresh` or `replacement`) and the identity
of the engine that ran before the deployment.

The kind is needed because the phase alone cannot tell a fresh
installation from a replacement: a fresh installation has no preserved
engine **by definition**, and a `built` phase without one would be read
as an ambiguous state. The activation of the very first engine of a
guest would then be refused by the deployment-state assertion, even
though the build and its proof had succeeded. A `built` phase of a
*replacement* that has no preserved engine is still a contradiction: the
engine that ran was moved aside and the rollback target is gone.

An executable at the expected path does **not** establish that no
replacement happened: an interrupted upgrade leaves exactly that
behind, together with no preserved engine. Such a state is
**indistinguishable** from an unchanged deployment by the filesystem
alone, and the deployment therefore reports it as `unknown` and
**halts** instead of bypassing the rollback requirement on a guess. The
same is true of a record that the filesystem contradicts.

The identity of the preserved engine is checked **before** anything is
moved, and a **recorded identity is required**: a restoration without
one cannot be proved to be the restoration of the engine that ran
before the deployment, so it is refused and **nothing is moved**. A
missing identity is a real possibility and not a theoretical one: the
preservation moves the engine aside *before* it writes the identity, so
an interruption between the two operations leaves exactly that state.
A preserved engine that was replaced or corrupted is detected
while the filesystem is still untouched, so that the recovery copy and
the engine in place are both left exactly as they were; the identity is
checked again after the restoration, because that is the check that
proves the engine that runs is the right one.

### One state contract for the build, the activation and the commit

The build, the activation and the commit used to decide **on their own**
what the state of the guest was, and they disagreed. The build labelled
a guest whose state could not be established as a `replacement` and
wrote a record for it, the activation read the very same guest as
`unknown` and halted, and the commit recorded an identity that nothing
enforced. The three of them now read **one** resolution of the state,
the one that the `state` operation of the helper reports.

The consequences of that are the following.

* **A successful activation is committed explicitly.** The commit is
  the `commit` operation of the helper, and it is **independent** of
  whether there is an older engine to remove. A fresh installation has
  no recovery copy, so the removal does nothing at all, and without the
  explicit commit its record would stay in the `built` phase forever:
  the next run would read the guest as a fresh installation that was
  never committed.

* **The committed identity is enforced.** The record of a committed
  deployment carries the identity of the engine that it left in place,
  and the classification compares the engine in place with it. An
  engine whose bytes changed behind the back of the record, and a
  committed record that carries no identity at all, are both an
  `unknown` state: the deployment halts instead of treating them as an
  unchanged deployment.

* **A committed deployment requires its active engine.** A leftover
  recovery directory does not stand in for the engine that was
  committed: a deployment whose engine is gone has lost its engine, and
  it is not an unchanged deployment.

* **The build fails closed on an unknown state.** The plan of the build
  reports the state of the guest and refuses it when it is `unknown`.
  The preservation refuses it as well, and it writes no record: a
  build that went ahead with it would erase the very ambiguity that the
  activation is supposed to halt on.

* **An installation that predates the records is adopted explicitly.**
  Such a guest is resolved by the `adopt` operation of the helper,
  which records the engine that the guest carries as the committed one,
  with its identity. The alternative is an explicit approval of the
  replacement with `polystrata_engine_approve_unknown_state`, which
  tells the helper that the operator decided to replace an engine that
  no record explains. The adoption accepts only an **absent** record: a
  record that is there but cannot be parsed is the evidence of an
  interrupted write, and it is preserved for a forensic inspection
  instead of being overwritten.

### The argument lists of the helper are built, and not omitted

The helper is called with an argument list, and the list carries
arguments that are **optional**: the approval of a replacement whose
state could not be established, and the identity of the prior engine of
a replacement. These arguments used to be *omitted* from the list when
they were not wanted, with the `omit` placeholder of Ansible.

That is not a safe contract. The `omit` placeholder removes a **module
option**, and it does not remove an **element of a list**. Whether an
argument list that carries it keeps the placeholder therefore depends on
the behaviour of the templating engine of the Ansible release that runs
the deployment, and on Ansible Core 2.21 the element is dropped
silently. A release whose engine renders the placeholder into a literal
would hand it to the helper as an ordinary argument, and the helper
would act on a command that nobody asked for.

The optional arguments are therefore **appended** to the list, and the
list is built completely:

```yaml
argv: >-
  {{
    [
      polystrata_install_dir ~ '/.venv/bin/python',
      polystrata_install_dir ~ '/engine_preserve.py',
      'phase',
      '--phase',
      'built',
    ]
    + (['--identity', polystrata_engine_transaction_state.transaction_prior_identity]
       if (polystrata_engine_transaction_state.transaction_prior_identity | default(''))
       else [])
  }}
```

Two properties follow from this, and both of them are checked.

* **The flag and its value are added together.** The helper never
  receives a bare `--identity` that names no engine at all: an empty
  value collapses into a bare flag, which stops the deployment at the
  task that records the phase, even when the build and its proof have
  succeeded.

* **No argument carries a whitespace.** The argument list of the
  `command` module is declared as a list of strings, and Ansible
  coerces a string into that list by splitting it on whitespace. An
  argument that carried a whitespace would therefore reach the helper as
  two arguments.

The acceptance observes the argument lists **where they were
executed**: a callback of the acceptance records the `cmd` of every
command of the transaction, and the acceptance asserts on the recorded
lists. The observation is therefore a property of the Ansible release
that runs the deployment and not of the source of the task file.

### No recovery artifact is touched without authorization

Every operation of the helper obeys one invariant:

> No operation may destroy, replace or certify a recovery artifact
> unless the persisted transaction state and the artifact's own
> identity authorize that operation.

The consequences for the operator are the following.

* **The removal never creates a commit.** The removal of the recovery
  copy requires an existing, identity-matching committed record. A
  removal that manufactured the commit by itself destroyed the rollback
  target of a deployment that nobody verified, and it recorded an
  engine that nobody proved. The commit itself is idempotent, so a
  clean repeat run of the deployment reports no change.

* **A recovery copy is a verifiable rollback target only when it
  carries a recorded identity that matches its own bytes.** An orphan
  preservation directory, whose transaction is missing, is an `unknown`
  state and the deployment halts on it. An executable in the
  preservation directory is not a *verifiable* rollback target, and it
  needs an explicit recovery decision rather than an automatic
  acceptance.

* **An interrupted cleanup is reconciled before any new build.** The
  commit of a deployment and the removal of its recovery copy are two
  separate operations, and an interruption between them leaves a
  committed deployment that still carries the recovery copy of the
  engine that it replaced. That leftover is not the rollback target of
  the next replacement: the engine that the record committed is,
  because that is the engine that the next build replaces. The
  `reconcile` operation of the helper verifies the committed identity
  and then replaces the leftover with a copy of the committed engine.
  The restoration refuses a stale generation even when the
  reconciliation was not run, so the wrong engine never comes back.

  The reconciliation **never destroys a recovery artifact to make room
  for another one**. The committed engine is copied into a *staging*
  directory that is unique to the attempt, the copy is verified there
  by its own SHA-256 against the committed identity, and only then is
  it put in the place of the recovery copy. The superseded copy is
  *renamed* into a *retired* directory of its own rather than deleted.
  A reconciliation that fails therefore leaves the recovery copy, the
  engine that runs and the staging directory of the attempt exactly as
  they were, and a reconciliation that is retried stages into a
  directory of its own instead of deleting the artifact of the earlier
  attempt. The leftovers of the reconciliations are removed by the
  cleanup, which is the irreversible commit boundary and the only
  operation that is allowed to destroy anything.

* **A corrupted record is evidence, not an absence.** The helper tells
  an absent record, an unreadable one and an invalid one apart. Only
  the absent one qualifies for the ordinary legacy adoption.

  An invalid or unreadable record also resolves the state of the
  guest to `unknown` **before** any filesystem-based classification,
  including the fresh installation. A guest that carries a truncated
  record and no engine at all is therefore *not* a fresh installation:
  the truncated record is the evidence of an interrupted write, and the
  ordinary build path must not overwrite it with a valid one. The
  preservation refuses such a guest even when the replacement was
  approved explicitly, because the approval answers the question of
  the *replacement* and not the question of the *evidence*.

### The cleanup is the commit boundary

The removal of the preserved engine is the **irreversible commit
boundary** of the deployment, and it is deliberately *outside* the
reversible transaction. Deleting the rollback artifact inside the
transaction would mean that a failure of the deletion itself could
enter the rescue with the rollback target already destroyed or half
destroyed, and the rescue would then roll back against an incomplete
recovery copy.

The removal therefore happens after the activation is committed. A
failure of the cleanup leaves the **healthy new service** in place and
reports an incomplete cleanup; it does not start a rollback against the
very artifact that the cleanup was removing.

The cleanup **keeps the transaction record**. The record is the
authority on the state of the deployment, and a deployment that
committed has to keep it: without it, the next run finds an executable
at the expected path, no preserved engine and no record, which is
exactly what an interrupted upgrade leaves behind, and the state of the
deployment cannot be established any more. The explicit commit *writes*
the record with the phase `activated` and the identity of the engine
that it left in place, and the cleanup never deletes the only record of
a completed deployment nor rewrites the identity behind the back of
the commit. The identity of the *preserved* engine is dropped together
with the recovery copy: that engine is gone.

### The one-time adoption of the live guest

A guest that predates the transaction records carries an engine and no
record, and that is exactly the state that an interrupted upgrade
leaves behind. The deployment refuses such a guest by default, and the
operator resolves it **once**, explicitly.

The resolution is a **read-only inspection followed by an explicit
adoption**, and not the global approval
`polystrata_engine_approve_unknown_state`. The approval tells the
helper that *every* unknown state may be replaced, and it therefore
also approves the states that the operator did not inspect. The
adoption names the engine that the guest really carries.

```sh
# 1. Read the state of the guest, without changing anything.
python3 /opt/polystrata/engine_preserve.py state \
    --preserve-dir /opt/.polystrata-engine-preserve \
    --engine-dir /opt/polystrata/engine-poly \
    --preserved-name engine

# 2. Read the identity of the engine that the guest carries.
python3 /opt/polystrata/engine_preserve.py identity \
    --preserve-dir /opt/.polystrata-engine-preserve \
    --engine-dir /opt/polystrata/engine-poly \
    --preserved-name engine

# 3. Look at the artifacts that the inspection reported.
ls -la /opt/.polystrata-engine-preserve/

# 4. Adopt the engine, once, when the inspection shows that the guest
#    carries an engine and no transaction record.
python3 /opt/polystrata/engine_preserve.py adopt \
    --preserve-dir /opt/.polystrata-engine-preserve \
    --engine-dir /opt/polystrata/engine-poly \
    --preserved-name engine
```

The adoption is refused when the guest carries a record that cannot be
parsed. That record is then the evidence of an interrupted write, and
it has to be inspected by hand before the state of the guest is
established.

The **model disk is not touched** by any of this: the adoption reads
the engine and writes the transaction record, and the record lives in
`/opt/.polystrata-engine-preserve/` next to the engine itself.

The acceptance of this contract is `ansible/tests/acceptance/`. It runs
the real task files of both transactions against a simulated guest and
injects the faults that the rollback has to survive: a failure of the
build after the installation, a failure of the restoration, a failure of
the identity check of the restoration, a failure of the activation after
a successful compilation, a fresh installation of both transactions, an
unchanged deployment, an unusable rollback target, an interrupted
upgrade and a failure of the cleanup.

The acceptance of the **lifecycle** is
`ansible/tests/acceptance/run_lifecycle_transaction.py`. It runs the two
roles **sequentially** against one guest that keeps its state between
the runs, because the acceptance of the two transactions separately
cannot see a broken lifecycle between them: each of them starts from a
guest that the runner prepared itself, and neither of them reads the
state that the other one left behind. The lifecycle acceptance covers a
fresh installation end to end, a replacement end to end, the run after
the cleanup, a preservation that was interrupted before it wrote its
identity, and the interrupted cleanup: the whole sequence of the
deployment, the commit, the interrupted cleanup, the next deployment,
the failure of the next activation and the rollback, where the engine
that comes back has to be the engine that the record committed.

The assertions are made on the **task outcomes** and not on the presence
of a task banner in the transcript. Ansible's block semantics make that
difference decisive: an outer `rescue` can recover an inner failure and
let the execution continue, so the presence of a name in the transcript
proves nothing about the outcome of the task. The exit status of every
play is preserved and asserted as well.

The proof of a rollback is made on the **live answer** of the simulated
service and not on the transcript. The simulated service runs the
**previous** model when the deployment starts, because that is the model
that the role reads from the health endpoint to learn its rollback
target. The systemd shim brings the simulated service up on the model
that the unit in place names, and it does so only when the unit and the
engine in place are the ones of the previous model. A rollback that
restored nothing therefore leaves the service answering with the new
model, and the acceptance observes that.

The suite carries **negative controls**: disabling the service restart,
restoring the wrong unit and answering with an invalid completion each
have to turn the acceptance red. A suite that stays green when the
rollback is broken proves nothing about the rollback.

The lifecycle acceptance carries its own **negative controls**, one for
every defect of the lifecycle: a cleanup that deletes the record of the
committed deployment, a record that does not carry the kind of the
transaction and a restoration that accepts a missing identity each have
to turn the acceptance red.

The runner returns its own exit status when it could not run at all, so
that a skipped acceptance is never read as a green gate.

## The measurements

The measurements below were taken on the guest with the deployed engine
and the deployed model. Every case was sent once as a warm-up and then
three times, and the median of the three is reported.

### What the figures do and do not show

The table reports two different things, and they must not be read as one.

The **decode** column is the rate at which the model wrote the answer.
It is the engine's own counter and it is comparable.

The **prompt read** column was the rate that the server computed, and it
is **not** comparable, because it is not a rate of the whole prompt. The
server computes it as `prompt_n / prompt_ms`, where `prompt_n` is the
number of prompt tokens the engine actually *read* and `prompt_ms` is
the engine's own clock for the read. When the conversation cache already
held the prefix of the prompt, `prompt_n` is small while `prompt_ms`
still covers the whole read, and the rate collapses. The deployment
therefore records `prompt_n`, `prompt_ms`, `cache_n` and `cached_tokens`
of every request beside the wall time, so that a slow prefill can be
told apart from a prompt that was mostly served from the cache.

The **correct** column counts the cases whose answer was *checked*. The
benchmark used for these figures only checked that a reply carried an
answer and was not cut short, so it measured availability and not
accuracy: the figures are a throughput smoke test. The benchmark now
checks the answer itself (the long-context cases against the number of
the last paragraph of the prompt, the short chat against the exact
expected text) and exits non-zero when a case fails, so that a wrong
answer can no longer be reported as a pass.

| Case | Prompt tokens | Decode | Prompt read | MTP accepted | Answered |
| --- | --- | --- | --- | --- | --- |
| Short chat, 256 token target | 23 | 16.4 tokens/s | 10.0 tokens/s | 5/5 | 3/3 |
| Structured tool call | 300 | 14.4 tokens/s | 9.9 tokens/s | 28/29 | 3/3 |
| 4K prompt | 3,973 | 15.5 tokens/s | 9.9 tokens/s | 6/6 | 3/3 |
| 16K prompt | 16,060 | 15.0 tokens/s | 9.6 tokens/s | 7/7 | 3/3 |
| 24K agent-style context | 24,167 | 14.7 tokens/s | 9.5 tokens/s | 7/7 | 3/3 |

The expert cache reported a hit rate of 100 %. The GPU held 14,561 MiB of
23,040 MiB at 36–37 °C and 49.8–55.2 W, and the host had 29 GiB of the
32 GiB of its memory available.

### The prompt rate needs reconciling

The dashboard reported about 992 tokens/s for a prompt of 20,320 tokens
that produced 261 tokens in 42.3 seconds. Those numbers are internally
consistent: a prefill of about 20.5 seconds and a decode of about 21.8
seconds at 12 tokens/s add up to the 42.3 seconds.

The benchmark reports 9.5 to 10 tokens/s for the prompt path instead,
which is a hundredfold away from 992. The two figures were taken under
different cache conditions, and the raw counters above are what decides
between them. The deployment does not conclude that Qwen3.6 reads a
prompt more slowly than Flint: the comparison is not a matched
measurement and the prompt rate of the benchmark is not the rate of a
whole prompt.

### The comparison with Flint

The Flint figures are the ones that the migration document recorded, so
they are historical and not matched: they were taken with the thinking of
the model enabled, and the Qwen3.6 figures above were taken with it
disabled.

| | Flint 40B-A2.5B UD-Q3_K_XL | Qwen3.6-35B-A3B UD-Q2_K_XL |
| --- | --- | --- |
| Decode | 12.1 tokens/s | 14.7–16.4 tokens/s |
| Prompt read | 14.1 tokens/s | 9.5–10.0 tokens/s |
| Expert cache | 100 % | 100 % |
| VRAM used | 19,449–19,643 MiB | 14,561 MiB |
| Temperature | 35–37 °C | 36–37 °C |

The decode rate of Qwen3.6 is the higher one, and it is the higher one
without the thinking, so the two figures are not the same measurement. The
prompt path is not comparable until the raw counters reconcile it. The
new model needs less of the card and less of the host's memory, so it
leaves more room for the expert cache and for the workload beside the
service.

### The tail skip of the engine

The run configuration asks the engine for `--tail-skip 6`, which leaves
the experts that are not in VRAM out of the answer. The upstream
documentation says that the optimisation is **not applied when every
expert is resident in VRAM**, because then nothing is missed, and that
the upstream's own comparison against llama.cpp was performed without
omitted experts.

The deployment observes this instead of assuming it: the engine's request
log carries the line

```
strata serve: route tail skip: N missed experts skipped (M entries) since the start
```

while the optimisation is active. `N` is the number of the **distinct
experts** that were left out and `M` is the number of the routed entries
that were skipped.

Both counters are **cumulative since the start of the engine process**.
A reading on its own therefore says nothing about the requests of the
verification, and counting the lines of the log would say even less. The
verification reads the counter **before** the measured requests and
**again after** them, and it records the difference under `tail_skip` in
`/var/lib/polystrata/verification.json`:

| Key | Meaning |
| --- | --- |
| `experts_before` / `experts_after` | the cumulative counter of the distinct experts |
| `experts_delta` | the experts that were left out **during the measured requests** |
| `entries_before` / `entries_after` | the cumulative counter of the entries |
| `entries_delta` | the entries that were skipped **during the measured requests** |
| `log_lines` | the number of the tail-skip lines in the log |
| `state` | `active`, `not_active` or `unknown` |
| `active` | `true`, `false` or `null` when the state is `unknown` |

The **activity** of the optimisation is decided by `entries_delta` and
not by `experts_delta`. The `experts` counter counts the *distinct*
experts that were left out, so a skip that repeats an expert does not
move it: a difference of zero does not mean that nothing was skipped,
and a nonzero difference does not measure every repeat skip inside the
interval. The `entries` counter counts the routed entries that were
skipped, and its difference is what measures the activity of the
optimisation during the measured requests.

The state is **three-valued**. A log that is missing or unreadable
yields `unknown`, and so does a counter that went *down* between the two
readings, which means that the engine process was restarted in between
and the pair of readings is not a measurement of anything. An absent
observation is never reported as `active = false`: that would claim a
measurement that was never made.

The validity of a reading is derived from what the helper **reported**
about it and not from the length of its output. The helper prints a JSON
object even for a log that does not exist, so a nonempty output says
nothing about whether the log was read; the flags of the helper, its
exit status and its error message are what say that.

A zero difference is a measurement of "not active" only when the two
readings are **comparable**: both of them have to carry a tail-skip
line, and the second one has to have seen a line that the first one did
not. An unchanged historical log without a new counter line cannot prove
that the optimisation was inactive during the measured requests, because
the engine may simply not have written a line at all; such a pair is
reported as `unknown` as well. The evidence carries the facts of the
decision under `readings_comparable`, `log_readable`,
`log_existed_before`, `log_existed_after`, `log_error_before` and
`log_error_after`.

The counter is read by `tail_skip_counter.py` and not by a shell
pipeline: `ansible.builtin.command` does not interpret a shell
operator, so a `grep -c 'route tail skip:' LOG || true` passes `||` and
`true` to `grep` as arguments. `grep` then fails with exit code 2 and
prefixes its count with the name of the file, and the module reads the
file name as if it were the count.

The configuration is **not** changed on theoretical grounds. A
controlled comparison would run the same weights, the same prompts and
the same sampling with `--tail-skip 0` and with `--tail-skip 6`, and
compare the answers; that is a separate measurement, not a deployment
change.

## Application uninstall (preserve model storage)

1. Stop and disable the service: `sudo systemctl disable --now polystrata.service`.
2. Remove `/etc/systemd/system/polystrata.service` and run
   `sudo systemctl daemon-reload`.
3. Remove the credential directory:
   `sudo rm -rf /etc/polystrata-credentials` and the wrapper
   `sudo rm -f /usr/local/sbin/polystrata-start`.
4. Remove the service account and the application directory:
   `sudo userdel polystrata` and `sudo rm -rf /opt/polystrata`.
   Leave `/srv/polystrata-data` and its mounted 300 GB filesystem untouched;
   they contain the Flint and Coder model data.
5. Remove the CUDA repository keyring and the versioned CUDA 12.9 packages,
   then the NVIDIA 580 server driver packages, using an explicit reviewed
   package removal. Do not purge unrelated packages or the branch
   automatically.
6. Reboot the guest and verify SSH, cloud-init and QEMU Guest Agent.

The OpenTofu PCI mapping, the VM definition and the model disk are not
rollback targets of this Ansible deployment.

## The firewall

The guest's firewall denies the incoming traffic by default and opens the
PolyStrata port and SSH from the trusted LAN only:

```sh
sudo -n ufw status verbose
```

The trusted LAN is `inference_trusted_lan_cidr` in the group scope. A host
outside that network cannot reach the service, whatever the API key says.

## The evidence

The deployment writes its verification evidence to
`/var/lib/polystrata/verification.json`: the health of the API, the
published models, a completion, the three authentication cases, the token
counts of the coding and the long-prompt requests, the tool call and the
GPU telemetry before and after the inference.

```sh
sudo -n jq . /var/lib/polystrata/verification.json
```
