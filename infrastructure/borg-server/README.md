# borg-server (infrastructure)

This directory holds the runtime image recipe and the Flux rollout for
the `borg-server` Helm chart in `../../charts/borg-server/`.

The Flux `Kustomization` `infra` (defined in
`../../clusters/k3s-local/infra-kustomization.yaml`) walks
`./infrastructure` recursively and reconciles every Kubernetes
manifest it finds there. We deliberately rely on Flux's
auto-generated `kustomization.yaml` for this directory (see also
`../github-actions-runner/`, `../pypi-cache/`, `../rook-ceph/` —
all of which carry manifests without their own `kustomization.yaml`).
Adding a hand-written `kustomization.yaml` here later is harmless.

## Layout

```text
infrastructure/borg-server/
  README.md           this file
  namespace.yaml      Namespace "backup" (the chart's target namespace)
  helm-release.yaml   Flux HelmRelease for charts/borg-server
  image/
    Dockerfile        Internal image recipe (borgbackup 1.4.5 + openssh-server)
```

## What the Flux HelmRelease does

`helm-release.yaml` instructs Flux to install the chart from

```text
./charts/borg-server
```

of this very same GitRepository (the chart is *not* packaged or
pushed to a Helm/OCI registry). The relevant settings are:

```text
chart.spec.chart:                ./charts/borg-server
chart.spec.sourceRef.kind:       GitRepository
chart.spec.sourceRef.name:       infra-repo
chart.spec.sourceRef.namespace:  flux-system
chart.spec.reconcileStrategy:    Revision
```

`reconcileStrategy: Revision` is intentional. Flux documents that,
when a chart is sourced from a GitRepository, edits to that chart in
Git *do not* generate a new `HelmChart` artifact unless `Chart.yaml`
`version` is also bumped — unless `reconcileStrategy: Revision` is
set. We want every Git edit to drive a new reconcile.

## Building and pushing the image

```bash
# From this directory.
podman build \
  --build-arg BORG_VERSION=1.4.5 \
  -t registry.spbnix.com/infra/borg-server:1.4.5-1 \
  -f image/Dockerfile image/

podman push registry.spbnix.com/infra/borg-server:1.4.5-1
```

The HelmRelease pins to both **tag `1.4.5-1`** and **digest
`sha256:751cdf2ffd303a6cd5f14062e9e8ad2671a9215783d6131109305a62575d6190`**
(of the OCI image manifest). The tag is retained for human-readable
provenance; the digest is the authoritative runtime identity — a
future `podman push` overwriting the same tag cannot change what the
cluster runs. Re-discover the digest with:

```bash
TOKEN=$(curl -fsS --user 'robot$infra+github:<password>' \
  'https://registry.spbnix.com/service/token?service=harbor-registry&scope=repository:infra/borg-server:pull' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')
curl -sSI -H "Authorization: Bearer $TOKEN" \
  -H 'Accept: application/vnd.oci.image.manifest.v1+json' \
  https://registry.spbnix.com/v2/infra/borg-server/manifests/1.4.5-1 \
  | grep -i docker-content-digest
```

The image contract the chart depends on is documented inline in
`image/Dockerfile` and in `../../charts/borg-server/README.md`.

## Why a local image and not a community one

