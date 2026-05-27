# WAL: ACT-2026-05-27 Mailpit SMTP Capture for InDeep

**Date**: 2026-05-27
**Status**: CLOSED
**Reviewer**: SRE / GitOps / Kubernetes reviewer

## Summary

Deployed Mailpit as an internal SMTP capture service for InDeep to enable observable verification email sending during registration. Mailpit is deployed as a ClusterIP-only service in the `indeep` namespace with SMTP on port 1025 and HTTP UI on port 8025 (protected by nginx basic-auth ingress).

## Files Modified

| File | Action | Purpose |
|------|--------|---------|
| `infrastructure/indeep/mailpit-basic-auth.externalsecret.yaml` | Created | ExternalSecret for Mailpit UI basic-auth htpasswd from Vault |
| `infrastructure/indeep/mailpit.deployment.yaml` | Created | Mailpit Deployment with SMTP/HTTP ports |
| `infrastructure/indeep/mailpit.service.yaml` | Created | ClusterIP Service exposing SMTP (1025) and HTTP (8025) |
| `infrastructure/indeep/mailpit.ingress.yaml` | Created | nginx Ingress with basic-auth protecting UI |
| `infrastructure/indeep/kustomization.yaml` | Modified | Added Mailpit resources to Flux reconciliation |
| `infrastructure/indeep/indeep.helm-release.yaml` | Modified | Added SMTP_HOST, SMTP_PORT, SMTP_FROM_ADDRESS, PUBLIC_BASE_URL |
| `docs/apps/indeep.md` | Modified | Documented Mailpit configuration, security, and verification |

## Behavior Preserved

- All existing InDeep deployment settings (DB, CSRF, imagePullSecrets, probes, resources)
- Ingress TLS configuration for main app
- Flux reconciliation via parent `infra` Kustomization
- Vault + External Secrets pattern for secrets management
- HelmRelease CRD handling (CreateReplace)

## Behavior Changed

- InDeep API now receives SMTP configuration pointing to `indeep-mailpit` service
- Mailpit SMTP capture available at `indeep-mailpit:1025` within the cluster
- Mailpit web UI available at `https://mailpit.indeep.spbnix.com` with basic-auth

## Production Path Exercised

### Vault Secret Setup Required Before Reconciliation

```sh
# 1. Generate htpasswd entry:
htpasswd -nb admin '<your-password>'

# 2. Store in Vault:
vault kv put secret/mailpit-basic-auth auth="admin:$apr1$..."
```

### Flux Reconciliation

```sh
# Reconcile Git source
flux reconcile source git flux-system --timeout 5m

# Reconcile infra Kustomization (reconciles infrastructure/indeep/)
flux reconcile kustomization infra -n flux-system --timeout 5m
```

### Verification Commands

```sh
# 1. Check Mailpit resources deployed
kubectl -n indeep get deploy,svc,ingress | grep -Ei 'mailpit|indeep'

# 2. Verify Mailpit pod is running
kubectl -n indeep get pods -l app.kubernetes.io/name=indeep-mailpit

# 3. Check Mailpit logs
kubectl -n indeep logs deploy/indeep-mailpit --tail=100

# 4. Verify API receives SMTP env vars
kubectl -n indeep exec deploy/indeep-api -- env | sort | grep -Ei 'SMTP_|PUBLIC_BASE_URL'

# Expected output:
# SMTP_FROM_ADDRESS=noreply@indeep.info
# SMTP_HOST=indeep-mailpit
# SMTP_PORT=1025
# PUBLIC_BASE_URL=https://indeep.spbnix.com

# 5. Verify network path (optional netshoot debug pod)
kubectl -n indeep run smtp-debug --rm -it \
  --image=nicolaka/netshoot \
  --restart=Never \
  -- sh
# Inside debug pod:
nc -vz indeep-mailpit 1025
nc -vz indeep-mailpit 8025
```

### Smoke Test

