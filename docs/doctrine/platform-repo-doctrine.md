# Platform Repository Doctrine

## Purpose

A Platform repository is the control-plane repository for a Kubernetes fleet. It is not merely a collection of manifests. It encodes reusable infrastructure decisions, operational conventions, bootstrap rules, and cross-repo integration contracts.

## Core doctrines

### 1. Git is the source of desired state

All durable infrastructure state should be represented in Git unless it is a secret value, an ephemeral runtime object, or an emergency-only mutation.

The repo should answer:

- What runs in the cluster?
- Which controller owns it?
- Which namespace owns it?
- What secrets, storage, databases, and object buckets does it depend on?
- How is it bootstrapped from an empty or degraded cluster?

### 2. Bootstrap should converge toward Flux-first

The historical ArgoCD model is valuable and can remain documented, but the modern control plane should be Flux-first for infrastructure primitives.

Target posture:

- `clusters/<cluster>/` defines cluster bootstrap and points to platform sources.
- `infrastructure/` contains Flux-managed infrastructure building blocks.
- Product/application repos consume platform primitives but do not vendor or duplicate the whole platform repo.

### 3. Separate platform primitives from application releases

Platform primitives include ingress, cert-manager, local PKI, secrets backend, storage classes, object storage, database operators, observability stack, GitOps controllers, and CI runners.

Application releases should reference these primitives rather than recreate them.

### 4. Secrets are references, not values

Secrets should be delivered through one of these mechanisms:

- Vault plus External Secrets for normal runtime secrets.
- SealedSecrets only for bootstrap or controller-enabling secrets.
- Manually created emergency secrets only as a documented break-glass exception.

Plaintext secret values do not belong in reusable Platform repositories.

### 5. CRDs are API dependencies

Any application that depends on CRDs must declare or document the ordering dependency. Examples include Prometheus Operator CRDs, CloudNativePG CRDs, External Secrets CRDs, cert-manager CRDs, VictoriaMetrics Operator CRDs, and storage/operator CRDs.

A platform repo should avoid mystery failures caused by applying custom resources before their API exists.

### 6. Names are contracts

Directory names, Flux object names, ArgoCD Application names, Helm release names, Secret names, Service names, and database names become contracts.

For ArgoCD ApplicationSets, second-level app directory names must be globally unique. For Flux, object names should still be collision-resistant and stable.

### 7. Local cluster assumptions must be explicit

Home/lab clusters often contain legitimate local assumptions: RFC1918 addresses, local DNS zones, private registries, private CAs, hand-picked interfaces, privileged storage plugins, and experimental hardware integrations.

Those assumptions are acceptable, but they should be documented as local contracts rather than hidden inside YAML.

### 8. Databases are platform objects

Databases should normally be represented as platform-managed resources with explicit backup, monitoring, credentials, and storage policy.

Embedded chart databases are acceptable only for low-value or transitional apps, and the exception should be documented.

### 9. Observability is part of the platform, not an app afterthought

Monitoring, logs, metrics, dashboards, ServiceMonitors, PodMonitors, Vector pipelines, VictoriaLogs, VictoriaMetrics, and Grafana data stores are platform concerns.

Workloads should integrate with observability primitives instead of inventing independent paths.

### 10. Accepted risk belongs in the repo

Privileged DaemonSets, local CA roots, broad RBAC, public-ish ingresses, debug logging, self-hosted package registries, experimental storage systems, and disabled auth modes must be tracked explicitly.

Use an accepted-risk ledger rather than letting sharp edges become archaeology.
