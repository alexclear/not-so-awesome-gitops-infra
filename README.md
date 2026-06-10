# Platform Infrastructure Repository

This repository is a GitOps control-plane repository for a home/lab Kubernetes platform. It is currently in a deliberate transition from an ArgoCD-first repository model to a FluxCD-first infrastructure model.

The repository contains both historical ArgoCD application generation patterns and newer Flux-managed infrastructure resources. Treat the mixed state as migration state, not as a clean target architecture.

## Current architecture

### Legacy ArgoCD layer

The legacy model uses two generated application trees:

- `applications-helm/<namespace>/<application>/` for Helmfile-driven ArgoCD applications.
- `applications-raw/<namespace>/<application>/` for direct Kubernetes manifests.

ApplicationSets scan these directories and create ArgoCD Applications. In this model, the second-level directory name is the global ArgoCD Application name and must be unique across the cluster.

### Modern Flux layer

The modern model uses Flux bootstrap manifests under:

- `clusters/<cluster-name>/flux-system/` for generated Flux bootstrap resources.
- `clusters/<cluster-name>/infra-source.yaml` for the Git source.
- `clusters/<cluster-name>/infra-kustomization.yaml` for reconciling `./infrastructure`.
- `infrastructure/` for Flux `HelmRelease`, `HelmRepository`, `Kustomization`, secrets integration, storage, observability, databases, and platform services.

Flux is the intended direction for platform infrastructure because it reduces ArgoCD application fan-out and makes bootstrapping more declarative.

## Platform primitives

This repository standardizes several reusable platform primitives:

- Local PKI via cert-manager and a local root CA issuer.
- Secret delivery via Vault plus External Secrets.
- Optional SealedSecrets for bootstrap-only secrets.
- PostgreSQL via CloudNativePG.
- Object storage via Ceph ObjectBucketClaims.
- Container registry via Harbor.
- Observability via Prometheus/Grafana, VictoriaMetrics, VictoriaLogs, Vector, and related exporters.
- Load balancer IP management via MetalLB.
- Storage experiments and backends via Rook/Ceph and Vitastor.
- Self-hosted GitHub Actions runners via Actions Runner Controller.

## Repository doctrine

1. Git is the desired-state API.
2. Bootstrap must be declarative wherever possible.
3. Controllers own reconciliation; humans should avoid imperative cluster mutations except for bootstrap and emergency recovery.
4. Secrets should not live in plaintext manifests.
5. CRDs and operators are platform dependencies and need explicit ordering, ownership, and upgrade notes.
6. Application identity must be globally collision-resistant.
7. Databases are first-class platform resources, not incidental chart sidecars, unless explicitly accepted as a small-app compromise.
8. Monitoring CRDs are dependencies; applications that expose ServiceMonitors or PodMonitors must account for them.
9. Local-only details are allowed, but must be marked as local cluster assumptions.

## Recommended next cleanup

1. Rewrite this README around Flux-first operation.
2. Move legacy ArgoCD conventions into `docs/legacy/argocd-application-generation.md`.
3. Add explicit dependency/order documentation for CRDs and operators.
4. Add a standard app onboarding checklist.
5. Add an accepted-risks ledger for intentionally local, privileged, or experimental components.
