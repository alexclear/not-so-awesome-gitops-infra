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