# Secrets and Identity Doctrine

## Normal path: Vault plus External Secrets

Runtime secrets should live in Vault and be projected into Kubernetes by External Secrets.

The repository pattern is:

1. Configure a `ClusterSecretStore` pointing to Vault.
2. Define `ExternalSecret` resources near the application or platform component that consumes them.
3. Reference generated Kubernetes Secrets from Helm values or raw manifests.

## Bootstrap path: SealedSecrets only where needed

SealedSecrets are acceptable for bootstrap secrets that enable GitOps or secret delivery itself. They should not become the default application secret mechanism once Vault and External Secrets are available.

## Naming rule

Secret names should be stable and explicit. Avoid overloading generic names such as `credentials`, `secret`, or `passwords` unless the namespace/component context makes the owner obvious.

## Refresh intervals

Very short refresh intervals, such as 15 seconds, are useful during active home-lab iteration. For standard reusable Platform templates, document whether such intervals are intentional or should be relaxed for production-like clusters.

## Risk notes

Track the following as accepted risks or hardening tasks:

- Broad Vault Kubernetes auth bindings.
- Any wildcard service-account bindings.
- Any plaintext placeholder values in Helm values that are overridden by existing secrets.
- Any bootstrap secret that cannot be rotated declaratively.
