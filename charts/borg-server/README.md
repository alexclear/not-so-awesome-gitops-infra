# borg-server

A small, Kubernetes-native **Borg 1.4.x repository server** for external
Borg/Borgmatic clients. Exposes a single Pod running `sshd` + `borg serve`
behind a forced-command `authorized_keys` model with exact
`--restrict-to-repository` confinement.

This is the **server** chart. Borgmatic, scheduling, retention, S3
adapters, and dump orchestration are explicitly out of scope and belong
to client-side configuration.

```text
external Borg/Borgmatic client
          |
          | SSH (forced command, restrict)
          v
Kubernetes Service (port 22)
          |
          v
single borg-server Pod
    + OpenSSH server (sshd)
    + Borg 1.4.x `borg serve`
          |
          v
persistent filesystem
          |
          v
PVC / Ceph RBD
```

## Why this chart exists

Borg upstream explicitly supports an SSH forced-command model with the
OpenSSH `restrict` directive and the `--restrict-to-repository` flag,
which confines a key to exactly one repository. This chart wires that
model into a Kubernetes-friendly runtime: a StatefulSet, a single RWO
PVC, a `Secret`-rendered `authorized_keys`, an operator-managed SSH host
key, and a hardened `sshd_config` with keepalive values chosen to avoid
the well-known "borg serve holds the lock after a broken SSH
connection" failure mode.

