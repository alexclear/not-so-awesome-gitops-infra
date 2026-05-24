# Hidden Gems in the Current Platform Repo

## 1. Migration intent is already documented

`IEPs/IEP-001.md` captures the important strategic move: simplify bootstrap, reduce ArgoCD synchronization overhead, and migrate infrastructure management to Flux.

This should become ADR-0001 or be linked from it.

## 2. The old ArgoCD layout is a reusable pattern

The `applications-helm/<namespace>/<app>` and `applications-raw/<namespace>/<app>` pattern is simple, teachable, and useful for older ArgoCD fleets. The global application-name uniqueness rule is especially worth preserving as a doctrine.

## 3. The repo already separates Helm and raw manifests

This is a good primitive split. Helm releases and direct Kubernetes resources have different lifecycles, diff behavior, and CRD timing risks.

## 4. Secret management has a real platform shape

Vault plus External Secrets is not incidental here. Many app secrets are represented as references, and the `ClusterSecretStore` gives the platform a reusable secret-delivery contract.

## 5. Database maturity is higher than the README suggests

CloudNativePG clusters, object buckets, scheduled backups, WAL/archive settings, monitoring, and explicit PostgreSQL parameters indicate a serious database platform posture.

## 6. Observability is multi-path and pragmatic

The repo contains Prometheus/Grafana, VictoriaMetrics, VictoriaLogs, Vector, eBPF exporter, and specialized probers. That is more than basic monitoring; it is an observability lab.

## 7. Local PKI is a first-class platform primitive

The cert-manager local root CA and local issuer pattern makes private ingress endpoints usable without treating TLS as an afterthought.

## 8. Storage experimentation is explicit

Ceph, Vitastor, object buckets, local-ish storage assumptions, and test pools coexist. This is useful, but the storage classes need a written contract so app repos know what they are allowed to consume.

## 9. Resource tuning is already encoded

Many Helm values include resource requests/limits, anti-affinity, HA replicas, and storage sizing. This is valuable operational knowledge and should be standardized into component docs.

## 10. The repo can become a template for all app repos

The strongest reusable part is not the exact YAML. It is the process shape:

- Platform repo owns primitives.
- App repos consume primitives.
- Cross-repo contracts are documented.
- GitOps controller ownership is explicit.
- Secrets are references.
- Stateful dependencies are declared.