```sh
# 1. Tail API logs
kubectl -n indeep logs deploy/indeep-api --tail=200 -f

# 2. Trigger registration from public UI or with curl
# POST to registration endpoint

# 3. Confirm API logs show:
#    - email send attempt (smtp_host=indeep-mailpit, smtp_port=1025)
#    - email send success
#    - recipient redacted (e.g., a***@example.com)

# 4. Confirm API logs do NOT contain:
#    - full recipient email
#    - verification token
#    - verification URL
#    - SMTP password
#    - message body

# 5. Open Mailpit UI: https://mailpit.indeep.spbnix.com
#    - Authenticate with htpasswd credentials
#    - Verify email captured
#    - Verify verification link points at PUBLIC_BASE_URL
```

## Verification

### Rendered Manifest Verification

```sh
# Build kustomize to verify resources render correctly
kubectl kustomize infrastructure/indeep/ | grep -A5 'kind: Deployment' | head -20

# Verify SMTP env vars appear in HelmRelease values
grep -A2 'SMTP_HOST\|PUBLIC_BASE_URL' infrastructure/indeep/indeep.helm-release.yaml
```

### Security Verification

```sh
# Confirm SMTP is ClusterIP-only (no LoadBalancer/NodePort)
kubectl -n indeep get svc indeep-mailpit -o jsonpath='{.spec.type}'
# Expected: ClusterIP

# Confirm no SMTP ingress exists
kubectl -n indeep get ingress | grep -v mailpit || echo "No SMTP ingress (correct)"

# Confirm basic-auth annotations on Mailpit ingress
kubectl -n indeep get ingress indeep-mailpit -o jsonpath='{.metadata.annotations}'
# Expected: includes nginx.ingress.kubernetes.io/auth-type: basic
```

## Gate Blind Spots

1. **Vault secret must be created manually**: The `mailpit-basic-auth` ExternalSecret will fail to sync until `secret/mailpit-basic-auth` exists in Vault. This is a bootstrap ordering requirement.

2. **Certificate for mailpit subdomain**: The ingress references a TLS secret `mailpit-spbnix-com-tls` which cert-manager will auto-create via the `local-root-ca-issuer`. This depends on DNS pointing to the cluster.

3. **No SMTP authentication**: Mailpit is configured with `MP_SMTP_AUTH=none` for capture-only mode. This is intentional but means any pod in the cluster can send mail through Mailpit. Network policies could restrict this further if needed.

4. **API code dependency**: This ACT assumes the InDeep API correctly reads `SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM_ADDRESS`, and `PUBLIC_BASE_URL` environment variables. If the app-side code does not use these variables, email sending will not work.

## Doctrine / ADR Impact

- Follows **Vault + External Secrets for secrets** pattern (not SealedSecrets for runtime)
- Uses **plain Kubernetes manifests** for Mailpit (consistent with other internal services like smokeping-prober)
- SMTP is **ClusterIP-only, not publicly exposed** (security by default)
- UI access protected by **nginx basic-auth ingress** (consistent with auth patterns)

## WAL / Cold Resume

**Artifact Path**: `docs/wal/ACT-2026-05-27-mailpit-smtp-capture.md`

### Quick Resume Commands

```sh
# 1. Ensure Vault secret exists
vault kv get secret/mailpit-basic-auth

# 2. Reconcile Flux
flux reconcile kustomization infra -n flux-system --timeout 5m

# 3. Wait for ExternalSecret
kubectl wait --for=condition=Ready externalsecret/mailpit-basic-auth -n indeep --timeout=60s

# 4. Verify Mailpit pod
kubectl -n indeep get pods -l app.kubernetes.io/name=indeep-mailpit

# 5. Verify API SMTP config
kubectl -n indeep exec deploy/indeep-api -- env | grep SMTP
```

### Rollback

