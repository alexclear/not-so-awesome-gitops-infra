# borg-server chart tests

Durable regression harness for the `borg-server` Helm chart.

## What it covers

* **T1 — `helm lint`**: the chart must lint clean.
* **T2 — Positive renders** with structural assertions:
  * `minimal` — 1 client + ClusterIP + new PVC, every required
    security context line, secret mount, and exact forced command.
  * `existing-pvc` — pre-provisioned PVC; chart must NOT create one.
  * `loadbalancer` — `Service.type: LoadBalancer` and the
    `ceph-block-3` storage class.
  * `multiclient` — three clients, three distinct forced commands
    (one with `--append-only`).
  * `annotations-merge` — `persistence.annotations` + `retainOnUninstall`
    produce exactly one merged `annotations:` map.
* **T2.1 — R1 multi-peer NetworkPolicy**: each `fromPodSelectors` /
  `fromNamespaceSelectors` entry must render as its own peer (the
  reviewer caught this as a `with` → `range` bug in the first closure).
* **T2.2 — R2 PVC annotations merge**: exactly one `annotations:`
  mapping must appear in the rendered PVC when both custom annotations
  and `retainOnUninstall: true` are set.
* **T3 — K8s OpenAPI schema validation** via `kubeconform` (skipped if
  not installed). No kubeconform → `K8S_SCHEMA_VALIDATION=NOT_RUN`.
* **T4 — Negative cases** (must all be rejected):
  path traversal, absolute repository, empty key, multiline key
  (newline injection), `latest` tag, Borg 2.x version, `ExternalName`
  Service type, privileged container port, `persistence.enabled: false`.
* **T5 — `git diff --check`**: no whitespace issues in the chart tree.

## Running

```bash
charts/borg-server/tests/run-tests.sh
```

Exit code 0 = all tests passed; non-zero with per-test failure
details otherwise.

## Environment overrides

* `K8S_VERSION` — Kubernetes version for kubeconform (default
  `1.30.0`).
* `KUBECONFORM_BIN` — explicit path to `kubeconform`.

## Adding a new test

1. Add a fixture YAML under `fixtures/`.
2. Add a `run_positive "name" "$FIXTURES_DIR/your-fixture.yaml" "..."` or
   `run_negative "name" "$FIXTURES_DIR/your-fixture.yaml"` line to
   `run-tests.sh`.
3. Make sure the test name is unique.

## Conventions

* Fixtures use only fake/example SSH keys; never real key material.
* Negative fixtures exercise a single defect each so the failure
  message is unambiguous.
* The harness is intentionally a plain bash script: it must work in
  any environment with `helm` and (optionally) `kubeconform`. The
  repository has no `helm-unittest` or `chart-testing` convention;
  introducing a heavyweight framework just for this chart would be
  out of scope.
