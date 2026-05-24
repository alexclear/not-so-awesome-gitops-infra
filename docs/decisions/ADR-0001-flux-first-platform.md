# ADR-0001: Move Platform Infrastructure from ArgoCD-first to Flux-first

## Status

Accepted, migration in progress.

## Context

The repository historically used ArgoCD ApplicationSets to generate many applications from `applications-helm/` and `applications-raw/`. This works, but it increases the number of ArgoCD-managed objects and makes bootstrap depend on Argo-specific application generation conventions.

The repository now contains Flux bootstrap resources and a Flux Kustomization that reconciles the `infrastructure/` tree.

## Decision

Use FluxCD as the preferred controller for platform infrastructure.

Keep the ArgoCD layout documented as legacy/migration structure until all useful resources are either migrated or deliberately left under ArgoCD.

## Consequences

### Positive

- More declarative bootstrap path.
- Less ArgoCD application fan-out for infrastructure primitives.
- Better alignment with Flux-native `HelmRelease`, `HelmRepository`, and `Kustomization` resources.
- Easier reuse across multiple clusters by adding `clusters/<cluster-name>/` entries.

### Negative

- The repo is temporarily mixed-mode.
- Operators must know which controller owns which resource.
- Duplicate conventions may exist until migration is complete.

## Standardization rule

New platform primitives should be added under `infrastructure/` as Flux-managed resources unless there is a strong reason to keep them under the legacy ArgoCD trees.

New product applications should not copy this repo as a submodule by default. They should consume documented platform contracts: ingress class, certificate issuer, registry, secrets, database provisioning, storage classes, object buckets, and observability conventions.
