# Bootstrap and Migration Notes

## Current state

This repository is mixed-mode:

- ArgoCD still has historical application-generation structure.
- Flux is present and intended to manage infrastructure going forward.
- The README still describes the old ArgoCD bootstrap and explicitly says it needs a rewrite.

## Flux bootstrap shape

The cluster bootstrap path is:

1. Flux system manifests under `clusters/<cluster>/flux-system/`.
2. A Flux `GitRepository` pointing at this infrastructure repository.
3. A Flux `Kustomization` reconciling `./infrastructure`.

## Migration sequence

Recommended sequence for future cleanup:

1. Keep ArgoCD and Flux ownership boundaries explicit.
2. Move shared platform primitives into `infrastructure/` one component at a time.
3. For each moved component, document whether ArgoCD or Flux is authoritative.
4. Avoid dual ownership of the same Kubernetes object.
5. Remove or archive the old ArgoCD ApplicationSet entry only after Flux reconciliation is verified.
6. Update the README after the migration pattern is stable.

## Controller ownership checklist

Before migrating a component, answer:

- Which controller currently owns it?
- Which controller will own it after migration?
- Are CRDs installed before custom resources?
- Are generated secrets available before HelmRelease reconciliation?
- Are PVCs or object buckets preserved?
- Does deleting the old application prune resources unexpectedly?
- Is the release name unchanged?
- Is the namespace unchanged?
