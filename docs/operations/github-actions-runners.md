# GitHub Actions Self-Hosted Runners

## Overview

This repository deploys [GitHub Actions Runner Controller (ARC)](https://github.com/actions/actions-runner-controller) to host self-hosted runners on the Kubernetes cluster.

ARC consists of two components:
1. **Controller** (`gha-runner-scale-set-controller`) - manages runner scale sets
2. **Runner Scale Set** (`gha-runner-scale-set`) - manages runner pods

Charts are sourced from GHCR using Flux `HelmRepository` with `type: oci` at `oci://ghcr.io/actions/actions-runner-controller-charts`.

## Runner Scale Set Configuration

| Parameter | Value |
|-----------|-------|
| Name | `spbnix-k8s` |
| Namespace | `github-actions-runner` |
| Target | `https://github.com/alexclear` |
| minRunners | 0 |
| maxRunners | 2 |
| Runner Group | Default |
| Container Mode | None (no DinD) |

## Usage in Workflows

To use these runners in GitHub Actions workflows, add the following to your workflow YAML:

```yaml
jobs:
  publish:
    runs-on: spbnix-k8s
    steps:
      - uses: actions/checkout@v4
      # ... your steps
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
| External contributions | GitHub-hosted runners only |

### Container Security

- **No** Docker-in-Docker (DinD) container mode is configured
- **No** host Docker socket mounted
- **No** privileged container mode
- Runners are suitable for most container-based actions without privileged access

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

### Check Controller Logs

```bash
kubectl logs -n github-actions-runner -l app.kubernetes.io/name=gha-runner-scale-set-controller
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
flux reconcile hr actions-runner-controller -n flux-system --with-source
```

## Future Enhancements

Potential follow-up work:
- Image-building strategy with rootless BuildKit or Kaniko
- DinD runner variant for specific workflows (with appropriate security controls)
- Per-repository runner scale sets