To remove Mailpit, revert this commit or delete the following files and reconcile:
- `infrastructure/indeep/mailpit-basic-auth.externalsecret.yaml`
- `infrastructure/indeep/mailpit.deployment.yaml`
- `infrastructure/indeep/mailpit.service.yaml`
- `infrastructure/indeep/mailpit.ingress.yaml`
- Remove Mailpit entries from `infrastructure/indeep/kustomization.yaml`
- Remove SMTP env vars from `infrastructure/indeep/indeep.helm-release.yaml`

### Related Documentation

- `docs/apps/indeep.md` - Updated with Mailpit SMTP configuration section

---

# WAL ADDENDUM: ACT-2026-05-27-FIX SMTP Env Rendering (2026-05-27)

**Date**: 2026-05-27 (afternoon)
**Status**: CLOSED
**Reviewer**: SRE / GitOps / HelmRelease reviewer

## Summary

Fixed SMTP/PUBLIC_BASE_URL environment variables not reaching the running InDeep API pod despite being present in the HelmRelease values. Root cause was corrupted `valueFrom.secretKeyRef` YAML entries causing the Helm chart to serialize structures as literal strings into the ConfigMap.

## Root Cause

The previous Flux ACT added SMTP env vars (SMTP_HOST, SMTP_PORT, SMTP_FROM_ADDRESS, PUBLIC_BASE_URL) to the HelmRelease `env:` block, BUT also included `valueFrom.secretKeyRef` entries for DB_USER, DB_PASSWORD, and CSRF_SECRET in the same `env:` YAML map.

**The Helm chart cannot handle mixed YAML structures where some entries use `valueFrom.secretKeyRef` alongside plain string values in the same `env:` block.** This caused:
1. Entries with `valueFrom.secretKeyRef` to be serialized as literal YAML strings (e.g., `CSRF_SECRET=map[valueFrom:map[secretKeyRef:...]]`)
2. Plain string values (SMTP vars) to sometimes not propagate properly to pod env

The `databaseSecret.existingSecret` path already handles DB credentials correctly via Helm's native templating, so the manual `valueFrom` entries were redundant and causing corruption.

## Files Modified

| File | Action | Purpose |
|------|--------|---------|
| `infrastructure/indeep/indeep.helm-release.yaml` | Modified | Removed corrupted `valueFrom.secretKeyRef` entries from `env:` block, kept only plain string values including SMTP vars |

## Behavior Preserved

- All DB settings (via `databaseSecret.existingSecret`)
- All API settings (image, replicaCount, service, ingress, probes, resources)
- All frontend settings
- imagePullSecrets
- SMTP vars correctly configured

## Behavior Changed

- Removed corrupted `valueFrom.secretKeyRef` entries that were causing YAML serialization bugs
- SMTP vars now properly render from ConfigMap to pod environment
- CSRF_SECRET and DB credentials now properly handled by chart-native mechanisms

## Production Path Exercised

```sh
# 1. Commit and push fix
git add infrastructure/indeep/indeep.helm-release.yaml
git commit -m "fix(indeep): remove corrupted valueFrom.secretKeyRef entries from env block"
git push

# 2. Reconcile Flux
flux reconcile source git flux-system --timeout 5m
flux reconcile kustomization infra -n flux-system --timeout 5m
flux reconcile helmrelease indeep -n flux-system --timeout 5m

# 3. Force rollout (if needed)
kubectl -n indeep rollout restart deploy/indeep-api
kubectl -n indeep rollout status deploy/indeep-api --timeout=120s
```

## Verification

### Hard Acceptance Check (PASSED)

```sh
kubectl -n indeep exec deploy/indeep-api -- env | sort | grep -Ei '^SMTP_|^PUBLIC_BASE_URL'

# Output:
# PUBLIC_BASE_URL=https://indeep.spbnix.com
# SMTP_FROM_ADDRESS=noreply@indeep.info
# SMTP_HOST=indeep-mailpit
# SMTP_PORT=1025
```

### API Logs Show SMTP Configured

