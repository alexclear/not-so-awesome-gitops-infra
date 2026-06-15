# ACT-2026-06-15: Mount SPbNIX Harbor CA into ARC DinD Sidecar

## Status

**Completed** ✓

## Context

k9b GitHub Actions workflows now use the internal Harbor hostname `harbor-pve1.spbnix.local` for:
- Image pulls: `harbor-pve1.spbnix.local/k9b/...`
- Cache operations: `harbor-pve1.spbnix.local/k9b/cache/...`
- DockerHub cache: `harbor-pve1.spbnix.local/dockerhub-cache/...`
- Helm OCI: `oci://harbor-pve1.spbnix.local/k9b`

The k9b workflow already installs the SPbNIX Harbor CA into the runner container at `/etc/docker/certs.d/harbor-pve1.spbnix.local/ca.crt`, but live ARC runs proved this was insufficient:

```
Runner-side Docker cert path:
-rw-r--r-- 1 root root 1789 ... /etc/docker/certs.d/harbor-pve1.spbnix.local/ca.crt

Docker daemon probe:
Error response from daemon: ... tls: failed to verify certificate: x509: certificate signed by unknown authority
```

**Conclusion**: The CA exists in the runner container, but the actual Docker daemon runs in the ARC DinD sidecar and does not see/trust the CA. The Docker daemon trust boundary is the DinD sidecar, not the runner container.

## Goal

Update the infra repo so the `spbnix-k8s-docker` ARC runner scale set mounts the SPbNIX Harbor CA into the **DinD sidecar** at Docker's registry trust path before `dockerd` starts:

```
/etc/docker/certs.d/harbor-pve1.spbnix.local/ca.crt
```

After this change, k9b's proof step must pass:

```bash
docker pull harbor-pve1.spbnix.local/dockerhub-cache/library/busybox:latest
```

## Changes Made

### 1. Created ExternalSecret for Harbor CA

**File**: `infrastructure/github-actions-runner/spbnix-harbor-ca.externalsecret.yaml`

```yaml
apiVersion: external-secrets.io/v1beta1
kind: ExternalSecret
metadata:
  name: spbnix-harbor-ca
  namespace: github-actions-runner
spec:
  refreshInterval: "15s"
  secretStoreRef:
    name: vault-backend
    kind: ClusterSecretStore
  target:
    name: spbnix-harbor-ca
  data:
    - secretKey: ca.crt
      remoteRef:
        key: spbnix-harbor-ca
        property: ca.crt
```

**Secret mechanism**: ExternalSecret (via Vault backend) - consistent with repo's existing pattern for GitOps-managed secrets.

### 2. Updated Kustomization

**File**: `infrastructure/github-actions-runner/kustomization.yaml`

Added `spbnix-harbor-ca.externalsecret.yaml` to resources list.

### 3. Updated HelmRelease for DinD CA Mount

**File**: `infrastructure/github-actions-runner/runner-scale-set-docker-helm-release.yaml`

Added template customization to mount the CA secret into the `dind` container:

```yaml
template:
  spec:
    containers:
      - name: dind
        volumeMounts:
          - name: spbnix-harbor-ca
            mountPath: /etc/docker/certs.d/harbor-pve1.spbnix.local/ca.crt
            subPath: ca.crt
            readOnly: true
    volumes:
      - name: spbnix-harbor-ca
        secret:
          secretName: spbnix-harbor-ca
```

### 4. Added Verification Script

**File**: `scripts/verify_arc_harbor_ca_mount.sh`

Verifies:
- Volume referencing `spbnix-harbor-ca` exists in HelmRelease
- DinD container mounts CA at correct path
- Mount uses `subPath: ca.crt`
- Mount is `readOnly: true`
- No insecure registry configuration introduced
- No `--insecure-skip-tls-verify` workaround introduced
- ExternalSecret exists and is correctly configured
- Kustomization includes new resources

## Prerequisites

Before Flux reconciles this change, the following must exist in Vault:

```bash
vault kv put secret/spbnix-harbor-ca ca.crt="<PEM-encoded CA certificate>"
```

The CA certificate should be the SPbNIX root CA that signs `harbor-pve1.spbnix.local`.

## Files Changed

