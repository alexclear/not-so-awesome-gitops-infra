# Secrets and Identity Doctrine

## Normal path: Vault plus External Secrets

Runtime secrets should live in Vault and be projected into Kubernetes by External Secrets.

The repository pattern is:

1. Configure a `ClusterSecretStore` pointing to Vault.
2. Define `ExternalSecret` resources near the application or platform component that consumes them.
3. Reference generated Kubernetes Secrets from Helm values or raw manifests.

## Bootstrap path: SealedSecrets only where needed

SealedSecrets are acceptable for bootstrap secrets that enable GitOps or secret delivery itself. They should not become the default application secret mechanism once Vault and External Secrets are available.

## Host path: SOPS plus age for the bare-metal services

The services that do not run in Kubernetes cannot use Vault and External
Secrets. For them the repository pattern is:

1. Encrypt the secret with SOPS against an age recipient and commit only
   the ciphertext. The repository's `.sops.yaml` scopes the rule to the
   directory that holds the encrypted secrets, so every other file stays in
   plain text and a reviewer reads the deployment without a key.
2. Keep the private age identity **outside** the repository, on the control
   host, with permissions `0600` in a directory that only the owner may
   read. It is never an argument of a process, never an environment dump and
   never in a log.
3. Decrypt on the control host with `community.sops.load_vars`, which runs
   the decryption locally. Every task that touches the decrypted value
   carries `no_log: true`.
4. Deliver the value to the host through a systemd credential
   (`LoadCredential=`), never through an `ExecStart=` argument, never in a
   unit file and never in an application configuration file. A minimal
   root-owned wrapper reads the credential and exports it to the application
   immediately before it execs it.

The age identity is the secret that protects the ciphertext, so it needs the
same care as the secret itself: an encrypted backup in two independent
destinations, permissions `0600` on every copy, and a restore procedure
that is tested by decrypting the secret with the backup.

The rotation of a managed secret is a normal deployment: replace the value
in the encrypted file, re-encrypt in place and run the deployment again.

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
