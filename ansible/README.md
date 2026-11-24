# PolyStrata inference server and NetFlow laboratory collector (Ansible)

This directory manages two guests:

* the **PolyStrata inference server** at `192.168.50.239` (OpenTofu VM 200),
  and
* the **NetFlow laboratory collector** at `192.168.50.69` (OpenTofu VM 201).

The Proxmox host, the VM definitions and the PCI mapping remain
OpenTofu-managed and are not modified by these playbooks.

The two lifecycles are kept apart on purpose: no play of this directory
ever targets both groups at the same time.

Since ACT-NETFLOW-LAB-02 the `flow_exporters` group is a **real
Ansible target**: the three exporters of the laboratory — the inference
guest, the collector guest and the Proxmox host — are managed by the
`flow_exporter_softflowd` role, with the exporter identity, the exported
interface and the sampling policy declared in `inventory/host_vars/`.

## The flow collector

### The bootstrap

`playbooks/flow_collector.yml` bootstraps the collector. It runs three
roles in an order that is a **gate**:

| Role | What it does |
| --- | --- |
| `flow_collector_preflight` | proves the identity of the guest — the hostname, the **machine ID**, the operating system, the architecture, the AVX2 capability, the identity of the data disk and the state of the storage mount — and records an **authoritative** result that carries the identifier of the current run |
| `flow_collector_storage` | discovers the data disk by its serial, refuses a disk that is neither blank nor already managed, creates the ext4 filesystem **only** on a verified blank disk, and mounts it persistently by its **filesystem UUID** |
| `flow_collector_base` | installs the QEMU guest agent and the minimal administration tooling, requires a synchronised clock, and creates the directory layout of the stack |

**Every mutating role requires the authoritative preflight result of the
current run.** The gate is `roles/flow_collector_preflight/tasks/require_preflight.yml`,
and every task of the preflight carries the `always` tag, so the preflight
runs in *every* selection of the playbook. A direct invocation of a
mutating role, without the preflight, fails before the first mutating
task.

### The application stack

`playbooks/flow_collector_stack.yml` installs the two independent
collection paths, the firewall and the capacity guard:

| Role | What it does |
| --- | --- |
| `flow_collector_nfdump` | the **archive path**: the Ubuntu-packaged `nfdump` on UDP 9995, a 300-second rotation, a seven-day `nfexpire` retention, a dedicated systemd unit that runs as the `flow` account and that declares `RequiresMountsFor=` and `AssertPathIsMountPoint=` |
| `flow_collector_akvorado` | the **analytics path**: the upstream Akvorado release through Docker Compose, every image pinned by an immutable digest, the console bound to the loopback, the unauthenticated default user removed, and the container ownership of every image verified rather than assumed |
| `flow_collector_security` | the firewall: the two collection ports for the trusted network, the management path, and a default deny for everything else |
| `flow_collector_lan_console` | the **LAN console** (ACT-NETFLOW-LAB-05, corrected by ACT-NETFLOW-LAB-05A): the publication of the console to the trusted LAN, with the address of the collector verified before the binding is written, TLS terminated with the certificate of the local certificate authority of the laboratory, the BasicAuth middleware of the reverse proxy as the authentication, the published port restricted on the **original** destination of the connection (the host port is translated by Docker before the firewall reads the packet), and the private key of the authority isolated in a root-only directory that is not mounted into any container |
| `flow_collector_observability` | the capacity guard: a warning at 70 %, a critical at 80 %, and a **suspension of the pilot ingestion** at 85 % or with less than 10 GiB free. The guard never deletes anything. |

The CLI of the *installed* binaries is verified against the running
binaries rather than assumed, and the role refuses to start a service
whose binary does not expose the options that the configuration uses.

### The exporters

One role, `flow_exporter_softflowd`, manages the three exporters, with
per-host settings in `inventory/host_vars/`. The three stages are three
playbooks, because the stages are three decisions:

```sh
ansible-playbook -i inventory/homelab.ini playbooks/flow_exporter_inference.yml
ansible-playbook -i inventory/homelab.ini playbooks/flow_exporter_collector.yml
ansible-playbook -i inventory/homelab.ini playbooks/flow_exporter_proxmox.yml
```

**A stage that fails stops the deployment before the next stage begins.**
The role verifies the identity of the interface against the live facts of
the host before it installs anything, validates the command line of the
exporter before it activates it, and never starts an exporter whose
interface identity or collector endpoint differs from the approved
inventory.

### The run

```sh
export SSH_AUTH_SOCK=/private/tmp/com.apple.launchd.d79HgW0fyF/Listeners
ansible -i inventory/homelab.ini flow_collectors -m ansible.builtin.ping
ansible-playbook -i inventory/homelab.ini playbooks/flow_collector.yml
ansible-playbook -i inventory/homelab.ini playbooks/flow_collector_stack.yml
ansible-lint playbooks/ roles/flow_collector_* roles/flow_exporter_softflowd
```

The capacity report, the measured values, the execution record and the
operating manual are in
[`../docs/operations/`](../docs/operations/).

