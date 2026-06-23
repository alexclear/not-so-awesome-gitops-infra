# PyPI Cache Service

## Overview

A cluster-local PyPI caching service deployed using devpi-server. This provides:

- **Faster Python dependency downloads** for CI/CD builds and Docker image builds
- **Resilience to upstream PyPI network issues** - cached packages remain available
- **Reduced upstream bandwidth** - packages downloaded once, served many times
- **Package-aware caching** - understands PyPI package indexes (not just HTTP caching)

## Endpoints

### In-Cluster (preferred for builds)

```
http://pypi-cache.pypi-cache.svc.cluster.local/root/pypi/+simple/
```

### External Access (optional)

```
https://pypi-cache-pve1.spbnix.local/root/pypi/+simple/
```

## Usage

### pip Configuration

**In-cluster builds (GitHub Actions runners, Docker builds):**

```bash
export PIP_INDEX_URL=http://pypi-cache.pypi-cache.svc.cluster.local/root/pypi/+simple/
export PIP_DEFAULT_TIMEOUT=60
export PIP_DISABLE_PIP_VERSION_CHECK=1
# For HTTP (in-cluster), pip may need explicit trusted host
export PIP_TRUSTED_HOST=pypi-cache.pypi-cache.svc.cluster.local
```

Or in `pip.conf` / `~/.config/pip/pip.conf`:

```ini
[global]
index-url = http://pypi-cache.pypi-cache.svc.cluster.local/root/pypi/+simple/
timeout = 60
disable-pip-version-check = true
trusted-host = pypi-cache.pypi-cache.svc.cluster.local
```

**External access (HTTPS via local CA):**

For HTTPS endpoints using the local CA (`local-root-ca-issuer`), pip should verify certificates normally. The local CA should be trusted system-wide or via `pip --cert` if needed.

```ini
[global]
index-url = https://pypi-cache-pve1.spbnix.local/root/pypi/+simple/
timeout = 60
disable-pip-version-check = true
# trusted-host is NOT needed for HTTPS - certificates are verified normally
```

**Note on trusted-host:** This setting is an HTTP-only bypass for certificate verification. For in-cluster HTTP, it's required because Kubernetes internal DNS doesn't use TLS. For external HTTPS, rely on proper CA trust instead of disabling verification.

### Docker / Dockerfile Usage

**Build args (for Docker builds):**

```dockerfile
ARG PIP_INDEX_URL=http://pypi-cache.pypi-cache.svc.cluster.local/root/pypi/+simple/
ARG PIP_TRUSTED_HOST=pypi-cache.pypi-cache.svc.cluster.local
ENV PIP_INDEX_URL=${PIP_INDEX_URL}
ENV PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST}
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
ENV PIP_DEFAULT_TIMEOUT=60
```

**BuildKit / docker buildx:**

```bash
docker buildx build \
  --build-arg PIP_INDEX_URL=http://pypi-cache.pypi-cache.svc.cluster.local/root/pypi/+simple/ \
  --build-arg PIP_TRUSTED_HOST=pypi-cache.pypi-cache.svc.cluster.local \
  -t myimage:latest .
```

### GitHub Actions Workflows

**Workflow YAML:**

```yaml
jobs:
  build:
    runs-on: spbnix-k8s-docker
    env:
      PIP_INDEX_URL: http://pypi-cache.pypi-cache.svc.cluster.local/root/pypi/+simple/
      PIP_TRUSTED_HOST: pypi-cache.pypi-cache.svc.cluster.local
    steps:
      - uses: actions/checkout@v4
      - name: Install dependencies
        run: pip install -r requirements.txt
```

### uv Package Manager

```bash
uv pip install --index-url http://pypi-cache.pypi-cache.svc.cluster.local/root/pypi/+simple/ requests
```

## Cache Verification

### Manual Cache Hit Test

After initial package installation, verify subsequent installs hit the cache:

```bash
# Install a package (will cache)
pip install --index-url http://pypi-cache.pypi-cache.svc.cluster.local/root/pypi/+simple/ requests

# Check logs to verify cache hits
kubectl logs -n pypi-cache deploy/pypi-cache

# Or curl to verify
curl -s http://pypi-cache.pypi-cache.svc.cluster.local/root/pypi/+simple/requests/
```

### Test Pod

```bash
# Create a test pod
kubectl run -n pypi-cache test-pip --rm -it --image=python:3.12-slim --restart=Never -- \
  pip install --index-url http://pypi-cache.pypi-cache.svc.cluster.local/root/pypi/+simple/ requests

# Second run should be faster (cache hit)
kubectl run -n pypi-cache test-pip2 --rm -it --image=python:3.12-slim --restart=Never -- \
  pip install --index-url http://pypi-cache.pypi-cache.svc.cluster.local/root/pypi/+simple/ requests
```

## Service Status

