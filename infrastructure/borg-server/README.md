# borg-server (infrastructure)

This directory holds the runtime image recipe and rollout scaffolding for
the `borg-server` Helm chart in `../../charts/borg-server/`.

It is intentionally **minimal**. Per the chart's own out-of-scope list,
this directory does **not** create a Flux `HelmRelease`, a Namespace
deployment, or any secret manifests. Those are deliberate follow-up
ACTs and depend on operator-supplied SSH host key material.

## Layout

```text
infrastructure/borg-server/
  README.md           this file
  namespace.yaml      Namespace "backup" (advisory; not required by the chart)
  image/
    Dockerfile        Internal image recipe (borgbackup 1.4.5 + openssh-server)
```

## Building the image

```bash
# From this directory.
podman build \
  --build-arg BORG_VERSION=1.4.5 \
  -t registry.spbnix.com/infra/borg-server:1.4.5-1 \
  -f image/Dockerfile image/

podman push registry.spbnix.com/infra/borg-server:1.4.5-1
```

The image contract the chart depends on is documented inline in
`image/Dockerfile` and in `../../charts/borg-server/README.md`.

## Why a local image and not a community one

Borg upstream does not ship an official container image suitable as an
`sshd + borg serve` server
([borgbackup#4364](https://github.com/borgbackup/borg/issues/4364)).
The repository's house style for this kind of small service image is
"internally built, pinned, pushed to Harbor, documented inline" — see
`../pypi-cache/image/Dockerfile` for the precedent.

## What's NOT in this directory (and why)

* **HelmRelease**: requires a concrete image tag, the host-key Secret
  name, and the storage class to use. These are operator decisions
  and belong in a follow-up ACT.
* **Secrets**: SSH host private keys MUST NOT live in Git. Generate
  them on a trusted workstation and use Vault + External Secrets
  (or SealedSecrets for bootstrap) per
  `../../docs/doctrine/secrets-and-identity.md`.
* **A `Kustomization`**: the directory is too small to warrant one.
  Once the HelmRelease is added, follow the pattern in
  `../github-actions-runner/kustomization.yaml`.

## Operator rollout checklist (out of scope for this ACT)

1. Build and push the image.
2. Generate an **Ed25519** SSH host key (the chart's default
   `sshd_config` is Ed25519-only) and create the Secret
   `borg-host-keys` in the `backup` namespace with key
   `ssh_host_ed25519_key`. An `ssh_host_rsa_key` is OPTIONAL — only
   add it if you must support very old clients, and only after
   overlaying the chart's `sshd_config` ConfigMap to advertise the
   RSA HostKey. By default the chart silently ignores any RSA key
   present in the Secret.
3. Decide on the `persistence.storageClass` (intended: `ceph-block-3`).
4. Decide on `service.type` (intended: `ClusterIP` behind a MetalLB
   `LoadBalancer` for external reachability).
5. For each client, generate an SSH keypair and add the public key
   under `clients.<name>.publicKey` in the values.
6. Add the Flux `HelmRelease` referencing `charts/borg-server/borg-server`.
7. `flux reconcile kustomization infra` and watch the HelmRelease.