### The read-only host survey

The `p40_host_survey` role reads the running state of the inference guest
and writes the observations to the control host. It installs nothing, it
builds nothing, it restarts nothing and it writes nothing on the guest;
the only writes are the two controller-side tasks that produce the
evidence. It does not decrypt the API key, and it reports the *presence*
of the service's environment keys and never their values.

```sh
export SSH_AUTH_SOCK=/private/tmp/com.apple.launchd.d79HgW0fyF/Listeners
ansible-playbook -i inventory/homelab.ini playbooks/p40_host_survey.yml
```

The evidence that the survey produces is
`../docs/forensics/p40-host-survey.md`.

## Requirements

* macOS control host with Ansible Core and `ansible-lint` installed.
* SSH public-key access for `ubuntu@192.168.50.239`; the key must be available
  through the local SSH agent. No private key, password or token belongs in
  this repository.
* The `sops` and `age` binaries on the control host, and the age identity
  that decrypts the managed secret. See "SOPS and age" below.
* The guest address is currently DHCP-assigned. If it changes, update
  `inventory/homelab.ini`; this ACT does not alter guest networking.

Run from this directory:

```sh
export SSH_AUTH_SOCK=/private/tmp/com.apple.launchd.d79HgW0fyF/Listeners
ansible-galaxy collection install -r requirements.yml
ansible-inventory -i inventory/homelab.ini --list
ansible-playbook -i inventory/homelab.ini playbooks/storage.yml --syntax-check
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml --syntax-check
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml --list-tasks --tags preflight
ansible-lint
python3 -m unittest discover -s tests -p 'test_*.py' -v
python3 tests/acceptance/run_engine_transaction.py
python3 tests/acceptance/run_lifecycle_transaction.py
```

### The acceptance of the transactions

`tests/acceptance/run_engine_transaction.py` runs the *real* task files
of the two transactions of the deployment against a simulated guest and
injects the faults that the rollback has to survive. Every fault is a
fault of a *different* transaction, because every transaction has its
own rollback:

* a failure of the **build** after the new engine has been installed.
  The previous engine has to be back in its place, and its identity has
  to be verified;
* a failure of the **restoration** of the build. The preserved engine
  is the only copy of the working engine, so it must never be deleted;
* a failure of the **activation** after a successful compilation. The
  fake API answers the health endpoint and the models endpoint, and it
  answers the completion with an empty content. The rescue of the
  service role has to restore the previous engine, put the previous unit
  back and prove the previous model on the authenticated endpoint;
* a **fresh installation**, which has no earlier engine and therefore
  no rollback target. The deployment must not refuse it;
* an **unchanged** deployment, whose previous run already removed its
  preserved engine. The deployment must not refuse it either;
* an **unusable rollback target**, which has to stop the deployment
  before the activation starts;
* a failure of the **cleanup** of the preserved engine. The healthy new
  service has to survive it, and the incomplete cleanup has to be
  reported instead of a rollback against the artifact that the cleanup
  was removing.

The runner needs the Ansible CLI and a writable temporary directory. When
there is no usable Ansible installation the acceptance is **NOT
EXECUTED**, which is reported with its own exit status and never as a
pass. The transcripts of the runs are kept when the environment variable
`POLYSTRATA_KEEP_TRANSCRIPTS` is set, so that the actual execution is
available for an audit.

### The acceptance of the lifecycle

`tests/acceptance/run_lifecycle_transaction.py` runs the two roles
**sequentially** against one guest that keeps its state between the
runs. The acceptance of the two transactions separately cannot see a
broken lifecycle between them: each of them starts from a guest that
the runner prepared itself, and neither of them reads the state that
the other one left behind.

The scenarios are:

* a **fresh installation** end to end. The build compiles the first
  engine without a rollback target, and the activation has to accept
  the state that the build left behind;
* a **replacement** end to end. The build moves the engine that ran
  aside, the activation replaces it, and the deployment succeeds;
* the **run after the cleanup**. The record of the committed deployment
  has to survive the cleanup, and the committed guest has to be
  classified as an unchanged deployment;
* an **interrupted preservation**. The preservation was interrupted
  between the move of the engine and the writing of its identity, and
  the activation of such a guest has to be refused: the recovery copy
  cannot be verified, and a rollback to it would not be a rollback;
* the **interrupted cleanup**. The commit of a deployment and the
  removal of its recovery copy are two separate operations, and an
  interruption between them leaves a committed deployment that still
  carries the recovery copy of the engine it replaced. The scenario
  runs the whole sequence -- the deployment, the commit, the
  interrupted cleanup, the next deployment, the failure of the next
  activation and the rollback -- and the engine that comes back has to
  be the engine that the record committed, and not the one before it.

The suite carries a **negative control** for every defect of the
lifecycle: a cleanup that deletes the record of the committed
deployment, a record that does not carry the kind of the transaction, a
restoration that accepts a missing identity, a removal that
manufactures a commit out of an uncommitted deployment and an orphan
recovery directory that is accepted as a rollback target each have to
turn the acceptance red.

