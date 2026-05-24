# Application Onboarding Checklist for Platform-Managed Repos

Use this checklist when adding a new application repo to the Platform fleet.

## Required decisions

- Application name.
- Namespace.
- Owning GitOps controller: Flux, ArgoCD, or migration state.
- Deployment mechanism: HelmRelease, Kustomization, raw manifests, Helmfile, or chart published by CI.
- Ingress hostnames and ingress class.
- Certificate issuer.
- Secret source and target Secret names.
- Database requirements.
- Object bucket requirements.
- PersistentVolumeClaims and storage classes.
- Metrics endpoints and ServiceMonitor/PodMonitor needs.
- Log routing expectations.
- Backup and restore expectations.

## Platform contracts to consume

- Ingress class: usually `nginx`.
- Local certificate issuer: `local-root-ca-issuer` where appropriate.
- Secret store: `vault-backend` via External Secrets.
- Registry: Harbor/private registry contract.
- Storage classes: documented Ceph/Vitastor classes only.
- PostgreSQL: CloudNativePG-backed cluster or Crossplane-provisioned database, depending on app criticality.
- Object storage: ObjectBucketClaim-backed S3-compatible buckets.
- Observability: Prometheus/Grafana/Victoria stack conventions.

## Do not do by default

- Do not add the whole Platform repo as a submodule to every app repo.
- Do not duplicate cluster primitives in app repos.
- Do not store plaintext secrets in app deployment manifests.
- Do not create generic names that will collide later.
- Do not let app charts silently install large platform operators.
- Do not rely on manual cluster mutations without documenting them.

## Good app repo output

A well-integrated app repo should publish or contain deployable artifacts, while the Platform repo wires those artifacts into cluster-level primitives.

For example:

- App repo builds image and Helm chart.
- CI publishes to Harbor.
- Platform repo references that chart/image in a Flux `HelmRelease` or app-specific Kustomization.
- Secrets, ingress, database, and storage are explicit platform contracts.
