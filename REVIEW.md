# Review: Home Cluster Platform Repository

## Executive summary

This repository is a mature home/lab Platform repository in migration. The README undersells it: the repo contains a reusable GitOps process, secret-delivery doctrine, database/storage/backup primitives, observability stack conventions, and a visible ArgoCD-to-Flux modernization path.

The highest-value standardization move is to document the Platform contract so application repos consume primitives rather than submodule or copy the infra repo.

## Scores

| Dimension | Score | Notes |
|---|---:|---|
| GitOps maturity | 8/10 | Strong ArgoCD history plus Flux direction. Mixed ownership needs documentation. |
| Bootstrap clarity | 6/10 | Flux bootstrap exists, but README is still Argo-first and marked deprecated. |
| Secret posture | 8/10 | Vault + External Secrets is strong; SealedSecret appears limited to bootstrap-ish usage. |
| Stateful platform maturity | 8/10 | CloudNativePG, object buckets, scheduled backups, WAL/archive concepts, monitoring. |
| Observability | 8/10 | Prometheus/Grafana, VictoriaMetrics/Logs, Vector, exporters/probers. Needs architecture doc. |
| Repo standardization | 6/10 | Good patterns exist, but conventions are implicit and mixed. |
| Portability | 5/10 | Many local assumptions are valid for home infra but need explicit contracts. |
| Security hardening documentation | 5/10 | Good primitives, but accepted risks and threat assumptions are not yet written. |

## Biggest structural issue

The repository has two control-plane eras at once:

- ArgoCD ApplicationSet-generated application trees.
- Flux-managed `infrastructure/` resources.

That is fine during migration, but dangerous if undocumented. The main missing document is controller ownership: which resources are Argo-owned, which are Flux-owned, and which are in transition.

## Best hidden gem

`IEPs/IEP-001.md` is the seed of a real architecture decision record. It explains the strategic migration to Flux: simpler declarative bootstrap and less ArgoCD synchronization overhead.

## Recommended next ACTs

1. Add the generated docs from this bundle under `docs/`.
2. Replace the README with `README-platform-modernized.md` or merge it manually.
3. Rename or link `IEPs/IEP-001.md` into `docs/decisions/ADR-0001-flux-first-platform.md`.
4. Add `docs/operations/controller-ownership.md` listing every top-level component and owning controller.
5. Add `docs/standards/storage-classes.md` documenting Ceph/Vitastor/storage-class semantics.
6. Add `docs/security/accepted-risks.md` for privileged storage/networking/logging/local-PKI risks.
7. Add a small CI/check script later that validates naming conventions and duplicate app names.