### The argument lists that the executor received

Both acceptances observe the argument lists of the helper **where they
were executed**. A callback of the acceptance
(`tests/acceptance/callback_plugins/record_argv.py`) records the `cmd`
of every command of the transaction, and the acceptance asserts on the
recorded lists: no argument may carry the `omit` placeholder, and no
argument may carry a whitespace.

The observation matters because the optional arguments of the helper
used to be *omitted* from the argument list with the `omit` placeholder
of Ansible. The placeholder removes a module **option** and not an
**element of a list**, so whether it removes an element of the list
depends on the behaviour of the templating engine of the Ansible
release that runs the deployment. The optional arguments are appended to
the list instead, and the flag and its value are appended together, so
that the helper never receives a bare `--identity` that names no engine
at all.

## SOPS and age

The PolyStrata API key is a managed secret. It is encrypted with SOPS
against an age recipient and only the ciphertext is committed.

### The recipient

The age recipient is
`age1jpjy2dck4gtgtp0lr5vsdn478a4hxm3kl2kyqzen7uga5c3zlyqsa2pya9`.
Its public key is committed at `secrets/age-recipient.pub` and declared in
the repository's `.sops.yaml`, whose creation rule is scoped to
`ansible/secrets/*.sops.yaml`. Every other file of the repository stays in
plain text, so a reviewer reads the deployment without a key.

### The private identity

The matching private identity **never enters the repository**. It lives
outside it on the control host, with permissions `0600`, in a directory that
only the owner may read:

```sh
install -d -m 0700 "$HOME/.config/sops/age"
age-keygen -o "$HOME/.config/sops/age/keys.txt"
chmod 0600 "$HOME/.config/sops/age/keys.txt"
```

The deployment reads it from `SOPS_AGE_KEY_FILE`, which `sops` and the
`community.sops` collection both understand:

```sh
export SOPS_AGE_KEY_FILE="$HOME/.config/sops/age/keys.txt"
```

The path is the only thing that the deployment and the operator's shell
carry. The identity's content is never an argument of a process, never an
environment dump and never in a log.

#### Backup and recovery

The identity file **is** the secret. Without it the encrypted API key in
`secrets/polystrata-api-key.sops.yaml` cannot be decrypted, and the
deployment cannot install the credential on the guest.

* Back the file up to two independent, encrypted destinations outside this
  machine - a password manager's file vault and an offline copy are the
  usual choices. Do **not** put it into Git, into a chat, into a ticket or
  onto a network share.
* Keep the permissions at `0600` on every copy, and keep the containing
  directory at `0700`.
* Test the backup by decrypting the secret with it:
  `SOPS_AGE_KEY_FILE=<backup> sops --decrypt secrets/polystrata-api-key.sops.yaml`.
  A backup that has never decrypted anything is not a backup.
* To recover, copy the file back to the documented path, restore the
  permissions and export `SOPS_AGE_KEY_FILE`.
* To rotate, generate a new identity, add its recipient to `.sops.yaml`,
  re-encrypt the secret with `sops --encrypt --in-place`, install the new
  key on the guest through the deployment and only then retire the old
  identity.

### Rotating the API key

The key itself is in `secrets/polystrata-api-key.sops.yaml`. To rotate it,
decrypt, replace the value with a new one of at least 256 bits of
cryptographically secure randomness, re-encrypt in place and run the
deployment again:

```sh
python3 -c "import secrets; print(secrets.token_hex(32))"   # 256 bits
sops --encrypt --in-place secrets/polystrata-api-key.sops.yaml
```

## API authentication

The inference service requires an API key. The key is managed as a secret
(see "SOPS and age" above) and reaches the guest only as a systemd
credential.

### The delivery path

1. The `sops_secret` role decrypts `secrets/polystrata-api-key.sops.yaml` on
   the **control host**, with `community.sops.load_vars`. The decrypted value
   is never transferred over SSH in the clear and never lands in a task
   argument.
2. The `polystrata_service` role writes the key to
   `/etc/polystrata-credentials/api-key`: a root-owned file with mode
   `0400`, **outside** `/opt/polystrata` and **outside**
   `/srv/polystrata-data`. The service account can read neither of the two
   directories, so it cannot read the credential through them.
3. The unit declares the credential:

   ```ini
   LoadCredential=polystrata-api-key:/etc/polystrata-credentials/api-key
   ```

   systemd reads the file and hands it to the service as a read-only file in
   a private per-service directory that only root can read. The key is
   therefore never an argument of `ExecStart=`, never in the unit file and
   never in the process table.
4. `ExecStart=` runs `/usr/local/sbin/polystrata-start`, a root-owned
   wrapper that reads the credential from `$CREDENTIALS_DIRECTORY` and
   exports it as `STRATA_API_KEY` immediately before it execs the server.
   systemd makes the credential readable by the unit's own user, so the
   wrapper runs as the service account and needs no privilege of its own.
   The server therefore keeps running unprivileged and the unit keeps its
   hardening.

