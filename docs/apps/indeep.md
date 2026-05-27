# InDeep

## Overview

InDeep is a web application deployed via GitOps using FluxCD.

## Metadata

| Field | Value |
|-------|-------|
| Namespace | `indeep` (workload) / `flux-system` (HelmRelease) |
| Domain | `https://indeep.spbnix.com` |
| Controller | Flux (HelmRelease) |
| Chart Source | `oci://registry.spbnix.com/indeep/indeep` |
| Chart Version | `0.5.0` |
| Source Controller Object | `OCIRepository/flux-system/indeep-chart` |
| App Version | `0.1.0` |

## Container Image

- Repository: `registry.gitlab.com/indeep-group/indeep-project/api`
- Tag: `v0.1.0`
- Port: `8080`

## Service

- Type: ClusterIP
- Port: 80
- Target Port: 8080

## Health Probes

- Liveness: `GET /healthz` (initialDelaySeconds: 10, periodSeconds: 10)
- Readiness: `GET /readyz` (initialDelaySeconds: 5, periodSeconds: 5)

## Secrets Requirements

The following secrets must exist in Vault under the `secret/` path:

1. `indeep-db-app-user`:
   - `username` - PostgreSQL application user username
   - `password` - PostgreSQL application user password
   - **Note**: This is the single source of truth for DB credentials. Used for both CNPG bootstrap and app runtime.

2. `indeep-app-secrets`:
   - `CSRF_SECRET` - CSRF protection secret

### External Secrets

| ExternalSecret | Target Secret | Source Vault Key | Keys |
|----------------|---------------|------------------|------|
| `pg-indeep-app-user` (pg-indeep ns) | `indeep-db-app-user` | `secret/indeep-db-app-user` | All (username, password) |
| `indeep-db-credentials` (indeep ns) | `indeep-db-credentials` | `secret/indeep-db-app-user` | `DB_USER`, `DB_PASSWORD` |
| `indeep-app-secrets` (indeep ns) | `indeep-app-secrets` | `secret/indeep-app-secrets` | `CSRF_SECRET` |

## Database Connection

The app receives structured DB environment variables (no DATABASE_URL):

| Environment Variable | Value |
|---------------------|-------|
| `DB_HOST` | `indeep-rw.pg-indeep.svc.cluster.local` |
| `DB_PORT` | `5432` |
| `DB_NAME` | `indeep_db` |
| `DB_SSLMODE` | `disable` |
| `DB_USER` | From `indeep-db-credentials` Secret |
| `DB_PASSWORD` | From `indeep-db-credentials` Secret |

## SMTP / Mailpit Configuration

InDeep uses Mailpit as an internal SMTP capture service for development and testing of email functionality.

| Environment Variable | Value |
|---------------------|-------|
| `SMTP_HOST` | `indeep-mailpit` (ClusterIP service) |
| `SMTP_PORT` | `1025` |
| `SMTP_FROM_ADDRESS` | `noreply@indeep.info` |
| `PUBLIC_BASE_URL` | `https://indeep.spbnix.com` |

### Mailpit Components

| Component | Type | Details |
|-----------|------|---------|
| `indeep-mailpit` Deployment | Deployment | SMTP capture on port 1025, HTTP UI on port 8025 |
| `indeep-mailpit` Service | ClusterIP | Ports: 1025 (SMTP), 8025 (HTTP) |
| `indeep-mailpit` Ingress | nginx + basic-auth | `mailpit.indeep.spbnix.com` with htpasswd protection |

### Mailpit Security

- **SMTP port 1025**: ClusterIP only, internal-only access from InDeep API
- **HTTP port 8025**: Exposed only through nginx ingress with basic-auth
- **No public SMTP exposure**: SMTP is not accessible from outside the cluster
- **htpasswd authentication**: UI access requires credentials stored in Vault

### Vault Setup for Mailpit Auth

```sh
# Generate htpasswd entry:
htpasswd -nb admin '<your-password>'

# Store in Vault (use the full htpasswd line):
vault kv put secret/mailpit-basic-auth auth="admin:$apr1$..."
```

