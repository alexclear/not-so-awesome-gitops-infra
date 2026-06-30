# GitHub Actions Self-Hosted Runners

## Overview

This repository deploys [GitHub Actions Runner Controller (ARC)](https://github.com/actions/actions-runner-controller) to host self-hosted runners on the Kubernetes cluster.

ARC consists of two components:
1. **Controller** (`gha-runner-scale-set-controller`) - manages runner scale sets
2. **Runner Scale Set** (`gha-runner-scale-set`) - manages runner pods

Charts are sourced from GHCR using Flux `HelmRepository` with `type: oci` at `oci://ghcr.io/actions/actions-runner-controller-charts`.

## Runner Scale Set Configuration

### Generic Runner (`spbnix-k8s`)

| Parameter | Value |
|-----------|-------|
| Name | `spbnix-k8s` |
| Namespace | `github-actions-runner` |
| Target | `https://github.com/s1onique/k9b` |
| minRunners | 0 |
| maxRunners | 2 |
| Runner Group | Default |
| Container Mode | None (no DinD) |
| Persistent Tool Cache | Enabled (`/home/runner/_work/_tool`) |

### Docker-Capable Runner (`spbnix-k8s-docker`)

| Parameter | Value |
|-----------|-------|
| Name | `spbnix-k8s-docker` |
| Namespace | `github-actions-runner` |
| Target | `https://github.com/s1onique/k9b` |
| minRunners | 0 |
| maxRunners | 2 |
| Runner Group | Default |
| Container Mode | DinD (Docker-in-Docker) |
| Persistent Tool Cache | Enabled (`/home/runner/_work/_tool`) |
| Resources | CPU: 2 cores, Memory: 4Gi |

## Persistent Tool Cache Configuration

Both runner scale sets include a **persistent tool cache** mounted at `/home/runner/_work/_tool`. This allows tools like `actions/setup-python` and `actions/setup-node` to cache their tool installations across ephemeral runner pod restarts.

**Environment Variables (both scale sets):**

| Variable | Value | Purpose |
|----------|-------|---------|
| `RUNNER_TOOL_CACHE` | `/home/runner/_work/_tool` | Path for runner tool cache (used by setup actions) |
| `AGENT_TOOLSDIRECTORY` | `/home/runner/_work/_tool` | Alternative path for tools (used by some actions) |

**Benefits:**
- **Faster CI runs**: Python, Node, and other tools are pre-cached and don't need re-downloading
- **Reduced network traffic**: Tools are stored locally instead of fetched from the internet
- **Cost savings**: Less bandwidth consumption for tool downloads
- **Shared cache**: Both scale sets share the same PVC, so tools cached on one runner are available to the other

**What is cached:**
- Python versions (via `actions/setup-python`)
- Node.js versions (via `actions/setup-node`)
- Other setup-action tool caches (Go, PyPy, etc.)

**What is NOT cached:**
- GitHub action repository downloads (handled by GitHub's built-in caching)
- Docker layer cache (handled by Harbor-backed BuildKit registry cache)

**⚠️ Important: Docker Layer Cache vs. Tool Cache**

The persistent tool cache caches **setup-action tools** (Python, Node, etc.), NOT Docker image layers.

For Docker image builds, the runner uses:
- **DinD (Docker-in-Docker)**: The `spbnix-k8s-docker` runner runs a Docker daemon sidecar
- **Harbor-backed BuildKit registry cache**: Docker layer caching is configured via Harbor's registry cache

The Harbor CA certificate is mounted into the DinD container to enable TLS trust with the Harbor registry.

**Verification in Workflow:**

```yaml
- name: Verify tool cache
  run: |
    echo "RUNNER_TOOL_CACHE=$RUNNER_TOOL_CACHE"
    echo "AGENT_TOOLSDIRECTORY=$AGENT_TOOLSDIRECTORY"
    ls -la $RUNNER_TOOL_CACHE
```

**Available Cache Keys:**

You can use `${{ runner.tool_cache }}` in workflows to reference the tool cache path:

```yaml
- uses: actions/setup-python@v5
  with:
    python-version: '3.13'
    cache: 'pip'
    cache-dependency-path: '**/requirements.txt'
```

**⚠️ Important: Storage Class**

The tool cache PVC uses the **ceph-filesystem** storage class which provides ReadWriteMany (RWX) access mode. This is required because `maxRunners` is set to 2, allowing multiple runner pods to simultaneously access the persistent tool cache.

**Rollback:**

To remove the tool cache persistence:

For `spbnix-k8s`:
1. Remove the `template.spec` section from `infrastructure/github-actions-runner/runner-scale-set-helm-release.yaml`

For `spbnix-k8s-docker`:
1. Remove the tool cache volume mount from the runner container
2. Remove the `RUNNER_TOOL_CACHE` and `AGENT_TOOLSDIRECTORY` environment variables from the runner container
3. Remove the `runner-tool-cache` volume from the volumes section
4. Optionally remove `runner-tool-cache-pvc.yaml` from `infrastructure/github-actions-runner/kustomization.yaml`

Flux will reconcile and remove the PVC (after runner pods are terminated).

## Usage in Workflows

### Generic Jobs

To use the generic runners in GitHub Actions workflows, add the following to your workflow YAML:

```yaml
jobs:
  build:
    runs-on: spbnix-k8s
    steps:
      - uses: actions/checkout@v4
      # ... your steps
```

### Docker/Image Build Jobs

For Docker image builds, use the dedicated Docker-capable runner:

```yaml
jobs:
  build-image:
    runs-on: spbnix-k8s-docker
    steps:
      - uses: actions/checkout@v4
      - name: Docker preflight
        run: |
          set -eux
          which docker
          docker version
          docker info
          docker buildx version
          ls -l /var/run/docker.sock
      - name: Set up QEMU
        uses: docker/setup-qemu-action@v3
      - name: Set up Docker Buildx
        uses: docker/setup-buildx-action@v3
      - name: Build and push
        uses: docker/build-push-action@v5
        with:
          push: true
          tags: ghcr.io/s1onique/k9b:${{ github.sha }}
```

## Security Warnings

### ⚠️ Self-Hosted Runner Security

Self-hosted runners execute workflow code **inside personal infrastructure**. This carries significant security implications:

- **NEVER** run untrusted public pull-request workflows on these runners
- Public PRs from forks can contain malicious code that executes on your infrastructure
- The runner has access to runner pod resources and potentially cluster credentials

### Recommended Workflow Usage

| Workflow Type | Runner |
|---------------|--------|
| Public PR verification | GitHub-hosted runners only |
| Trusted branch/tag CI | `spbnix-k8s` ✓ |
| Trusted branch/tag publishing | `spbnix-k8s` ✓ |
| Docker image builds | `spbnix-k8s-docker` ✓ |
| External contributions | GitHub-hosted runners only |

### Container Security

#### Generic Runner (`spbnix-k8s`)
- **No** Docker-in-Docker (DinD) container mode is configured
- **No** host Docker socket mounted
- **No** privileged container mode
- Runners are suitable for most container-based actions without privileged access

#### Docker-Capable Runner (`spbnix-k8s-docker`)
- **DinD** container mode enabled via ARC-managed sidecar container
- Uses ARC-managed sidecar container for Docker daemon
- **No** host Docker socket mounted
- **No** hostPath Docker socket
- DinD capability is isolated to this runner scale set only
- Suitable for Docker image builds, multi-arch builds with QEMU, etc.

## Required Secret Configuration

### Vault Secret Path

Create a secret in Vault at:

```
secret/github-actions-runner
```

Required keys:

| Key | Description |
|-----|-------------|
| `github_token` | GitHub PAT or app installation token with `repo` scope |

Example Vault CLI commands:

```bash
# Create the secret (replace <github-token> with your actual token)
vault kv put secret/github-actions-runner github_token='<github-token>'
```

## Operational Commands

### Check HelmRelease Status

```bash
flux get helmreleases -n flux-system
```

### Check All Runner Resources

```bash
kubectl get all -n github-actions-runner
kubectl get pods -n github-actions-runner
kubectl get secret -n github-actions-runner
kubectl get externalsecret -n github-actions-runner
```

### Check Tool Cache PVC

```bash
kubectl get pvc -n github-actions-runner
kubectl describe pvc gha-runner-tool-cache -n github-actions-runner
```

### Check Controller Logs

```bash
kubectl logs -n github-actions-runner -l app.kubernetes.io/name=gha-runner-scale-set-controller
```

### Force Runner Pod Restart

To pick up configuration changes (tool cache mount):

```bash
# Generic runner
kubectl delete pod -n github-actions-runner -l actions.github.com/scale-set-name=spbnix-k8s

# Docker runner
kubectl delete pod -n github-actions-runner -l actions.github.com/scale-set-name=spbnix-k8s-docker
```

### Manual Runner Scaling

The runner scale set uses `minRunners` and `maxRunners` for sizing. To adjust:

```bash
kubectl patch hr spbnix-k8s-runner-scale-set -n flux-system \
  --type=merge \
  -p '{"spec":{"values":{"minRunners": 1, "maxRunners": 4}}}'
```

## Troubleshooting

### Runner Not Registering

1. Check controller logs: `kubectl logs -n github-actions-runner -l app=gha-runner-scale-set-controller`
2. Verify ExternalSecret synced: `kubectl get externalsecret -n github-actions-runner`
3. Check Vault connectivity from cluster
4. Verify GitHub token validity and permissions

### HelmRelease Stuck

```bash
flux reconcile hr spbnix-k8s-runner-scale-set -n flux-system --with-source
flux reconcile hr spbnix-k8s-docker-runner-scale-set -n flux-system --with-source
flux reconcile hr actions-runner-controller -n flux-system --with-source
```

### Tool Cache Not Working

1. Verify PVC exists and is bound:
   ```bash
   kubectl get pvc gha-runner-tool-cache -n github-actions-runner
   ```
2. Check runner has the tool cache mount:
   ```bash
   kubectl describe pod -n github-actions-runner -l actions.github.com/scale-set-name=spbnix-k8s
   ```
3. Check environment variables in runner:
   ```bash
   kubectl exec -n github-actions-runner <runner-pod-name> -- printenv | grep -E "(RUNNER_TOOL_CACHE|AGENT_TOOLSDIRECTORY)"
   ```

## Future Enhancements

Potential follow-up work:
- Image-building strategy with rootless BuildKit or Kaniko
- DinD runner variant for specific workflows (with appropriate security controls)
- Per-repository runner scale sets