The upstream server refuses to start with an empty `STRATA_API_KEY`, and the
wrapper refuses to start the server at all when the credential is absent,
empty or malformed. **An empty key therefore prevents the service from
starting** rather than silently switching the authentication off.

### The tests

The deployment proves the authentication against the live service before the
service is exposed:

| Case | Expectation |
| --- | --- |
| completion request without a key | `401` |
| completion request with a wrong key | `401` |
| completion request with the configured key | `200` and a nonempty answer |
| the key in `ExecStart=` or in the unit file | absent |

The key never appears in a log, in a Git change or in the arguments of a
unit. The check reads the unit from the running systemd manager, so it
observes the deployed unit and not the template.

### The trusted-LAN firewall

The guest had no firewall at all, so the service could not be exposed
without exposing every port of the guest. The `inference_firewall` role
installs this policy with UFW:

* the default for incoming traffic is **deny**;
* the outgoing traffic is allowed;
* SSH is allowed from the trusted LAN, so that the deployment keeps its own
  management path;
* the PolyStrata port is allowed from the trusted LAN **only**;
* everything else is refused.

The trusted LAN is declared as `inference_trusted_lan_cidr` in the group
scope. The deployment reads the effective policy back from the firewall and
fails when it is not the policy that it requires.

## The Flint model on the strata-poly engine

### The pinned upstream revision

The deployment pins PolyStrata at
`f096adb0c2739b6348a5c69f94dfb09737c4b044`, which is the upstream release
`v0.1.45-poly.3`. It is the first upstream revision that supports **both**
features that this deployment needs:

* the `flint` model family, which the upstream project marks experimental
  and which runs on the `strata-poly` engine;
* the experimental Pascal path of the CUDA 12 engine, which
  `-DSTRATA_EXPERIMENTAL_SM60=ON` compiles for compute capability 6.1.

The revision before the change was
`7a6c098362d014cd7a0b498897ae387635169c41`, the tip of the upstream `main`
branch. It already carries the Flint family, but the `-poly` releases are a
separate line of the upstream engine work, and `v0.1.45-poly.3` is the first
revision that upstream itself released with both features together. The
commit is pinned by its immutable SHA, not by a tag, so the deployment
cannot drift when a tag is moved.

The upstream project states that the CUDA 12 build of the `strata-poly`
engine is untested on Pascal and Volta cards. The deployment therefore does
not take the upstream's word for it: it compiles the engine for the card
that is actually in the guest and proves that the Pascal code is in the
binary.

### The engine is separate

The `strata-poly` engine is built into `engine-poly/`, next to the working
`strata` engine of `engine-cuda12/`. The two never share a directory, so
building the Pascal engine cannot disturb the running Qwen engine. The
CMake build directory of the CUDA 12 poly build is `build-poly-cuda12/`.