```bash
# Check deployment status
kubectl get deploy -n pypi-cache
kubectl get pods -n pypi-cache

# Check service
kubectl get svc -n pypi-cache

# Check PVC (persistent storage)
kubectl get pvc -n pypi-cache

# Check ingress
kubectl get ingress -n pypi-cache

# View logs
kubectl logs -n pypi-cache -l app.kubernetes.io/name=pypi-cache --tail=100
```

## Cache Warm-up

To pre-populate the cache with common packages:

```bash
# Create a warm-up job
kubectl run -n pypi-cache cache-warmup --rm -it --image=python:3.12-slim --restart=Never -- \
  /bin/sh -c 'pip install --index-url http://pypi-cache.pypi-cache.svc.cluster.local/root/pypi/+simple/ \
    requests urllib3 certifi charset-normalizer idna socketpool'
```

## Rollback / Removal

### Standard removal (via Flux pruning)

The PyPI cache is managed by the existing `infra` Kustomization in `clusters/k3s-local/infra-kustomization.yaml`. This Kustomization points at `./infrastructure` with `prune: true`, which means removing files from Git will cause Flux to delete the corresponding resources.

**To remove:**
1. Delete or move `infrastructure/pypi-cache/` from Git
2. Commit and push the change
3. Flux will automatically prune (delete) all pypi-cache resources

```bash
git rm -r infrastructure/pypi-cache/
git commit -m "Remove pypi-cache"
git push
```

### Emergency manual removal

Only use if Flux reconciliation is unavailable:

```bash
kubectl delete -k infrastructure/pypi-cache/
# Or delete resources directly
kubectl delete ingress,svc,deploy,pvc -n pypi-cache --all
kubectl delete namespace pypi-cache
```

## Image Availability

The deployment uses `registry.spbnix.com/infra/devpi-server:6.11.0-py312` - an internally built image based on `python:3.12-slim` with pinned `devpi-server==6.11.0`.

**This is NOT the official Docker Hub image** (`devpi/devpi-server`) which is unavailable.

The image build recipe is located at: `infrastructure/pypi-cache/image/Dockerfile`

**Build and push the image:**
```bash
cd infrastructure/pypi-cache/image
podman build -t registry.spbnix.com/infra/devpi-server:6.11.0-py312 .
podman push registry.spbnix.com/infra/devpi-server:6.11.0-py312
```

**Verify image CLI shape (after cluster deployment):**
```bash
kubectl run -n pypi-cache devpi-image-proof --rm -it \
  --image=registry.spbnix.com/infra/devpi-server:6.11.0-py312 \
  --restart=Never --command -- \
  sh -c 'command -v devpi-server && command -v devpi-init && devpi-server --version'
```

**First-start initialization proof:**
```bash
# devpi-init is idempotent - safe to re-run on existing PVC
kubectl exec -n pypi-cache deploy/pypi-cache -- devpi-init --serverdir /devpi
```

## Implementation Details

| Component | Details |
|-----------|---------|
| Software | devpi-server 6.11.0 |
| Container Image | registry.spbnix.com/infra/devpi-server:6.11.0-py312 |
| Image Recipe | infrastructure/pypi-cache/image/Dockerfile |
| Namespace | pypi-cache |
| Storage | 20Gi PVC on ceph-block-3 |
| Replicas | 1 (RWO storage limitation) |
| Port | 3141 (container), 80 (service) |
| Resources | CPU: 50m-500m, Memory: 128Mi-512Mi |

## Known Limitations

- **Single replica only** - due to RWO storage, cannot scale horizontally
- **Read-only mirror** - this ACT does not implement private package publishing
- **No authentication** - cluster-local service, assumes trusted network
- **Upstream dependency** - cache populates on demand from pypi.org

## Troubleshooting

### Pod not starting

```bash
kubectl describe pod -n pypi-cache -l app.kubernetes.io/name=pypi-cache
kubectl logs -n pypi-cache -l app.kubernetes.io/name=pypi-cache
```

### Storage issues

```bash
kubectl describe pvc -n pypi-cache
# Check ceph-block-3 storage class availability
kubectl get storageclass ceph-block-3
```

### Cache not populating

```bash
# Check if devpi-server is responding
kubectl run -n pypi-cache curl-test --rm -it --image=curlimages/curl -- \
  curl -s http://pypi-cache:3141/

# Check mirror configuration
kubectl exec -n pypi-cache deploy/pypi-cache -- devpi getconfig
```

### Image pull issues

```bash
# Check image pull status
kubectl describe pod -n pypi-cache -l app.kubernetes.io/name=pypi-cache | grep -A5 "Events:"

# If image pull fails, verify the image exists:
# podman pull registry.spbnix.com/infra/devpi-server:6.11.0-py312
# podman push registry.spbnix.com/infra/devpi-server:6.11.0-py312
#
# Image recipe: infrastructure/pypi-cache/image/Dockerfile
```
