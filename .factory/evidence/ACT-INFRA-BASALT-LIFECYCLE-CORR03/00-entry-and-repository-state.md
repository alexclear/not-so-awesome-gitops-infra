# 00 — The entry and the repository state

**ACT:** `ACT-INFRA-BASALT-LIFECYCLE-CORR03`
**Repository:** `not-so-awesome-argocd-infra`
**Entry HEAD:** `8e09ad47f54ea01e7e2ea90a4840c39e17dc05da`
**Mode:** `SOURCE_ONLY / CONSERVATION`
**Risk:** `R3`

The Nim migration is **kept**. One compiled lifecycle controller, one
recovery path, no second watchdog, no Python lifecycle implementation and
no acknowledgement protocol were introduced or reintroduced. The
architecture of `ACT-INFRA-BASALT-LIFECYCLE-CORR02` is unchanged; only
the lifecycle defects that the review named are corrected.

The digests of every corrected source, the diffstat and the identity of
the tree are in `raw/identity.txt`.