The engine is compiled from the pinned upstream revision
`f66f19b9244cd30da5b30a41834d46896e808c7d` ("Merge PR 87: build
strata-poly for Pascal sm_60 again"). The revision that was deployed
before, `f096adb0c2739b6348a5c69f94dfb09737c4b044`, carries the model
families but calls `__dp4a` and asks cuBLAS for a tensor-core algorithm
that the Tesla P40 does not have; the pinned revision replaces the first
with a wrapper that has a bit-exact fallback and the second with the
default that every card supports.

`engine-poly/BUILD.json` records the fingerprint of the source that the
engine was compiled from. The deployment computes the fingerprint of the
checkout with the upstream's own function and compares the two, so an
engine that was compiled from an older revision is never taken for a
ready one.

### The engine is replaced as a transaction

The engine that runs is an open file of the running process, and the
upstream procedure replaces that file with a copy of the one it has just
built. A copy onto a file that a running process holds open fails with
"Text file busy", so the engine has to be taken out of the way first. The
deployment does that without ever stopping the service:

1. the directory `engine-poly/` is moved aside into
   `/opt/.polystrata-engine-preserve/`. A move does not change the inode,
   so the running process keeps the engine it already has and keeps
   answering;
2. the upstream procedure builds a fresh engine into `engine-poly/`;
3. the new engine is proved by its own metadata and by its own device
   code, exactly as above;
4. only then is the preserved directory removed.

If the build or the proof fails, the rescue of the `polystrata` role
removes the engine that the failed build left behind, moves the preserved
engine back into `engine-poly/`, starts the service again on it and stops
the deployment with the reason. A failed build therefore never leaves the
guest without a working inference service.

### The state of the deployment is one contract

The helper `roles/polystrata/files/engine_preserve.py` owns the lifecycle
of the preserved engine, and it decides what the state of the guest is in
**one** place. The build, the activation and the commit all read that one
decision, so they cannot disagree about it.

The **transaction record** in `/opt/.polystrata-engine-preserve/transaction.json`
is the authority on the state of the deployment. It carries the phase
(`fresh`, `preserving`, `built`, `activated` or `restored`), the kind
(`fresh` or `replacement`) and the identity of the engine that the
deployment committed.

* A successful activation is committed **explicitly**, with the `commit`
  operation of the helper. The commit does not depend on there being an
  older engine to remove, so a **fresh installation commits its first
  engine** exactly like a replacement commits its second one.
* The identity of the **committed** engine is **enforced**: the engine in
  place has to be the engine that the record names, or the state is
  `unknown` and the deployment halts. A committed deployment also
  requires its active engine: a leftover recovery directory does not
  stand in for it.
* The build **fails closed** on an `unknown` state. A guest that carries
  an executable and no record is exactly what an interrupted upgrade
  leaves behind, and the build that went ahead with it would write a
  record that hides the ambiguity.
* Such an installation is resolved **explicitly**, either by the `adopt`
  operation of the helper, which records the engine that the guest
  carries as the committed one, or by the approval
  `polystrata_engine_approve_unknown_state`, which tells the helper that
  the operator decided to replace an engine that no record explains.
  The adoption only accepts an **absent** record: a record that is
  there but cannot be parsed is the evidence of an interrupted write,
  and it is preserved for a forensic inspection instead of being
  overwritten.
* An invalid or unreadable record resolves the state of the guest to
  `unknown` **before** any filesystem-based classification, including
  the fresh installation. A guest that carries a truncated record and no
  engine at all is therefore not a fresh installation: the ordinary
  build path must not overwrite the evidence with a valid record. The
  preservation refuses such a guest even when the replacement was
  approved explicitly.

### No recovery artifact is touched without authorization

Every operation of the helper obeys one invariant:

> No operation may destroy, replace or certify a recovery artifact
> unless the persisted transaction state and the artifact's own
> identity authorize that operation.

The consequences are visible in the deployment:

* The **removal** of the recovery copy never creates a committed record.
  It requires an existing, identity-matching committed record, because
  the removal is the irreversible boundary of the deployment: a removal
  that manufactured the commit by itself destroyed the rollback target of
  a deployment that nobody verified, and it recorded an engine that
  nobody proved. The commit is idempotent, so a repeat run of a
  successful deployment reports no change.
* A recovery copy is a **verifiable** rollback target only when it
  carries a recorded identity that matches its own bytes. An orphan
  preservation directory, whose transaction is missing, is an `unknown`
  state and the deployment halts on it: it needs an explicit recovery
  decision, not an automatic acceptance.
* An **interrupted cleanup** -- a committed deployment that still
  carries the recovery copy of the engine it replaced -- is reconciled
  before any new build, with the `reconcile` operation of the helper.
  The leftover is not the rollback target of the next replacement: the
  engine that the record committed is, because that is the engine that
  the next build replaces. The reconciliation verifies the committed
  identity before it touches anything, and the restoration refuses a
  stale generation even when the reconciliation was not run.
* The reconciliation **never destroys a recovery artifact to make room
  for another one**. The committed engine is copied into a *staging*
  directory that is unique to the attempt, the copy is verified there
  by its own SHA-256 against the committed identity, and only then is
  it put in the place of the recovery copy. The superseded copy is
  renamed into a *retired* directory of its own rather than deleted. A
  reconciliation that fails therefore leaves the recovery copy, the
  engine that runs and the staging directory of the attempt exactly as
  they were, and a retry stages into a directory of its own instead of
  deleting the artifact of the earlier attempt. The leftovers of the
  reconciliations are removed by the cleanup, which is the irreversible
  commit boundary.

### The proof that the P40 has code to run

A successful compilation for another CUDA architecture is not a validation
of the Tesla P40. The deployment therefore requires three things:

1. the engine's own `BUILD.json` reports a **local** build, the **CUDA 12**
   toolkit, the architecture **sm_61** and the fingerprint of the pinned
   source;
2. the engine binary exists and is executable; and
3. `cuobjdump --list-elf` on the binary reports device code for **sm_61**,
   so the Pascal kernels are actually in the binary and not merely
   configured.

### The model

The model is selected declaratively. The registry in
`inventory/group_vars/inference.yml` carries the metadata of every known
model, and `polystrata_model_select` names the entry that the deployment
activates. The default is `qwen36`; `flint` is the rollback target.

| | `qwen36` | `flint` |
| --- | --- | --- |
| Family | `qwen36` (Qwen3.6-35B-A3B) | `flint` (Flint 40B-A2.5B) |
| Size | `UD-Q2_K_XL` | `UD-Q3_K_XL` |
| File | `Qwen3.6-35B-A3B-UD-Q2_K_XL.gguf`, about 12.6 GB | `flint-UD-Q3_K_XL.gguf`, about 18.5 GB |
| Repository | `unsloth/Qwen3.6-35B-A3B-MTP-GGUF` | `unsloth/flint-GGUF` |
| Revision | `5bc3e238d916f48a861bac2f8a1990a0e9b7e98d` | `20468edfc38ab43d6914cc88b08cbecb05d0fc62` |
| SHA-256 | `ed7cda7e38985b4fcff76475865135039641d2bfbac3c169df15ca770f37fb0c` | `91b8d85ab6ff7fb095d9a972f9afa6f3fa2b9acb642867a079f3e013ea3c350c` |
| Context | 32,768 | 32,768 |

Each model has its own directory, its own pack folder and its own run
configuration, so the artifacts of one model never overwrite the artifacts
of another.

The artifact of Qwen3.6 comes from the MTP repository rather than from
`unsloth/Qwen3.6-35B-A3B-GGUF`: the headers of the plain file carry no
`qwen35moe.nextn_predict_layers` and no `nextn.*` tensor, so it has no
embedded MTP block, while the file of the MTP repository carries one layer
and four tensors. The MTP repository is also the artifact that the pinned
PolyStrata revision names for the `qwen36` family, and the revision, the
size and the digest above are the ones that revision carries.

The model file lives on the dedicated model filesystem, in
`/srv/polystrata-data/models/qwen36-UD-Q2_K_XL/`. Its checksum is verified
against the pinned digest **before** the service is switched over to it, and
the tokenizer of the pack folder must be in place, because the server reads
the tokenizer from the run configuration. The download is resumable and it
writes into a staging file that is published by a rename only after the
digest matches, so an interrupted run never leaves a half-written artifact.

### The run configuration

The run configuration is `strata-qwen36-ud_q2_k_xl.json`. It names the
`strata-poly` engine, the model file, the tokenizer and the CUDA 12
toolkit. It carries **no** `api_key`: the key belongs in the systemd
credential, and the deployment asserts that the configuration does not
carry one.

The activation is proved and it rolls back. The model that runs before the
change is recorded with its unit, and a failure of the activation restores
that unit, restarts the service and verifies the authenticated inference
on the restored model. The failure and the result of the rollback are
reported separately.

The rollback covers the **whole** activation, not only the first health
check. The model listing, the three authentication cases, the structured
tool call, the coding completion and the long prompt are all inside the
same transaction, so a model that comes up and answers the health
endpoint but refuses the authenticated requests, or that answers the wrong
model, is rolled back like any other failed activation. The verification
evidence is written after the transaction, so a rollback leaves a record
of what was measured and of what was restored.

## The Coder installation is the rollback target

The Qwen3.8 Coder installation stays complete and untouched:

* the `strata` engine in `engine-cuda12/`, with its `BUILD.json`;
* the run configuration `strata-coder-iq1_m.json`;
* the two model shards in `/srv/polystrata-data/models/coder-IQ1_M/`.

The deployment asserts that all of them are present and that the shards
match their pinned digests, so that a rollback is always possible. A
re-checkout of the source copies the engine and the run configuration
aside before the directory is replaced and restores them afterwards.

To roll back, point the startup wrapper at the Coder run configuration. The
wrapper is the file that names the configuration, not the unit:

```sh
sudo -n sed -i 's|strata-flint-ud_q3_k_xl.json|strata-coder-iq1_m.json|' \
    /usr/local/sbin/polystrata-start
sudo -n systemctl restart polystrata.service
```

The service then answers on the same address with the same API key, and the
verification task confirms the answer.

## Storage layers

The guest has two storage layers, and each one is managed by exactly one
tool.

| Layer | Managed by | Resource |
| --- | --- | --- |
| VM definition and disks | OpenTofu (`pve-opentofu-ubuntu/`) | `scsi0` root disk, `scsi1` model disk |
| Filesystem and mount | Ansible (`roles/model_storage`) | ext4 at `/srv/polystrata-data` |

The 100 GB Ubuntu root disk keeps the operating system and the CUDA
toolchain. The 300 GB model disk carries the PolyStrata model shards. The
disk is created and attached by OpenTofu; Ansible never changes the VM
definition, the Proxmox host or the OpenTofu state.

### The dedicated model disk

The model disk is discovered by the serial `polystrata-models` that OpenTofu
sets on it. The device name inside the guest (`/dev/sdb` on the current
build) is a function of the enumeration order of the virtio disks and is
never assumed, never written down and never persisted in `/etc/fstab`.

The `model_storage` role is fail-closed:

* it selects only whole disks whose serial matches, and corroborates the
  serial with the measured size;
* it refuses zero candidates and more than one candidate, so an ambiguous
  device identity is an error rather than a guess;
* it refuses the root disk;
* it refuses a disk that is mounted anywhere other than the managed mount
  point `/srv/polystrata-data`. The mount points are read from `lsblk`,
  whose column is `MOUNTPOINTS` in the plural; a check that reads the
  singular `mountpoint` never sees a mount and would silently accept a
  disk that is already in use;
* it refuses a disk whose filesystem UUID differs from the UUID that
  `/etc/fstab` declares, and it refuses a disk that carries no UUID at all
  while a UUID is required, because the mount source is persisted by the
  filesystem UUID;
* it refuses the managed mount point when another device owns it, so that
  the role never mounts the model disk over the data of another device.
  The owner of a mount target is observed with
  `findmnt --output SOURCE,TARGET`;
* it accepts a disk that is **not mounted yet**, because the identity check
  runs before the role creates the filesystem and mounts it. A blank disk
  is formatted for the first time, and a disk that already holds the
  managed ext4 filesystem is mounted again. A disk that is not mounted is
  never refused on its own;
* it refuses a disk that carries a partition table, a filesystem signature
  or a UUID, so existing data is never overwritten — the independent blank
  check exists because `community.general.filesystem` cannot detect every
  existing data format;
* it creates the ext4 filesystem with `force: false`, only on the verified
  blank disk;
* it mounts the filesystem persistently by its **filesystem UUID** with
  `ansible.posix.mount` and `state: mounted`;
* it preserves the mount and the existing data on every subsequent run: a
  disk that already holds the managed ext4 filesystem is reused, not
  reformatted;
* it requires the model filesystem to be mounted before the PolyStrata
  installation continues.

The storage provisioning runs separately, before the read-only preflight:

```sh
cd ansible
export SSH_AUTH_SOCK=/private/tmp/com.apple.launchd.d79HgW0fyF/Listeners
ansible-playbook -i inventory/homelab.ini playbooks/storage.yml
```

Verify it on the guest:

```sh
findmnt /srv/polystrata-data
df -h /srv/polystrata-data
```

The `polystrata.yml` playbook runs the same role first, so a full
deployment cannot proceed without the model filesystem. The role is also
selected by the `storage` tag.

### The service depends on the model mount

The model shards live on the dedicated model filesystem, so the systemd
unit declares that dependency explicitly:

```ini
[Unit]
RequiresMountsFor=/srv/polystrata-data
AssertPathIsMountPoint=/srv/polystrata-data
```

`RequiresMountsFor=` pulls in the `srv-polystrata\x2ddata.mount` unit and
orders the service after it, so the service never starts before the model
filesystem is mounted. `AssertPathIsMountPoint=` refuses the start when the
path is an ordinary directory, so a missing mount is a visible startup
failure instead of a silent fallback to the root filesystem.

`ReadWritePaths=/srv/polystrata-data` alone is not enough: it grants the
write access but establishes no ordering against the mount. The effective
dependencies are observable on the guest:

```sh
systemctl show polystrata.service \
  -p RequiresMountsFor -p Requires -p After
```

The mount keeps its `nofail` option, so the guest still boots when the
data disk is unavailable; only PolyStrata refuses to start.

The upstream `setup.sh` downloads the two model shards (about 58 GB) and
then builds the MTP draft layer (about 8 GB) on the same filesystem. On the
observed link that is well over three hours, so
`polystrata_install_timeout` is six hours: the timeout has to cover the
download and the build together, not either of them alone. An interrupted
run leaves the download in place and the next run resumes it.

## Live deployment

The deployment runs on a macOS control host with a working SSH agent. It
installs packages on the guest, performs at most one guest reboot and starts
the service. It does not change the Proxmox host or the VM definition.

```sh
cd ansible
export SSH_AUTH_SOCK=/private/tmp/com.apple.launchd.d79HgW0fyF/Listeners
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml
```

A read-only preflight that changes nothing on the guest:

```sh
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml --tags preflight
```

## Tag isolation

`--tags preflight` selects only read-only checks. The preflight tasks carry
the `preflight` tag and the installing tasks carry the `base` tag; no role
declares a role-level tag, so an installing task can never inherit
`preflight` from its role. The playbook uses a single play, so every check
is selected exactly once. Verify the selection before every deployment:

```sh
ansible-playbook -i inventory/homelab.ini playbooks/polystrata.yml --list-tasks --tags preflight
```

The selected list must contain no package install, no download, no reboot and
no service change. The local test suite asserts this.

## Managed state

* Ubuntu 24.04 x86_64 guest only.
* Proprietary NVIDIA 580 server driver for the passed-through Tesla P40.
* NVIDIA's authenticated CUDA 12.9 repository and minimal toolkit packages.
* PolyStrata at upstream commit
  `7a6c098362d014cd7a0b498897ae387635169c41`, under `/opt/polystrata`.
* Coder IQ1_M model under `/srv/polystrata-data`, pinned to Hugging Face
  revision `5348543e0147355ac9cbcb031184a3546350988e`.
* The dedicated 300 GB model disk on `scsi1`, formatted as ext4 and mounted
  at `/srv/polystrata-data` by filesystem UUID.
* `polystrata.service`, bound only to `127.0.0.1:8080`.

The driver and toolkit are pinned independently: the driver to the Ubuntu
`580-server` branch and CUDA to versioned `12.9` packages. The unversioned
`cuda` metapackage, open NVIDIA driver packages and CUDA 13 are prohibited.

The upstream setup procedure also builds the model from the checked-out
source. The checkout must therefore be repeatable: the `git` module creates
its remote temporary directory *inside* the directory it works in, so a clone
straight into the installation directory leaves a staging directory behind
and the clone refuses the non-empty destination. The checkout therefore
clones into a sibling directory and moves it into place, and the ownership
of the installation directory is restored afterwards. The git commands that
read the repository run as the account that owns it, because git refuses a
repository that belongs to another user.

## Capacity and failure policy


Preflight keeps three memory quantities apart. The *configured* capacity is
the declarative VM memory of OpenTofu VM 200 (`memory.dedicated = 49152`, that
is 48 GiB); the guest exposes no standard DMI attribute for the configured size,
so the known declarative allocation is the source of that capacity. The
*usable* memory is the guest's `MemTotal` after the kernel's own
reservations, and the *workload* budget is the selected model's runtime
requirement, which is not a capacity threshold.

PolyStrata documents 32 GB of system RAM for IQ1_M. A guest that is
configured with at least 32 GiB and reports a slightly smaller `MemTotal`
because the kernel reserved memory satisfies that requirement and must not fail
the deployment. A guest that is materially smaller, or that cannot expose the
configured capacity, fails the preflight with the measured deficit. Fix a
deficit in a separately approved OpenTofu change (VM memory, disk expansion,
or an additional disk); this playbook never repartitions a disk.

### Incremental disk capacity

The disk requirement is the space that the installation *still* needs, not a
fixed total. The preflight measures the free space of the filesystem that
backs the model directory and compares it with:

* the size of every model shard that is missing or invalid, less the bytes
  that a partially downloaded shard already occupies, so the occupied space
  is never counted twice;
* the MTP draft layer, if it is not in place;
* the transient space that one running download needs for the incomplete
  file that it renames into place, charged once and only when something has
  to be downloaded;
* the toolchain, source and build caches; and
* a documented safety margin.

The measurement is taken on the deepest existing ancestor of the model
directory, so it follows the dedicated model filesystem once it is mounted:
the 300 GB model disk is measured when it is in place, and the 100 GB root
disk is measured only while the model directory still lives there.

An installation that is already complete therefore needs only the toolchain
overhead and the margin, and a repeat run over the disk that the first run
filled succeeds. A disk that cannot hold the missing shard still fails with
the measured deficit.

If the GPU or proprietary driver cannot initialize, the API cannot become
healthy, or SSH does not recover after the required guest reboot, the playbook
fails and does not claim a complete deployment.

## Idempotency

A second run over an unchanged installation must not install, reboot,
download or restart anything. The installation decision is derived from the
checked-out commit, the engine metadata, the model configuration and the
SHA-256 digest of every pinned model shard, so a valid installation skips
`setup.sh` and the model download entirely. The `daemon-reload` of the
service unit follows the unit template change only.

The verification evidence is split into the stable state of the installation
and the per-run observations. The stable part - the health of the API and the
published model list - decides whether the managed configuration changed.
The per-run part - the verification timestamp, the inference response with
its identifier, creation time and token counts, and the GPU telemetry - is
retained as execution evidence but is not a change of the configuration. Two
successful verification runs therefore rewrite nothing and restart no
service.

## NVIDIA driver dependency closure

The preflight accepts the deployment's own managed proprietary 580 server
packages and their real Ubuntu 24.04 dependency closure: the DKMS package,
the kernel common, kernel source and compute utilities packages, the matching
libraries and the versioned firmware package. The closure is declared in
`group_vars/inference.yml` and mirrors
`tests/fixtures/nvidia_580_server_closure.json`, which records the
dependencies of the `nvidia-graphics-drivers-580-server` source package.

This is not a blanket `nvidia-*` allow rule. A package that is neither
managed nor a declared dependency is still a conflict, a different driver
branch is rejected, an open kernel module package is rejected, and an
installed closure member whose version does not satisfy the declared
constraint is rejected.

## NVIDIA driver activation

The first `nvidia-smi` invocation is a readiness probe, not a success
criterion. If the newly installed proprietary module is not yet active, the
playbook performs the single permitted guest reboot, reconnects and then
validates `nvidia-smi` strictly. A probe that fails without a package change
is an unexpected failure and stays visible.

A repeat run accepts the deployment's own managed 580 server packages. A
different driver branch, an open kernel module package or inconsistent
dependency versions are rejected by the preflight and must be resolved
explicitly.

## Application uninstall (preserve model storage)

1. Stop and disable the service: `sudo systemctl disable --now polystrata.service`.
2. Remove `/etc/systemd/system/polystrata.service` and run `sudo systemctl daemon-reload`.
3. Remove the service account and the application directory:
   `sudo userdel polystrata` and `sudo rm -rf /opt/polystrata`.
   Leave `/srv/polystrata-data` and its mounted 300 GB filesystem untouched;
   they contain the Flint and Coder model data.
4. Remove the CUDA repository keyring and versioned CUDA 12.9 packages, then
   the NVIDIA 580 server driver packages, using an explicit reviewed package
   removal. Do not purge unrelated packages or branch automatically.
5. Reboot the guest and verify SSH, cloud-init and QEMU Guest Agent.

The OpenTofu PCI mapping, the VM definition and the model disk are not
rollback targets of this Ansible deployment.
