# borg-server chart runtime qualification

End-to-end runtime tests that exercise the actual Borg 1.4.5 binary
and OpenSSH server, simulating the chart's Pod contract as closely
as the local environment allows.

## What this proves

* `borg 1.4.5` binary executes the Borg `serve` semantics correctly.
  The URL the test constructs is the **Borg 1.4.5 absolute-path
  form** (`ssh://user@host:port/absolute/path`), which matches
  exactly the `--restrict-to-repository /repository/<repo>` path
  the chart's forced command enforces. The README and NOTES.txt
  use this same absolute form; the relative form
  `ssh://user@host:port/./relative/path` is intentionally NOT
  used because Borg interprets it as relative to the remote
  cwd and the server's restriction is absolute. See
  <https://borgbackup.readthedocs.io/en/1.4.5/usage/general.html>.
* The chart's exact forced-command line is honored by sshd and
  the client cannot escape it (the OpenSSH `restrict` directive
  applies).
* `borg init` works against the assigned repository.
* `borg init` is rejected against a sibling repository (the
  `--restrict-to-repository` flag confines `borg serve`).
* The generated `authorized_keys` exactly matches the rendered
  template from the chart.
* `HOST_NON_ROOT_RUNTIME=PROVEN`: the test process itself runs
  as the current host user, not as root. This is **not** the
  same as proving the chart's container runs as UID 1000; see
  "What this does NOT prove" below.

## What this does NOT prove

* **`NON_ROOT_CONTAINER_RUNTIME`**: this harness does **not**
  run the chart's actual built container image, does **not**
  enter UID 1000, and does **not** exercise the chart's
  `podSecurityContext` (`runAsUser: 1000`, `runAsGroup: 1000`,
  `fsGroup: 1000`, `seccompProfile: RuntimeDefault`) or
  `containerSecurityContext` (`readOnlyRootFilesystem: true`,
  `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`).
  The fact that the host user is not root is a host property,
  not a chart contract proof. This marker is `NOT_PROVEN` and
  must be closed by a real container-runtime test that exec's
  the actual image as UID 1000 with the chart's full mount
  layout. The podman-based test in the previous ACT closure
  was retracted because the podman machine on this host is
  currently broken (`krunkit` abort trap); see
  `infrastructure/borg-server/image/Dockerfile` for the
  container image contract.
* **Kubernetes Secret volume permission semantics.** This script
  uses a host directory; the `fsGroup` ownership/permission
  translation that Kubernetes applies to `secret.volumeMounts`
  cannot be reproduced exactly without a real cluster. That
  contract is marked `KUBERNETES_SECRET_PERMISSION_RUNTIME=NOT_PROVEN`.
* **Pod-level readOnlyRootFilesystem + emptyDir layout.** This
  script uses a flat filesystem; the chart's `readOnlyRootFilesystem:
  true` with explicit `emptyDir` mounts is verified by the chart
  manifests, not here.
* **Linux capability/syscalls filtering.** The chart's
  `capabilities.drop: [ALL]` and `seccompProfile: RuntimeDefault`
  are rendered into the manifest but not exercised here.

These Kubernetes-specific behaviors require either a real
Kubernetes cluster (e.g. `kind`) or a container runtime
faithfully simulating Secret-volume `fsGroup` semantics. If
neither is available, the verdict is split as documented in
ACT-BORG-SERVER-HELM-CHART01-CORRECTION02.

## Running

```bash
charts/borg-server/tests/runtime/run-runtime-tests.sh
```

The script:

1. Generates Ed25519 host and client keypairs in a temp dir.
2. Renders the chart against the `minimal` fixture and extracts
   the `authorized_keys` Secret data.
3. Sets up a local `sshd` listening on a non-privileged port
   with the chart-rendered `sshd_config` and the rendered
   `authorized_keys`.
4. Probes the running `sshd` with the client key over the
   loopback SSH transport.
5. Runs the local `borg 1.4.5` binary against the
   constrained repository and a sibling repository, verifying
   that the forced command confines access.

The script requires:
* `borg 1.4.x` on PATH (installable via `brew install borgbackup`)
* OpenSSH `sshd` (present on macOS by default at `/usr/sbin/sshd`)
* `helm` and `python3` (for YAML extraction)
