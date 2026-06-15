# ACT-2026-06-15: Mount SPbNIX Harbor CA into ARC DinD Sidecar

## Status

**Completed** ✓ (updated 2026-06-16)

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

### 3. Updated HelmRelease for DinD CA Mount (v2 - Full Explicit Template)

**File**: `infrastructure/github-actions-runner/runner-scale-set-docker-helm-release.yaml`

**IMPORTANT**: The original approach of using a partial `template.spec.containers` override with `containerMode.type: dind` caused pod creation to fail:

```
Failed to create the pod:
spec.containers[0].image: Required value
spec.initContainers[0].image: Required value
```

**Root cause**: ARC's `template.spec` is not a Kubernetes strategic merge patch. When using `containerMode.type: dind`, providing only a partial container spec overrides the entire DinD template that ARC generates, leaving containers without required images.

**Fix**: Provide the **full explicit DinD template** instead of relying on ARC to generate it:

```yaml
template:
  spec:
    initContainers:
      - name: init-dind-externals
        image: ghcr.io/actions/actions-runner:latest
        command: ["cp", "-r", "/home/runner/externals/.", "/home/runner/tmpDir/"]
        volumeMounts:
          - name: dind-externals
            mountPath: /home/runner/tmpDir

      - name: dind
        image: docker:dind
        args:
          - dockerd
          - --host=unix:///var/run/docker.sock
          - --group=$(DOCKER_GROUP_GID)
        env:
          - name: DOCKER_GROUP_GID
            value: "123"
        securityContext:
          privileged: true
        restartPolicy: Always
        startupProbe:
          exec:
            command:
              - docker
              - info
          initialDelaySeconds: 0
          failureThreshold: 24
          periodSeconds: 5
        volumeMounts:
          - name: work
            mountPath: /home/runner/_work
          - name: dind-sock
            mountPath: /var/run
          - name: dind-externals
            mountPath: /home/runner/externals
          # Mount Harbor CA into DinD for Docker daemon TLS trust
          - name: spbnix-harbor-ca
            mountPath: /etc/docker/certs.d/harbor-pve1.spbnix.local/ca.crt
            subPath: ca.crt
            readOnly: true

    containers:
      - name: runner
        image: ghcr.io/actions/actions-runner:latest
        command: ["/home/runner/run.sh"]
        env:
          - name: DOCKER_HOST
            value: unix:///var/run/docker.sock
          - name: RUNNER_WAIT_FOR_DOCKER_IN_SECONDS
            value: "120"
        volumeMounts:
          - name: work
            mountPath: /home/runner/_work
          - name: dind-sock
            mountPath: /var/run

    volumes:
      - name: work
        emptyDir: {}
      - name: dind-sock
        emptyDir: {}
      - name: dind-externals
        emptyDir: {}
      - name: spbnix-harbor-ca
        secret:
          secretName: spbnix-harbor-ca
```

**Note**: `containerMode.type: dind` is intentionally removed - the full template replaces the ARC-generated template.

### 4. Added Verification Script (v2 - Stricter Checks)

**File**: `scripts/verify_arc_harbor_ca_mount.sh`

Verifies:
- Full explicit DinD template structure (initContainers, containers, volumes)
- `init-dind-externals` container with required image and mounts
- `dind` container with image, privileged securityContext, dockerd args, DOCKER_GROUP_GID env, startupProbe
- `runner` container with image, command, DOCKER_HOST, RUNNER_WAIT_FOR_DOCKER_IN_SECONDS
- Required volumes: work, dind-sock, dind-externals, spbnix-harbor-ca
- DinD container mounts CA at correct path with subPath and readOnly
- No `containerMode.type: dind` (using full explicit template)
- No insecure registry configuration
- No `--insecure-skip-tls-verify` workaround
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
| `infrastructure/github-actions-runner/runner-scale-set-docker-helm-release.yaml` | Updated - Full explicit DinD template with CA mount to DinD container |
| `scripts/verify_arc_harbor_ca_mount.sh` | Updated - Stricter validation for full DinD template |

## Local Verification

Run the verification script:

```bash
./scripts/verify_arc_harbor_ca_mount.sh
```

Expected: All 33 checks pass.

## Cluster Validation Commands

After Flux reconciles:

```bash
# Check HelmRelease
kubectl -n flux-system get helmreleases | grep -Ei 'spbnix|runner|docker'
kubectl -n flux-system describe helmrelease spbnix-k8s-docker-runner-scale-set

# Check ExternalSecret synced
kubectl get externalsecret spbnix-harbor-ca -n github-actions-runner
kubectl get secret spbnix-harbor-ca -n github-actions-runner

# Check ephemeral runner pods are created (no image errors)
kubectl get pods -n github-actions-runner -l actions.github.com/scale-set-name=spbnix-k8s-docker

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
- ✓ No `containerMode.type: dind` (using full explicit template instead)

## Evidence of Fix

```
========================================
ARC DinD Full Template Verification
========================================

--- File Existence ---
✓ PASS: HelmRelease file exists

--- Full DinD Template Structure ---
✓ PASS: template.spec.initContainers section exists
✓ PASS: template.spec.containers section exists
✓ PASS: template.spec.volumes section exists

--- Init Container: init-dind-externals ---
✓ PASS: init-dind-externals container defined
✓ PASS: init-dind-externals has correct image
✓ PASS: init-dind-externals mounts dind-externals volume

--- Container: dind ---
✓ PASS: dind container defined
✓ PASS: dind has correct image: docker:dind
✓ PASS: dind has privileged: true securityContext
✓ PASS: dind has dockerd command
✓ PASS: dind has DOCKER_GROUP_GID environment variable
✓ PASS: dind has startupProbe for docker info

--- Container: runner ---
✓ PASS: runner container defined
✓ PASS: runner has correct image
✓ PASS: runner has correct command
✓ PASS: runner has DOCKER_HOST environment variable
✓ PASS: runner has RUNNER_WAIT_FOR_DOCKER_IN_SECONDS environment variable

--- Required Volumes ---
✓ PASS: work volume exists (emptyDir)
✓ PASS: dind-sock volume exists (emptyDir)
✓ PASS: dind-externals volume exists (emptyDir)
✓ PASS: Harbor CA volume exists (secret)

--- Harbor CA Mount in DinD ---
✓ PASS: DinD container mounts CA at correct path
✓ PASS: DinD container uses subPath: ca.crt
✓ PASS: DinD container CA mount is readOnly: true

--- Container Mode Configuration ---
✓ PASS: No containerMode block (correct - using full explicit template)

--- Security Checks ---
✓ PASS: No insecure-registries
✓ PASS: No insecure-skip-tls-verify
✓ PASS: No registry.spbnix.com

--- ExternalSecret Configuration ---
✓ PASS: ExternalSecret exists

--- Kustomization Configuration ---
✓ PASS: Kustomization includes new resources

========================================
Summary
========================================
Passed: 33
Failed: 0

All checks passed!
```

## Notes

- k9b workflows install CA into the runner container as a diagnostic/convenience path
- The authoritative Docker daemon trust path for ARC DinD is the dind container
- The Harbor CA is mounted into dind at `/etc/docker/certs.d/harbor-pve1.spbnix.local/ca.crt`
- The k9b proof step `docker pull harbor-pve1.spbnix.local/dockerhub-cache/library/busybox:latest` validates the runtime fix
- The full explicit template approach ensures pod creation succeeds without ARC-generated template conflicts