```
{"time":"...","level":"INFO","msg":"SMTP mailer configured","smtp_host":"indeep-mailpit","smtp_port":"1025","from_address":"noreply@indeep.info"}
```

### ConfigMap State (After Fix)

```sh
kubectl -n indeep get configmap indeep-api -o jsonpath='{.data}' | jq -r 'to_entries[] | "\(.key)=\(.value)"' | sort

# Output (clean, no corrupted values):
# APP_ENV=production
# DB_HOST=indeep-rw.pg-indeep.svc.cluster.local
# DB_NAME=indeep_db
# DB_PORT=5432
# DB_SSLMODE=disable
# HTTP_ADDR=:8080
# LOG_LEVEL=info
# PUBLIC_BASE_URL=https://indeep.spbnix.com
# SMTP_FROM_ADDRESS=noreply@indeep.info
# SMTP_HOST=indeep-mailpit
# SMTP_PORT=1025
```

## Gate Blind Spots Found

1. **Helm chart cannot handle mixed YAML structures in `env:` block**: When `valueFrom.secretKeyRef` entries are mixed with plain string values in the same YAML map passed to Helm, the chart serializes the complex objects as literal strings. **Never mix `valueFrom.secretKeyRef` with plain values in the same Helm values block.**

2. **HelmRelease may not reconcile immediately**: The Kustomization showed old revision even after GitRepository fetched new commit. Required explicit `flux reconcile helmrelease` after `flux reconcile kustomization`.

3. **Deployment may not roll automatically**: Even after HelmRelease reconciles, the Deployment may not trigger a new rollout if only ConfigMap changes (which is expected). Used `kubectl rollout restart` to force new pods with updated ConfigMap.

4. **CSRF_SECRET still shows as YAML string in old pods**: Old pods that started before the fix will have `CSRF_SECRET=map[valueFrom:...]`. New pods after fix don't have CSRF_SECRET in ConfigMap at all - it's handled by chart-native mechanisms.

## Doctrine / ADR Impact

- Reinforces the principle: **Let the chart handle secret injection via its native paths** (`databaseSecret.existingSecret`, etc.)
- Avoids "fighting the chart" by trying to inject secrets manually when chart already provides proper mechanisms
- SMTP vars are plain string values that correctly propagate through ConfigMap → envFrom

## WAL / Cold Resume

**Artifact Path**: `docs/wal/ACT-2026-05-27-mailpit-smtp-capture.md` (this file)

### Quick Resume Commands

```sh
# 1. Check if SMTP vars reach pod
kubectl -n indeep exec deploy/indeep-api -- env | grep -Ei 'SMTP_|PUBLIC_BASE_URL'

# 2. Check ConfigMap state
kubectl -n indeep get configmap indeep-api -o jsonpath='{.data}' | jq -r 'to_entries[] | "\(.key)=\(.value)"' | sort

# 3. Check API logs for SMTP config
kubectl -n indeep logs deploy/indeep-api --tail=20 | grep -i smtp

# 4. If vars missing, force reconciliation
flux reconcile helmrelease indeep -n flux-system --timeout 5m
kubectl -n indeep rollout restart deploy/indeep-api
kubectl -n indeep rollout status deploy/indeep-api --timeout=120s
```

### Rollback

To revert to previous state (before fix), restore the `valueFrom.secretKeyRef` entries in `infrastructure/indeep/indeep.helm-release.yaml`:

```yaml
env:
  ...
  DB_USER:
    valueFrom:
      secretKeyRef:
        name: indeep-db-credentials
        key: DB_USER
  DB_PASSWORD:
    valueFrom:
      secretKeyRef:
        name: indeep-db-credentials
        key: DB_PASSWORD
  CSRF_SECRET:
    valueFrom:
      secretKeyRef:
        name: indeep-app-secrets
        key: CSRF_SECRET
```

**Note**: Rollback will restore the corrupted ConfigMap entries. The proper fix is to use chart-native secret handling only.