### Mailpit Verification

```sh
# Check Mailpit deployment
kubectl -n indeep get deploy,svc,ingress | grep mailpit

# Check Mailpit logs
kubectl -n indeep logs deploy/indeep-mailpit --tail=50

# Check if API receives SMTP env
kubectl -n indeep exec deploy/indeep-api -- env | grep -E '^SMTP_|^PUBLIC_BASE_URL'
```

## Database

- PostgreSQL 16+ required
- Managed by CloudNativePG operator
- Cluster: `indeep` in `pg-indeep` namespace
- Database: `indeep_db`
- Owner: `indeep_user`
- Instances: 3
- Storage: 6Gi on `ceph-block-3`
- Service: `indeep-rw.pg-indeep.svc.cluster.local` (read-write endpoint)

## Ingress / TLS

- Ingress Class: `nginx`
- ClusterIssuer: `local-root-ca-issuer`
- TLS Secret: `indeep-spbnix-com-tls`
- Host: `indeep.spbnix.com`

## DNS Requirement

DNS must point `indeep.spbnix.com` to the cluster ingress endpoint (LoadBalancer IP or ingress controller service).

## Bootstrap Ordering

Resources must be reconciled in this order (Kustomize does not guarantee operational ordering):

1. **Namespaces**: `indeep`, `pg-indeep`
2. **DB credentials ExternalSecret**: `pg-indeep-app-user.externalsecret.yaml`
   - Wait until `indeep-db-app-user` Secret exists in `pg-indeep`
   - Verify: `kubectl get secret indeep-db-app-user -n pg-indeep`
3. **CNPG Cluster**: `pg-indeep-cluster.yaml` (requires the bootstrap secret)
4. **App DB credentials ExternalSecret**: `indeep-db-credentials.externalsecret.yaml`
   - Wait until `indeep-db-credentials` Secret exists in `indeep`
   - Verify: `kubectl get secret indeep-db-credentials -n indeep`
5. **App secrets ExternalSecret**: `indeep-app-secrets.externalsecret.yaml`
   - Wait until `indeep-app-secrets` Secret exists in `indeep`
   - Verify: `kubectl get secret indeep-app-secrets -n indeep`
6. **OCIRepository**: `indeep-chart.ocirepository.yaml` (fetches chart from OCI registry)
7. **HelmRelease**: `indeep.helm-release.yaml`

**Important**: The CNPG cluster references `indeep-db-app-user` during bootstrap. If the Secret does not exist, CNPG will fail to initialize the database.

## Flux Verification Commands

```sh
# Check OCI sources
flux get sources oci -A | grep indeep

# Describe OCIRepository
kubectl describe ocirepository indeep-chart -n flux-system

# Check HelmReleases (HelmRelease is in flux-system, not indeep)
flux get helmreleases -A | grep indeep
```

## Kubernetes Verification Commands

```sh
# HelmRelease object is in flux-system namespace
kubectl get helmrelease indeep -n flux-system
kubectl describe helmrelease indeep -n flux-system

# Workload resources are in indeep namespace
kubectl get ns indeep
kubectl get all -n indeep

# Ingress
kubectl get ingress -n indeep
kubectl describe ingress -n indeep

# Certificate (auto-created by cert-manager)
kubectl get certificate -n indeep

# Secrets (ExternalSecrets)
kubectl get externalsecret -n indeep
kubectl get secret -n indeep

# PostgreSQL Cluster (pg-indeep namespace)
kubectl get cluster -n pg-indeep
kubectl get pod -n pg-indeep -w

# App Logs
kubectl logs -n indeep -l app.kubernetes.io/name=indeep -f
```

## Manual Smoke Test Commands

```sh
# Check health endpoint
curl -sf https://indeep.spbnix.com/healthz

# Check readiness endpoint
curl -sf https://indeep.spbnix.com/readyz

# Verbose check
curl -v https://indeep.spbnix.com/healthz
```