| File | Change |
|------|--------|
| `infrastructure/github-actions-runner/spbnix-harbor-ca.externalsecret.yaml` | Created - ExternalSecret for Harbor CA |
| `infrastructure/github-actions-runner/kustomization.yaml` | Updated - Added ExternalSecret to resources |
| `infrastructure/github-actions-runner/runner-scale-set-docker-helm-release.yaml` | Updated - Added CA mount to DinD container |
| `scripts/verify_arc_harbor_ca_mount.sh` | Created - Verification script |

## Local Verification

Run the verification script:

```bash
./scripts/verify_arc_harbor_ca_mount.sh
```

Run targeted searches:

```bash
grep -RIn \
  'harbor-pve1.spbnix.local\|spbnix-harbor-ca\|/etc/docker/certs.d/harbor-pve1.spbnix.local/ca.crt\|insecure-registries\|insecure-skip-tls-verify' \
  infrastructure/github-actions-runner/
```

Expected: CA mount exists for dind, no insecure registry setting, no insecure TLS workaround.

## Cluster Validation Commands

After Flux reconciles:

```bash
# Check HelmRelease
kubectl -n flux-system get helmreleases | grep -Ei 'spbnix|runner|docker'
kubectl -n flux-system describe helmrelease spbnix-k8s-docker-runner-scale-set

# Check ExternalSecret synced
kubectl get externalsecret spbnix-harbor-ca -n github-actions-runner
kubectl get secret spbnix-harbor-ca -n github-actions-runner

# Force new runner pod
kubectl delete pod -n github-actions-runner \
  -l actions.github.com/scale-set-name=spbnix-k8s-docker

# Verify CA in dind container
POD="$(kubectl -n github-actions-runner get pod \
  -l actions.github.com/scale-set-name=spbnix-k8s-docker \
  -o jsonpath='{.items[0].metadata.name}')"

kubectl -n github-actions-runner exec "$POD" -c dind -- \
  ls -l /etc/docker/certs.d/harbor-pve1.spbnix.local/ca.crt

kubectl -n github-actions-runner exec "$POD" -c dind -- \
  sh -lc 'test -s /etc/docker/certs.d/harbor-pve1.spbnix.local/ca.crt'
```

## Runtime Acceptance Test

Rerun the k9b Harbor workflow or minimal failing proof:

```bash
docker pull harbor-pve1.spbnix.local/dockerhub-cache/library/busybox:latest
```

Full k9b Harbor path should pass:
- `docker login harbor-pve1.spbnix.local`
- QEMU binfmt pull via `harbor-pve1.spbnix.local/dockerhub-cache/tonistiigi/binfmt:latest`
- BuildKit pull via `harbor-pve1.spbnix.local/dockerhub-cache/moby/buildkit:buildx-stable-1`
- Buildx cache push to `harbor-pve1.spbnix.local/k9b/cache/...`
- Image push to `harbor-pve1.spbnix.local/k9b/...`
- Helm OCI push to `oci://harbor-pve1.spbnix.local/k9b`

## Non-Goals Preserved

- ✓ No k9b repository modification
- ✓ No `--insecure-skip-tls-verify` workaround
- ✓ No `insecure-registries` configuration
- ✓ No `registry.spbnix.com` split-DNS mapping
- ✓ No Harbor certificate changes
- ✓ Existing DinD setup preserved (privileged settings, work volumes, Docker socket, runner labels, etc.)
- ✓ No raw private key material committed (uses ExternalSecret/Vault)

## Evidence of Failure Before Fix

```
Runner-side /etc/docker/certs.d/harbor-pve1.spbnix.local/ca.crt exists,
but docker pull from harbor-pve1.spbnix.local still fails with unknown authority.
Therefore the Docker daemon trust boundary is the DinD sidecar, not the runner container.
```

## Notes

- k9b workflows install CA into the runner container as a diagnostic/convenience path
- The authoritative Docker daemon trust path for ARC DinD is the dind container
- The Harbor CA is mounted into dind at `/etc/docker/certs.d/harbor-pve1.spbnix.local/ca.crt`
- The k9b proof step `docker pull harbor-pve1.spbnix.local/dockerhub-cache/library/busybox:latest` validates the runtime fix