Borg upstream does not ship an official container image suitable as
an `sshd + borg serve` server
([borgbackup#4364](https://github.com/borgbackup/borg/issues/4364)).
The repository's house style for this kind of small service image is
"internally built, pinned, pushed to Harbor, documented inline" —
see `../pypi-cache/image/Dockerfile` for the precedent.

## Operator rollout checklist

The cluster already runs Flux (root Kustomization `flux-system` from
`clusters/k3s-local/`). Steps 1–3 are operator-owned because they
involve secrets/material that must NOT live in Git.

1. **Build and push the image** (commands above).
2. **Generate the SSH host key** on a trusted workstation. The
   chart's default `sshd_config` is Ed25519-only; an RSA key is
   optional.

   ```bash
   ssh-keygen -t ed25519 -N '' \
     -f ssh_host_ed25519_key -C 'borg-server@backup'
   ```

3. **Create the Secret out of band**:

   ```bash
   kubectl create secret generic borg-host-keys \
     --namespace=backup \
     --from-file=ssh_host_ed25519_key=./ssh_host_ed25519_key
   ```

   The Secret data is NOT committed — only its name is referenced
   from the HelmRelease. This is the pattern documented in
   `../../charts/borg-server/README.md` and matches the spirit of
   `../../docs/doctrine/secrets-and-identity.md`. SOPS, sealed-secrets,
   or ExternalSecret can replace this manual `kubectl create secret`
   once the cluster has those primitives bootstrapped.

4. **Add the SSH client public key** for each operator workstation
   to `helm-release.yaml`. The placeholder `macbook` entry shows
   the expected schema.

5. **Tighten the NetworkPolicy ingress** as appropriate. The default
   in `helm-release.yaml` is `fromCIDRs: [192.168.99.0/24,
   192.168.50.0/24]` (operator's home subnet + cluster nodes). For
   a Mac backup service behind a residential uplink you almost
   certainly want to keep `192.168.99.0/24` and remove the cluster
   subnet if your live qualification confirms the CNI source for
   kubelet probes is already covered.

6. **Push the commit** (`git push`). Flux will:

   * notice the new commit on the `infra-repo` GitRepository;
   * trigger the `infra` Kustomization;
   * discover `helm-release.yaml` here;
   * build a `HelmChart` artifact from `./charts/borg-server`;
   * install/upgrade the HelmRelease `borg-server` into the
     `backup` namespace.

7. **Observe**:

   ```bash
   flux get sources git -A
   flux get kustomizations -A
   flux get helmreleases -A
   kubectl -n backup get pods,svc,pvc,statefulset
   ```

8. **Verify the host key fingerprint** of `192.168.50.246` (the
   borg-server VIP) before any `borg init`. This is critical because
   the host key is generated out-of-band and never seen by this
   repo. `ssh-keyscan` does not authenticate the host; you must
   compare its output against the fingerprint of the public key you
   actually used to generate the host private key.

   ```bash
   # Fetch the host's ed25519 public key over the network.
   # ssh-keyscan syntax is `[-p port] host`, NOT host:port.
   ssh-keyscan -p 22 -t ed25519 192.168.50.246 \
     > /tmp/borg-hostkey.scan

   # Print its SHA256 fingerprint.
   ssh-keygen -lf /tmp/borg-hostkey.scan
   ```

   Compare that fingerprint against the public key generated
   alongside the host private key you used to create the
   `borg-host-keys` Secret in step 3:

   ```bash
   ssh-keygen -lf ./ssh_host_ed25519_key.pub
   ```

   **Only if those two fingerprints match**, pin the key by
   appending the scan output to `~/.ssh/known_hosts`:

   ```bash
   cat /tmp/borg-hostkey.scan >> ~/.ssh/known_hosts
   ```

   If they do not match, do **not** proceed. The connection is
   either being MITM'd or the cluster returned a stale key from a
   previous deployment.

9. **First Borg init on the client**:

   ```bash
   # The Mac's client key must be at ~/.ssh/id_borg_macbook
   # (generated in step 4), with public key matched in
   # helm-release.yaml's `clients.macbook.publicKey`.

   export BORG_RSH='ssh -i ~/.ssh/id_borg_macbook \
     -o IdentitiesOnly=yes \
     -o StrictHostKeyChecking=yes \
     -o UserKnownHostsFile=~/.ssh/known_hosts'

   export BORG_PASSPHRASE='replace-with-strong-passphrase'

   borg init --encryption=repokey-blake2 \
     ssh://borg@192.168.50.246:22/repository/macbook
   ```

   We deliberately do NOT use `--rsh`, `--ssh-trust-orphans`, or any
   other option that bypasses explicit fingerprint verification.
   Borg's `BORG_RSH` is the canonical mechanism to delegate the
   `ssh` invocation.

10. **Smoke create + list**:

    ```bash
    echo hello > /tmp/borg-smoke && \
    borg create --stats --compression lz4 \
      ssh://borg@192.168.50.246:22/repository/macbook::smoke-$(date +%s) /tmp/borg-smoke && \
    borg list ssh://borg@192.168.50.246:22/repository/macbook
    ```

11. Once smoke is good, the Mac backup pipeline can begin.

## External service exposure

This cluster has MetalLB configured with VIPs `192.168.50.241-247`
(see `applications-raw/metallb/metallb-manifests/lb-pool.yaml` and
`.../l2adv.yaml`):

```text
192.168.50.241  ingress-nginx controller (also has a TCP 22 route
                to forgejo-ssh; that VIP cannot be reused for borg)
192.168.50.242  free
192.168.50.243  free
192.168.50.244  free
192.168.50.245  free
192.168.50.246  borg-server  (this HelmRelease's chosen VIP)
192.168.50.247  free
```

If this VIP is already taken when Flux installs the HelmRelease, edit
the `service.loadBalancerIP` field in `helm-release.yaml` and re-commit.

### Source-IP preservation contract

This HelmRelease sets `service.externalTrafficPolicy: Local`. With
MetalLB Layer2 in `Local` mode, kube-proxy preserves the original
client source IP, so the Borg Pod sees connections arriving from
`192.168.99.<host>` (the operator's real WAN egress) — never from
a SNATed node IP.

Consequences:

* The NetworkPolicy `fromCIDRs: [192.168.99.0/24, 192.168.50.0/24]`
  is **authoritative** for the operator's home subnet.
* `192.168.50.0/24` is **also retained temporarily** so kubelet
  healthchecks from cluster nodes are not blocked. The exact CNI
  source for probes should be determined by live qualification;
  the entry can likely be removed in a follow-up ACT.
* The combination `service.type: LoadBalancer` +
  `service.externalTrafficPolicy: Cluster` (the Kubernetes default)
  would silently break this contract by SNATing every connection,
  making the `192.168.99.0/24` ipBlock match the MetalLB leader's
  node address instead of the actual client.

## What we explicitly do NOT do

* No plaintext host private keys in Git (rule from
  `docs/doctrine/secrets-and-identity.md`).
* No SOPS/decryption config added to the root `infra-kustomization.yaml`
  — adding it requires the cluster to already trust the operator's
  decryption key, which it does not. The out-of-band `kubectl create
  secret` is the bridge.
* No `kustomization.yaml` is added to this directory; Flux's auto-
  generated kustomization picks up the three files we care about.
* No mutation of unrelated Flux resources.

## Known deployment-time blockers (operator action required)

This is a "best effort, please close the loop" subsection. None of
these are repo defects; they are operator-only reconciliations.

1. **`HOST_KEY_SECRET_MODE = OUT_OF_BAND_BOOTSTRAP`.** The
   `borg-host-keys` Secret is created manually with `kubectl create
   secret generic borg-host-keys --from-file=ssh_host_ed25519_key=...`
   against the cluster. The steady-state target is a `Vault`-backed
   `ExternalSecret` in `infra/borg-server/externalsecret.yaml`, plus
   matching `.spec.decryption` on the `infra` Kustomization. That
   migration is intentionally left out of this initial deployment to
   ship today; please open a follow-up ACT to add the ExternalSecret
   and wire `sops`-or-Vault decryption.

2. **`IMAGE_PUSH = PASS`.** The image
   `registry.spbnix.com/infra/borg-server:1.4.5-1` (manifest digest
   `sha256:751cdf2ffd303a6cd5f14062e9e8ad2671a9215783d6131109305a62575d6190`,
   config digest `sha256:78a0f147ad26a04e0c3d629288b94f314335e6f7605a0edd2872709114330360`)
   was pushed to Harbor during this ACT. The HelmRelease pins both
   `tag: "1.4.5-1"` and `digest: "sha256:751cdf..."` so a future
   `podman push` overwriting the same tag cannot change what the
   cluster runs.

   **Diagnostic note (history):** the previous failure cascade was
   three independent problems stacked on top of each other:

   (a) **Proxy routing.** Podman's VM sat on the libkrun NAT bridge
       (192.168.127.0/24) and tunneled `harbor-pve1.spbnix.local:443`
       through the host's `HTTPS_PROXY=192.168.229.65:3128`, which
       returned 503 because the proxy doesn't route RFC1918. Fixed
       by exporting `NO_PROXY=harbor-pve1.spbnix.local,...` in the
       podman VM (`/etc/environment.d/proxy.conf`).

   (b) **TLS trust.** The podman VM did not trust Harbor's
       `local-root-ca` cert. Fixed by exporting the cert from the
       macOS keychain to `/etc/pki/ca-trust/source/anchors/` and
       running `update-ca-trust`.

   (c) **OCI chunked-upload protocol semantics.** The first push
       attempts (skopeo, podman) used Bearer-token auth against the
       blob-upload endpoint; Harbor's registry backend returned
       `Www-Authenticate: Basic realm="harbor"` and rejected the
       Bearer. The push succeeded only with HTTP Basic auth, the
       full POST init → PATCH → PUT finalize flow, and crucially
       preserving the **`_state=<token>` query parameter** the
       server returned on each step (the PUT finalize URL must be
       `loc2&digest=<sha>` rather than `loc2?digest=<sha>`).

       See `/tmp/push.py` for the working one-shot uploader. Once
       the underlying Harbor proxy config is fixed to accept
       registry-issued Bearer tokens (or podman/skopeo gains proper
       OCI-dist-spec chunked support for Harbor's flavor), the
       `podman push` ergonomics return.

   These three were workstation-level environment corrections and
   push-protocol workarounds. None of them are repo defects and
   none are committed.