## Troubleshooting

### Pod not starting

1. Check if `indeep-db-credentials` ExternalSecret has synced:
   ```sh
   kubectl describe externalsecret indeep-db-credentials -n indeep
   kubectl get secret indeep-db-credentials -n indeep
   ```

2. Check if `indeep-app-secrets` ExternalSecret has synced:
   ```sh
   kubectl describe externalsecret indeep-app-secrets -n indeep
   kubectl get secret indeep-app-secrets -n indeep
   ```

3. Check if database is ready:
   ```sh
   kubectl get cluster -n pg-indeep
   kubectl get pods -n pg-indeep -l "cnpg.io/cluster=indeep"
   ```

4. Check pod events:
   ```sh
   kubectl describe pod -n indeep -l app.kubernetes.io/name=indeep
   ```

### Ingress issues

1. Check certificate status:
   ```sh
   kubectl describe certificate indeep-spbnix-com-tls -n indeep
   ```

2. Check ingress controller logs:
   ```sh
   kubectl logs -n ingress-nginx -l app.kubernetes.io/name=ingress-nginx -f
   ```

### Database connection issues

1. Verify DB credentials are populated:
   ```sh
   kubectl get secret indeep-db-credentials -n indeep -o jsonpath='{.data.DB_USER}' | base64 -d
   kubectl get secret indeep-db-credentials -n indeep -o jsonpath='{.data.DB_PASSWORD}' | base64 -d
   ```

2. Check CNPG cluster status:
   ```sh
   kubectl describe cluster indeep -n pg-indeep
   ```

3. Check CNPG service names:
   ```sh
   kubectl get svc -n pg-indeep
   ```

4. Check if bootstrap secret exists:
   ```sh
   kubectl get secret indeep-db-app-user -n pg-indeep
   ```

### CNPG cluster failing to bootstrap

Ensure the bootstrap secret exists before CNPG reconciles:

```sh
# 1. Create Vault secret first
vault kv put secret/indeep-db-app-user password="<pg-password>" username="indeep_user"

# 2. Wait for ExternalSecret to sync
kubectl wait --for=condition=Ready externalsecret/indeep-db-app-user -n pg-indeep --timeout=60s

# 3. Verify secret exists
kubectl get secret indeep-db-app-user -n pg-indeep

# 4. Then apply the CNPG cluster
```

## Parent GitOps Wiring

The InDeep directory is located at `infrastructure/indeep/` and is reconciled by the parent Flux Kustomization:

```yaml
# clusters/k3s-local/infra-kustomization.yaml
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: infra
  namespace: flux-system
spec:
  path: ./infrastructure
```

This means all subdirectories under `infrastructure/` (including `indeep/`) are automatically reconciled. No additional wiring is needed.

## Vault Setup Required

Before deploying, ensure the following secrets exist in Vault:

```sh
# Enable Vault if not already
vault status

# Create secret for CNPG bootstrap user (MUST exist before applying pg-indeep-cluster.yaml)
vault kv put secret/indeep-db-app-user \
  password="<pg-password>" \
  username="indeep_user"

# Create secret for InDeep app (CSRF_SECRET only - DB credentials come from indeep-db-app-user)
vault kv put secret/indeep-app-secrets \
  CSRF_SECRET="<random-secret>"

# Create registry credentials for OCI Helm chart pull
# Use a robot account or read-only credentials for registry.spbnix.com
vault kv put secret/spbnix-registry-readonly \
  username="<registry-user-or-robot>" \
  password="<registry-password-or-token>"

# Create Mailpit basic-auth credentials for UI access
# Generate htpasswd: htpasswd -nb admin '<password>'
# Store the full htpasswd line (e.g., "admin:$apr1$H6uskkkW$IgXLP6ewTrSuBkTrqE8wj/")
vault kv put secret/mailpit-basic-auth \
  auth="admin:\$apr1\$..."

# Note: The ExternalSecret uses key "spbnix-registry-readonly" (no "secret/" prefix)