Reference:
[Borg serve — SSH forced command recommendations](https://borgbackup.readthedocs.io/en/1.4.5/usage/serve.html).

## Threat model

A client holding an authorized SSH key:

* **Cannot obtain a shell** on the server. The forced command in
  `authorized_keys` invokes `borg serve` only. sshd's `PermitTTY no`
  and the `restrict` directive disable port/agent/X11/PTY forwarding.
* **Can only access its assigned repository**. The forced command uses
  `borg serve --restrict-to-repository /repository/<repo>`, which
  Borg 1.4.5 supports. Each key maps to exactly one repository.
* **Cannot reach other Borg repositories on the same volume**. Borg
  refuses to operate on a path outside the forced-command restriction.
* **The server has no Kubernetes API token mounted.**
  `automountServiceAccountToken: false` is the default.
* **Host identity is persistent**. The chart refuses to render without
  an operator-provided Secret containing `ssh_host_ed25519_key`.
  Rotating host identity on every pod start would silently break
  client trust.
* **Encryption remains a client concern**. Borg repository
  confidentiality depends on the client-side passphrase/repokey.

What this chart does **not** claim:

* "Append-only" is **not full ransomware-immunity, but it is not
  worthless either**. Per the [Borg 1.4.5 docs on append-only
  mode](https://borgbackup.readthedocs.io/en/1.4.5/usage/notes.html#append-only-mode-forbid-compaction):
  while `--append-only` is in effect, the client can still issue
  `borg delete` and `borg prune` — they update logical archive
  state, but they cannot overwrite, delete, or compact already
  committed repository segments. Borg explicitly positions this as
  useful against a *compromised* backup client, because an attacker
  who only has the client key cannot permanently destroy data while
  append-only is enforced. The catch: if a privileged/admin action
  later turns append-only off, those logical deletions can become
  permanent. If you need genuine immutability, use a separate,
  offsite, write-once storage tier.
* "Ceph RBD is a backup" is **not true**. Replicated RBD is storage
  redundancy, not an independent backup. Configure an offsite/independent
  second copy.
* "Putting Borg atop S3 FUSE = durable object backup" is **not advised**.
  S3 FUSE layers can corrupt Borg's segment semantics; use direct
  filesystem or native object storage adapters.

## Pinned version

| Component | Version    | Notes                                                  |
|-----------|------------|--------------------------------------------------------|
| Borg      | **1.4.5**  | Latest 1.x stable as of 2026-07-18.                    |
|           |            | Borg 2.x is pre-release and **NOT** supported here.    |
| Kubernetes| >= 1.28.0  | `runtimeDefault` seccomp profile is required.          |
| Helm      | >= 3.10    | JSON Schema draft/2020-12 requires recent helm.        |

## Required operator prerequisites

1. **A qualified Borg 1.4.5 image**. This chart does **not** ship an
   image. Either:
   * Build the internal image from
     `infrastructure/borg-server/image/Dockerfile` and push to
     `registry.spbnix.com/infra/borg-server:<tag>`, **or**
   * Use an image you have audited yourself for `borg 1.4.5`,
     `/usr/sbin/sshd`, and a non-root `borg` user (UID 1000) with
     `$HOME=/home/borg`.

   Do **not** use a random community image merely because it exists.
   See [borgbackup#4364](https://github.com/borgbackup/borg/issues/4364).

2. **A StorageClass** (or an existing PVC) for the Borg repository.
   The intended backend is Ceph RBD via the `ceph-block-3` class
   (RWO). Any RWO-capable class is acceptable; the chart does not
   hardcode storage class names.

3. **An SSH host-key Secret** (operator-managed):

   The chart's default `sshd_config` advertises an **Ed25519-only** host
   key at `/etc/ssh/keys/ssh_host_ed25519_key`. RSA is **optional**;
   you only need it if you must support very old clients.

   ```bash
   # Minimum required: Ed25519 only.
   ssh-keygen -t ed25519 -N '' -f ssh_host_ed25519_key
   kubectl create secret generic borg-host-keys \
     --namespace=backup \
     --from-file=ssh_host_ed25519_key=./ssh_host_ed25519_key
   ```

   If you also need an RSA host key (rare), add it to the same Secret:

   ```bash
   ssh-keygen -t rsa -b 4096 -N '' -f ssh_host_rsa_key
   kubectl create secret generic borg-host-keys \
     --namespace=backup \
     --from-file=ssh_host_ed25519_key=./ssh_host_ed25519_key \
     --from-file=ssh_host_rsa_key=./ssh_host_rsa_key
   ```

   When RSA is mounted but not declared in `sshd_config`, sshd will log
   a warning. When the default chart-rendered `sshd_config` is in use
   the warning is silenced and the `ssh_host_rsa_key` file is simply
   ignored.

4. **A client SSH keypair** per client. Register the **public** key in
   `values.yaml` (or via an ExternalSecret/Secret that you reference).

5. **Optional**: an existing PVC if you do not want the chart to
   provision one (`persistence.existingClaim`).

## Example values (safe fake keys)

```yaml
image:
  repository: registry.spbnix.com/infra/borg-server
  tag: "1.4.5-1"
  pullPolicy: IfNotPresent

ssh:
  hostKeysSecretName: borg-host-keys

persistence:
  enabled: true
  storageClass: ceph-block-3
  size: 200Gi

service:
  type: ClusterIP
  port: 22

clients:
  macbook:
    repository: macbook
    permissions: all
    publicKey: |
      ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleFakeKeyDoNotUse ch@macbook
  nas:
    repository: nas
    permissions: append-only
    publicKey: |
      ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAnotherExampleFakeKeyDoNotUse backup@nas
```

## Architecture in detail

* **Workload**: `StatefulSet` with `replicas: 1`. Borg's repository
  filesystem is a single-writer RWO volume; running two pods against
  the same PVC would corrupt the repository. The StatefulSet gives a
  stable hostname and orderly termination.
* **Storage**: a separate PVC (not `volumeClaimTemplates`) so the
  `persistence.existingClaim` path is clean.
* **sshd**: listens on container port `2222` (unprivileged); the
  Service exposes `22 -> 2222`. This avoids `CAP_NET_BIND_SERVICE`.
* **`authorized_keys`**: rendered from a `Secret` of type `Opaque`
  via a `stringData` template. Each line is exactly:
  `command="borg serve --restrict-to-repository <path>[ --append-only]",restrict <key> <comment>`.
  All inputs are regex-validated in `values.schema.json` and
  double-checked in the template. Newline/CR injection is rejected.
  The Secret is mounted as a **read-only subPath FILE** at
  `/etc/ssh/authorized_keys` (a system path; not under `$HOME/.ssh`).
  `sshd_config` sets `AuthorizedKeysFile /etc/ssh/authorized_keys`.
  This is a deliberate departure from the conventional
  `~/.ssh/authorized_keys` layout: kubelet-managed Secret-volume
  directories land with mode `drwxrwsrwt 3777`, which OpenSSH's
  `StrictModes=yes` correctly rejects. Using a subPath FILE
  mount under the image-baked `/etc/ssh/` directory (mode 0755
  root:root) keeps the parent directory StrictModes-compliant
  without fighting kubelet or disabling StrictModes.
* **Host keys**: mounted from a separate operator-managed Secret
  read-only. The chart refuses to render if `ssh.hostKeysSecretName`
  is empty.
* **Privileges**: `runAsNonRoot: true`, `readOnlyRootFilesystem: true`,
  `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`,
  `seccompProfile: RuntimeDefault`, `automountServiceAccountToken: false`.

## Client initialization (Borg 1.4.5)

On the client host, with a key registered as a client in the chart:

```bash
# 1. Verify the server is reachable and the forced command is honored.
ssh -p 22 -i ~/.ssh/borg_ed25519 borg@<host> echo "this will fail with 'restricted'"

# 2. Initialize the repository.
borg init \
  --encryption=repokey-blake2 \
  ssh://borg@<host>:22/repository/macbook

# 3. Create the first archive.
borg create \
  ssh://borg@<host>:22/repository/macbook::first-archive-$(date +%Y%m%d) \
  /home/<user>/Documents

# 4. List archives.
borg list ssh://borg@<host>:22/repository/macbook
```

Notes on the URL path:

* `ssh://borg@host:22/repository/<repo>` is the **absolute** remote
  path form. Per the [Borg 1.4.5 general docs](https://borgbackup.readthedocs.io/en/1.4.5/usage/general.html),
  an absolute path after the host/port is interpreted as an absolute
  path on the server.
* `ssh://borg@host:22/./repository/<repo>` is the **relative** form
  and would be resolved against the server's current working
  directory. Borg would then reject it because the server-side
  `--restrict-to-repository /repository/<repo>` restricts the
  *absolute* path. Do not use the `./` prefix; it is a different
  filesystem location from `/repository/...` once canonicalized.
* Do **not** copy stale Borg 2.x syntax.

The runtime test in
[`tests/runtime/run-runtime-tests.sh`](tests/runtime/run-runtime-tests.sh)
constructs an equivalent absolute-path URL beneath its per-invocation
temporary work directory (a `mktemp -d` scratch path; see `$WORK/repo`
in the harness) and proves that `borg init`, `borg create`, and
`borg list` succeed against exactly the `--restrict-to-repository`
path, while `borg init` against a sibling path is correctly rejected.
The scratch directory lives and dies with each harness invocation, so
consecutive runs do not observe one another's repository state.

## Borgmatic example (client-side)

Borgmatic is not part of this chart. The following snippet is for an
**external workstation** that uses this server:

```yaml
# ~/.config/borgmatic/config.yaml  (on the client)
location:
  source_directories:
    - /home/<user>/Documents
    - /home/<user>/Pictures
  repositories:
    - ssh://borg@<host>:22/repository/macbook

storage:
  encryption_passphrase: <from secrets manager; not committed>
  archive_name_format: 'macbook-{now}'

retention:
  keep_daily: 7
  keep_weekly: 4
  keep_monthly: 6

consistency:
  checks:
    - disabled
  prefix: 'macbook-'
```

## Restore examples

Borg 1.4.5's `borg extract` writes into the **current working
directory**; it does not accept `--destination` (that flag belongs
to `borg create`'s `tar` filter, not to `borg extract`). To restore
into a target directory, `cd` into it first.

```bash
# List all archives.
borg list ssh://borg@<host>:22/repository/macbook

# List the contents of a specific archive.
borg list ssh://borg@<host>:22/repository/macbook::macbook-2026-07-18T03:00:00

# Extract an entire archive. Always `cd` into the target
# directory first; extraction writes to the current directory.
mkdir -p ./restore
(
  cd ./restore
  borg extract \
    ssh://borg@<host>:22/repository/macbook::macbook-2026-07-18T03:00:00
)

# Extract only a sub-path from the archive. Borg's path arguments
# are interpreted relative to the archive root, not the cwd.
mkdir -p ./restore
(
  cd ./restore
  borg extract \
    ssh://borg@<host>:22/repository/macbook::macbook-2026-07-18T03:00:00 \
    home/user/Documents
)

# Mount the repository as a FUSE filesystem (read-only).
# Requires llfuse in the client environment.
borg mount \
  ssh://borg@<host>:22/repository/macbook \
  /mnt/borg-macbook
# ... read files ...
borg umount /mnt/borg-macbook
```

## Operational warnings (read these)

* **Ceph RBD is not a backup.** It is replicated block storage. A
  cluster-wide failure, an accidental `kubectl delete pvc`, or a
  compromised host still loses the repository. Configure an
  offsite/independent second copy.
* **Do not put Borg atop S3 FUSE layers** (s3fs, GeeseFS, rclone
  mount) to "gain object storage". Those layers can corrupt Borg's
  segment semantics. Borg 1.4.5 has **no** native SFTP / S3 / rclone
  repository backends; those are Borg 2 / borgstore features. This
  chart's qualified server architecture is:

  ```text
  client Borg 1.4
      |
      | ssh://
      v
  borg serve
      |
      v
  normal filesystem / PVC (RWO)
  ```

  The remote repository URL the client uses is therefore
  `ssh://borg@<host>:22/repository/<repo>` only. The chart's
  forced command restricts the server to exactly that path; if you
  somehow need a different transport, that is a Borg 2 / borgstore
  project, not this chart.
* **Host key rotation is a client-trust event.** If you rotate the
  server's host key, every client will see a `REMOTE HOST
  IDENTIFICATION HAS CHANGED` warning. Communicate the rotation in
  advance or use `ssh-keygen -R` deliberately.
* **Append-only is not ransomware-immunity.** Borg 1.4.5's
  `--append-only` constrains segment rewrites but still allows
  `borg delete` and `borg prune`. It is defense in depth, not a
  security boundary.
* **`borg serve` may hold a repository lock** after a broken SSH
  connection until sshd notices the disconnect. The chart tunes
  `ClientAliveInterval` and `ClientAliveCountMax` to mitigate this.
  Configure your client with `ServerAliveInterval` /
  `ServerAliveCountMax` too:

  ```text
  Host backupserver
    ServerAliveInterval 10
    ServerAliveCountMax 30
  ```

* **The repository PVC is retained on `helm uninstall`.** Remove it
  manually only after verifying no client still needs the data.

## Out of scope (follow-up ACTs)

* Borgmatic configuration for the Mac.
* Flux/ArgoCD wiring (`HelmRelease` + `Kustomization`).
* Live Ceph-RBD qualification.
* End-to-end Borg `init`/`create`/`list`/`extract` test.
* Monitoring/backup-success telemetry.
* Independent offsite repository copy.
