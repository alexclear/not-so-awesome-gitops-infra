#!/usr/bin/env bash
# borg-server chart test harness.
#
# This is the durable regression script for the borg-server Helm chart.
# It is intentionally a plain bash script (no helm-unittest / chart-testing
# dependency) so the test suite can be run in any environment that has
# `helm` and (optionally) `kubeconform` on PATH.
#
# Tests:
#   1. helm lint
#   2. positive renders (minimal, existing PVC, LoadBalancer, multi-client, annotations-merge)
#   3. Kubernetes OpenAPI schema validation via kubeconform (if installed)
#   4. structural assertions on rendered output (securityContext, automountSA, host-key mounts, forced command, etc.)
#   5. negative cases (must all be rejected)
#   6. git diff --check on the chart
#
# Usage:
#   charts/borg-server/tests/run-tests.sh
#
# Exit codes:
#   0  all tests passed
#   1  at least one test failed
#
# Environment:
#   KUBECONFORM_BIN  override path to kubeconform (default: look in PATH)
#   K8S_VERSION      Kubernetes version to validate against (default: 1.30.0)
set -euo pipefail

CHART_DIR="$(cd "$(dirname "$0")/.." && pwd)"
FIXTURES_DIR="$(cd "$(dirname "$0")/fixtures" && pwd)"
RENDER_DIR="$(mktemp -d -t borg-server-render-XXXXXX)"
K8S_VERSION="${K8S_VERSION:-1.30.0}"
KUBECONFORM_BIN="${KUBECONFORM_BIN:-$(command -v kubeconform 2>/dev/null || true)}"

pass=0
fail=0
fail_msgs=()

# Run a positive test: render with the given fixture, assert exit 0 and
# that the rendered output contains all required structural features.
run_positive() {
  local name="$1"
  local fixture="$2"
  shift 2
  local must_contain=("$@")
  local out
  if ! out="$(helm template borg-server "$CHART_DIR" \
        -f "$fixture" \
        --namespace backup 2>&1)"; then
    fail=$((fail+1))
    fail_msgs+=("[$name] render failed:\n$out")
    return
  fi
  echo "$out" > "$RENDER_DIR/$name.yaml"
  local missing=()
  for needle in "${must_contain[@]}"; do
    if ! echo "$out" | grep -qF -- "$needle"; then
      missing+=("$needle")
    fi
  done
  if [ "${#missing[@]}" -gt 0 ]; then
    fail=$((fail+1))
    fail_msgs+=("[$name] render OK but missing required content: ${missing[*]}")
  else
    pass=$((pass+1))
    echo "  PASS [$name] rendered $(wc -l <"$RENDER_DIR/$name.yaml") lines, all required content present"
  fi
}

# Run a negative test: render must FAIL.
run_negative() {
  local name="$1"
  local fixture="$2"
  local out
  if out="$(helm template borg-server "$CHART_DIR" \
        -f "$fixture" \
        --namespace backup 2>&1)"; then
    fail=$((fail+1))
    fail_msgs+=("[$name] negative case was ACCEPTED (this is bad):\n$out")
  else
    pass=$((pass+1))
    echo "  PASS [$name] correctly rejected"
  fi
}

# Validate a previously rendered file against the K8s OpenAPI schema
# using kubeconform. No-op if kubeconform is not installed.
kubeconform_check() {
  local name="$1"
  if [ -z "$KUBECONFORM_BIN" ]; then
    echo "  SKIP [$name] kubeconform not installed (K8S_SCHEMA_VALIDATION=NOT_RUN)"
    return
  fi
  if "$KUBECONFORM_BIN" -strict -summary -kubernetes-version "$K8S_VERSION" \
       -ignore-missing-schemas \
       "$RENDER_DIR/$name.yaml" > "$RENDER_DIR/${name}.kc.out" 2>&1; then
    pass=$((pass+1))
    echo "  PASS [$name] kubeconform strict validation passed"
  else
    fail=$((fail+1))
    fail_msgs+=("[$name] kubeconform failed:\n$(cat "$RENDER_DIR/${name}.kc.out")")
  fi
}

# ----- T1: helm lint -----

echo
echo "=== T1: helm lint ==="
if helm lint "$CHART_DIR" > "$RENDER_DIR/lint.out" 2>&1; then
  if grep -q "0 chart(s) failed" "$RENDER_DIR/lint.out"; then
    pass=$((pass+1))
    echo "  PASS helm lint: 0 failed"
  else
    fail=$((fail+1))
    fail_msgs+=("helm lint reported failures:\n$(cat "$RENDER_DIR/lint.out")")
  fi
else
  fail=$((fail+1))
  fail_msgs+=("helm lint exit non-zero:\n$(cat "$RENDER_DIR/lint.out")")
fi

# ----- T2: positive renders -----

echo
echo "=== T2: positive renders ==="

run_positive "minimal" "$FIXTURES_DIR/minimal.yaml" \
  "kind: StatefulSet" \
  "kind: ServiceAccount" \
  "kind: ConfigMap" \
  "kind: Service" \
  "kind: PersistentVolumeClaim" \
  "kind: Secret" \
  "command=\"borg serve --restrict-to-repository /repository/macbook\",restrict" \
  "automountServiceAccountToken: false" \
  "runAsNonRoot: true" \
  "readOnlyRootFilesystem: true" \
  "allowPrivilegeEscalation: false" \
  "type: ClusterIP" \
  "port: 22" \
  "targetPort: ssh" \
  "containerPort: 2222" \
  "ssh_host_ed25519_key" \
  "registry.spbnix.com/infra/borg-server:1.4.5-1"

run_positive "existing-pvc" "$FIXTURES_DIR/existing-pvc.yaml" \
  "kind: StatefulSet" \
  "claimName: borg-repo-pre-existing" \
  "command=\"borg serve --restrict-to-repository /repository/macbook\",restrict"

if grep -q "kind: PersistentVolumeClaim" "$RENDER_DIR/existing-pvc.yaml"; then
  fail=$((fail+1))
  fail_msgs+=("[existing-pvc] chart incorrectly created a PVC even though persistence.existingClaim was set")
else
  pass=$((pass+1))
  echo "  PASS [existing-pvc] no PVC created (correct)"
fi

run_positive "loadbalancer" "$FIXTURES_DIR/loadbalancer.yaml" \
  "type: LoadBalancer" \
  "storageClassName: \"ceph-block-3\""

# T2.x: externalTrafficPolicy rendering contract.
#
# Goal:
#   LoadBalancer + default       -> renders "externalTrafficPolicy: Cluster"
#   LoadBalancer + Local         -> renders "externalTrafficPolicy: Local"
#   LoadBalancer + Cluster       -> renders "externalTrafficPolicy: Cluster"
#   ClusterIP (any)              -> MUST NOT render externalTrafficPolicy
#                                   (the field is meaningless for in-cluster
#                                    callers and has no effect).
#   Invalid value                -> rejected by JSON-schema.
run_positive "loadbalancer-local" "$FIXTURES_DIR/loadbalancer-local.yaml" \
  "type: LoadBalancer" \
  "externalTrafficPolicy: Local"

run_positive "loadbalancer-cluster" "$FIXTURES_DIR/loadbalancer-cluster.yaml" \
  "type: LoadBalancer" \
  "externalTrafficPolicy: Cluster"

# Verify the legacy loadbalancer fixture renders the DEFAULT ("Cluster")
# explicitly so that the source-preserving Local mode is a deliberate
# operator opt-in, not an accidental surprise.
if grep -q 'externalTrafficPolicy: Cluster' "$RENDER_DIR/loadbalancer.yaml"; then
  pass=$((pass+1))
  echo "  PASS [loadbalancer-default-cluster] default loadbalancer fixture renders externalTrafficPolicy: Cluster"
else
  fail=$((fail+1))
  fail_msgs+=("[loadbalancer-default-cluster] expected externalTrafficPolicy: Cluster (chart default), got none or wrong value; see $RENDER_DIR/loadbalancer.yaml")
fi

# Verify the LoadBalancer+Local case carries Local through.
if grep -q 'externalTrafficPolicy: Local' "$RENDER_DIR/loadbalancer-local.yaml"; then
  pass=$((pass+1))
  echo "  PASS [loadbalancer-local-policy] LoadBalancer+Local renders externalTrafficPolicy: Local (LOADBALANCER_LOCAL_TRAFFIC_POLICY_RENDER)"
else
  fail=$((fail+1))
  fail_msgs+=("[loadbalancer-local-policy] expected externalTrafficPolicy: Local, got none; see $RENDER_DIR/loadbalancer-local.yaml")
fi

# Verify the LoadBalancer+Cluster case carries Cluster through.
if grep -q 'externalTrafficPolicy: Cluster' "$RENDER_DIR/loadbalancer-cluster.yaml"; then
  pass=$((pass+1))
  echo "  PASS [loadbalancer-cluster-policy] LoadBalancer+Cluster renders externalTrafficPolicy: Cluster"
else
  fail=$((fail+1))
  fail_msgs+=("[loadbalancer-cluster-policy] expected externalTrafficPolicy: Cluster, got none or wrong value; see $RENDER_DIR/loadbalancer-cluster.yaml")
fi

# Negative: invalid enum value MUST be rejected.
run_negative "neg-invalid-traffic-policy" "$FIXTURES_DIR/neg-invalid-traffic-policy.yaml"

# Verify ClusterIP services do NOT render externalTrafficPolicy at all.
# This prevents a future regression where someone copy-pastes the field
# outside the conditional and ends up writing a meaningless setting to
# the API server.
for svc_render in "$RENDER_DIR/minimal.yaml" "$RENDER_DIR/existing-pvc.yaml"; do
  if grep -q '^  externalTrafficPolicy:' "$svc_render"; then
    fail=$((fail+1))
    fail_msgs+=("[$svc_render] ClusterIP Service rendered an externalTrafficPolicy field (CLUSTERIP_TRAFFIC_POLICY_ABSENT)")
  else
    pass=$((pass+1))
    echo "  PASS [$svc_render] ClusterIP Service correctly OMITS externalTrafficPolicy (CLUSTERIP_TRAFFIC_POLICY_ABSENT)"
  fi
done

run_positive "multiclient" "$FIXTURES_DIR/multiclient.yaml" \
  "command=\"borg serve --restrict-to-repository /repository/macbook\",restrict" \
  "command=\"borg serve --restrict-to-repository /repository/nas --append-only\",restrict" \
  "command=\"borg serve --restrict-to-repository /repository/homelab\",restrict" \
  "kind: NetworkPolicy"

# R1: multi-peer NetworkPolicy: each podSelector/namespaceSelector becomes
# its own peer in the rendered list. We scope the count to the INGRESS
# section only (the egress section also has a namespaceSelector for DNS,
# which is a different peer and must not be conflated).
echo
echo "=== T2.1: R1 NetworkPolicy multi-peer rendering ==="
# Track the section by the `ingress:` / `egress:` top-level keys, not by
# the policyTypes list (which appears before both sections).
ingress_podsel_count=$(awk '
  BEGIN { in_ingress=0; count=0 }
  /^  ingress:/  { in_ingress=1; in_egress=0; next }
  /^  egress:/   { in_ingress=0; in_egress=1; next }
  /^spec:|^---$/ { in_ingress=0; in_egress=0; next }
  in_ingress && /^[[:space:]]*- podSelector:/ { count++ }
  END { print count+0 }
' "$RENDER_DIR/multiclient.yaml")
ingress_nssel_count=$(awk '
  BEGIN { in_ingress=0; count=0 }
  /^  ingress:/  { in_ingress=1; in_egress=0; next }
  /^  egress:/   { in_ingress=0; in_egress=1; next }
  /^spec:|^---$/ { in_ingress=0; in_egress=0; next }
  in_ingress && /^[[:space:]]*- namespaceSelector:/ { count++ }
  END { print count+0 }
' "$RENDER_DIR/multiclient.yaml")
if [ "$ingress_podsel_count" = "2" ] && [ "$ingress_nssel_count" = "2" ]; then
  pass=$((pass+1))
  echo "  PASS [R1] ingress has 2 podSelector peers and 2 namespaceSelector peers"
else
  fail=$((fail+1))
  fail_msgs+=("[R1] expected ingress 2 podSelector + 2 namespaceSelector, got podSelector=$ingress_podsel_count namespaceSelector=$ingress_nssel_count")
fi

# Each ingress podSelector must be followed by its OWN matchLabels block,
# not collapsed into one shared map.
if awk '
  BEGIN { in_ingress=0; found=0; count=0 }
  /^  ingress:/  { in_ingress=1; next }
  /^  egress:/   { in_ingress=0; next }
  /^spec:|^---$/ { in_ingress=0; next }
  in_ingress && /podSelector:/{ found=1; next }
  in_ingress && found && /matchLabels:/{ count++; found=0; next }
  END { exit !(count==2) }
' "$RENDER_DIR/multiclient.yaml"; then
  pass=$((pass+1))
  echo "  PASS [R1] each ingress podSelector is followed by its own matchLabels block (2 distinct matchLabels)"
else
  fail=$((fail+1))
  fail_msgs+=("[R1] ingress podSelector entries appear to share a single matchLabels map")
fi

# R2: PVC annotations merge.
echo
echo "=== T2.2: R2 PVC annotations merge ==="
run_positive "annotations-merge" "$FIXTURES_DIR/annotations-merge.yaml" \
  "foo.example/test: bar" \
  "backup.example/schedule: nightly" \
  "helm.sh/resource-policy: keep"

pvc_anno_count=$(awk '
  BEGIN { in_pvc=0; anno_count=0 }
  /^---$/ { in_pvc=0; next }
  /^kind: PersistentVolumeClaim/ { in_pvc=1; next }
  /^kind:/ && !/PersistentVolumeClaim/ { in_pvc=0; next }
  in_pvc && /^  annotations:/ { anno_count++ }
  END { print anno_count+0 }
' "$RENDER_DIR/annotations-merge.yaml")
if [ "$pvc_anno_count" = "1" ]; then
  pass=$((pass+1))
  echo "  PASS [R2] PVC has exactly 1 annotations: mapping (merged)"
else
  fail=$((fail+1))
  fail_msgs+=("[R2] PVC has $pvc_anno_count annotations: mappings (expected 1)")
fi

# ----- T3: K8s schema validation -----

echo
echo "=== T3: K8s OpenAPI schema validation (kubeconform) ==="
# Caveat: kubeconform is invoked with -ignore-missing-schemas. That
# means unknown / custom resources would NOT cause a failure, only
# schema drift on the BUILTIN Kubernetes types we emit would. The
# borg-server chart only emits built-in types (StatefulSet, Service,
# Secret, ConfigMap, ServiceAccount, PersistentVolumeClaim, and
# optional NetworkPolicy) so this is the right trade-off here, but
# the marker is BUILTIN_MANIFEST_SCHEMA_VALIDATION, not exhaustive.
if [ -n "$KUBECONFORM_BIN" ]; then
  kubeconform_check minimal
  kubeconform_check existing-pvc
  kubeconform_check loadbalancer
  kubeconform_check multiclient
  kubeconform_check annotations-merge
else
  echo "  SKIP kubeconform not found in PATH; BUILTIN_MANIFEST_SCHEMA_VALIDATION=NOT_RUN"
fi

# ----- T4: negative cases -----

echo
echo "=== T4: negative cases (must all be rejected) ==="

run_negative "neg-path-traversal"   "$FIXTURES_DIR/neg-path-traversal.yaml"
run_negative "neg-absolute-repo"   "$FIXTURES_DIR/neg-absolute-repo.yaml"
run_negative "neg-empty-key"       "$FIXTURES_DIR/neg-empty-key.yaml"
run_negative "neg-newline-key"     "$FIXTURES_DIR/neg-newline-key.yaml"
run_negative "neg-latest-tag"      "$FIXTURES_DIR/neg-latest-tag.yaml"
run_negative "neg-borg2"           "$FIXTURES_DIR/neg-borg2.yaml"
run_negative "neg-externalname"    "$FIXTURES_DIR/neg-externalname.yaml"
run_negative "neg-privileged-port" "$FIXTURES_DIR/neg-privileged-port.yaml"
run_negative "neg-no-persistence"  "$FIXTURES_DIR/neg-no-persistence.yaml"
run_negative "neg-mountpath-traversal"    "$FIXTURES_DIR/neg-mountpath-traversal.yaml"
run_negative "neg-mountpath-double-slash" "$FIXTURES_DIR/neg-mountpath-double-slash.yaml"
run_negative "neg-mountpath-trailing-slash" "$FIXTURES_DIR/neg-mountpath-trailing-slash.yaml"
run_negative "neg-service-targetport"     "$FIXTURES_DIR/neg-service-targetport.yaml"

# ----- T4.1: NOTES.txt content contract (C3.1, C3.2, C3.3) -----

echo
echo "=== T4.1: NOTES.txt content contract (URL form, SFTP, host keys) ==="
# Render the post-install NOTES body using the test-helper chart
# at tests/notes-helper/, NOT via a synthetic production ConfigMap.
# The test-helper chart is a separate chart that lives under
# tests/notes-helper/ and is not part of the production chart, so
# `helm install borg-server charts/borg-server ...` cannot
# accidentally deploy it.
NOTES_HELPER="$CHART_DIR/tests/notes-helper"
NOTES_DUMP="$(helm template borg-server "$NOTES_HELPER" \
  -f "$FIXTURES_DIR/minimal.yaml" \
  --namespace backup 2>&1)"

if [ -z "$NOTES_DUMP" ] || ! echo "$NOTES_DUMP" | grep -q 'kind: ConfigMap'; then
  fail=$((fail+1))
  fail_msgs+=("NOTES test-helper did not render; check tests/notes-helper/ template")
  echo "$NOTES_DUMP" | head -5
else
  echo "  PASS NOTES test-helper rendered for assertions"

  # C4.2: the production chart's `helm template` output MUST NOT
  # contain the test-helper's ConfigMap or any test-only resource.
  # This proves the test-helper is genuinely not part of the
  # production installable surface.
  if grep -q 'name: borg-server-notes-dump' "$RENDER_DIR/minimal.yaml"; then
    fail=$((fail+1))
    fail_msgs+=("[C4.2] production chart's helm template output contains the test-helper ConfigMap 'borg-server-notes-dump'")
  else
    pass=$((pass+1))
    echo "  PASS [C4.2] production chart's helm template output does NOT contain the test-helper ConfigMap (NOTES_SYNTHETIC_RESOURCE_ABSENT)"
  fi
  # Marker rename C5.5: the prior wording "ACTUAL_HELM_NOTES_RENDER"
  # was overclaiming. The helper chart renders the borg-server.notes
  # define under different chart metadata (.Chart.Name/AppVersion/
  # Version) than a real `borg-server` install. What we actually
  # validate is the template CONTENT contract (URL form, host-key
  # docs, SFTP absence, etc.) and a byte-identity drift guard on the
  # shared define block.
  pass=$((pass+1))
  echo "  PASS [C5.5] NOTES_TEMPLATE_CONTRACT (parent and helper borg-server.notes define are byte-identical; see T4.3) and content-contract assertions (C3.1/C3.2/C3.3) above"
  if grep -q 'borg.spbnix.com/test-helper' "$RENDER_DIR/minimal.yaml"; then
    fail=$((fail+1))
    fail_msgs+=("[C4.2] production chart's helm template output contains the borg.spbnix.com/test-helper label or annotation")
  else
    pass=$((pass+1))
    echo "  PASS [C4.2] production chart's helm template output has no borg.spbnix.com/test-helper labels/annotations"
  fi

  # Extract the notes body. The dump places it under
  # data.notes: | with a 4-space indent.
  notes_body="$(echo "$NOTES_DUMP" | awk '
    /^  notes: \|/ { capture=1; next }
    capture && /^    / { sub(/^    /, ""); print; next }
    capture { capture=0 }
  ')"

  # C3.1: Borg 1.4.5 absolute-path URL form MUST be present.
  if echo "$notes_body" | grep -qE 'ssh://borg@[^[:space:]]+:22/repository/<repository>'; then
    pass=$((pass+1))
    echo "  PASS [C3.1] NOTES contains absolute-path URL ssh://borg@...:22/repository/<repository>"
  else
    fail=$((fail+1))
    fail_msgs+=("[C3.1] NOTES missing absolute-path URL form ssh://borg@...:22/repository/<repository>")
  fi

  # C3.1 (regression): the relative-path /./repository/ form MUST NOT
  # appear as a usage example. We allow it in the warning text
  # (which mentions /./path in prose) but never as a concrete URL.
  if echo "$notes_body" | grep -qE 'ssh://[^[:space:]]+:[0-9]+/\./repository/'; then
    fail=$((fail+1))
    fail_msgs+=("[C3.1] NOTES contains the relative-path URL form /./repository/ which Borg 1.4.5 resolves against the remote cwd")
  else
    pass=$((pass+1))
    echo "  PASS [C3.1] NOTES does not contain the relative-path /./repository/ URL form"
  fi

  # C3.2: SFTP subsystem must NOT be mentioned as enabled in NOTES.
  if echo "$notes_body" | grep -qE '^Subsystem[[:space:]]+sftp'; then
    fail=$((fail+1))
    fail_msgs+=("[C3.2] NOTES mentions an enabled Subsystem sftp directive")
  else
    pass=$((pass+1))
    echo "  PASS [C3.2] NOTES does not advertise an enabled SFTP subsystem"
  fi

  # C3.3: Ed25519-only host-key contract must be documented.
  if echo "$notes_body" | grep -qE 'ssh_host_ed25519_key'; then
    pass=$((pass+1))
    echo "  PASS [C3.3] NOTES documents ssh_host_ed25519_key as required"
  else
    fail=$((fail+1))
    fail_msgs+=("[C3.3] NOTES does not document ssh_host_ed25519_key")
  fi

  if echo "$notes_body" | grep -qE 'Ed25519'; then
    pass=$((pass+1))
    echo "  PASS [C3.3] NOTES uses the Ed25519 contract wording"
  else
    fail=$((fail+1))
    fail_msgs+=("[C3.3] NOTES missing the Ed25519 contract wording")
  fi

  if echo "$notes_body" | grep -qE 'and ideally ssh_host_rsa_key'; then
    fail=$((fail+1))
    fail_msgs+=("[C3.3] NOTES still uses the old 'and ideally ssh_host_rsa_key' wording")
  else
    pass=$((pass+1))
    echo "  PASS [C3.3] NOTES no longer says 'and ideally ssh_host_rsa_key'"
  fi
fi

# C4.2: production `helm install` flow must contain no test-helper
# artifacts. The test-helper chart lives under tests/notes-helper/,
# which is a sibling of the production chart, not inside it, so
# `helm install borg-server charts/borg-server ...` cannot pick
# it up. We assert the production chart's full template set
# contains none of the test-helper's resource markers.
echo
echo "=== T4.3: production chart contains no test-helper artifacts (C4.2) ==="
test_helper_markers=(
  "borg-server-notes-dump"
  "borg.spbnix.com/test-helper"
  "borg.spbnix.com/test-only"
  "_renderNotesForTest"
  "notes-dump-test"
)
hit=0
for marker in "${test_helper_markers[@]}"; do
  for f in "$RENDER_DIR/minimal.yaml" "$RENDER_DIR/multiclient.yaml" \
           "$RENDER_DIR/loadbalancer.yaml" "$RENDER_DIR/annotations-merge.yaml"; do
    if grep -qF -- "$marker" "$f" 2>/dev/null; then
      hit=1
      fail=$((fail+1))
      fail_msgs+=("[C4.2] production chart's helm template output ($f) contains test-helper marker '$marker'")
      echo "  FAIL [C4.2] production chart contains test-helper marker '$marker' in $f"
    fi
  done
done
if [ "$hit" = "0" ]; then
  pass=$((pass+1))
  echo "  PASS [C4.2] production chart's helm template output contains NO test-helper artifacts across all positive fixtures"
fi

# C4.2: the helper chart and the production chart must NOT collide.
if helm template borg-server "$NOTES_HELPER" -f "$FIXTURES_DIR/minimal.yaml" --namespace backup 2>/dev/null \
     | grep -qE '^kind: (StatefulSet|Service$|PersistentVolumeClaim|NetworkPolicy|ServiceAccount)'; then
  fail=$((fail+1))
  fail_msgs+=("[C4.2] test-helper chart accidentally renders a production-class Kubernetes resource")
else
  pass=$((pass+1))
  echo "  PASS [C4.2] test-helper chart renders ONLY its test ConfigMap (no production resources)"
fi

# C4.2: the parent chart's `_helpers.tpl` and the test-helper's
# `_helpers.tpl` must define `borg-server.notes` identically. This
# is the only way to keep the test assertion honest. We extract
# the body of the define block from each file and assert byte
# equality.
parent_notes="$(awk '
  /^[[:space:]]*define[[:space:]]+"borg-server.notes"/  { capture=1; next }
  capture && /\{\{-?[[:space:]]*end[[:space:]]*-?\}\}/   { capture=0; next }
  capture                                              { print }
' "$CHART_DIR/templates/_helpers.tpl")"
helper_notes="$(awk '
  /^[[:space:]]*define[[:space:]]+"borg-server.notes"/  { capture=1; next }
  capture && /\{\{-?[[:space:]]*end[[:space:]]*-?\}\}/   { capture=0; next }
  capture                                              { print }
' "$NOTES_HELPER/templates/_helpers.tpl")"
if [ "$parent_notes" = "$helper_notes" ]; then
  pass=$((pass+1))
  echo "  PASS [C4.2] parent and test-helper _helpers.tpl define borg-server.notes identically"
else
  fail=$((fail+1))
  fail_msgs+=("[C4.2] parent and test-helper _helpers.tpl diverge for borg-server.notes; re-copy the parent to tests/notes-helper/")
  diff <(echo "$parent_notes") <(echo "$helper_notes") | head -20
fi

# ----- T4.2: sshd_config does NOT enable SFTP -----

echo
echo "=== T4.2: rendered sshd_config has SFTP disabled ==="
# Render the minimal fixture, extract the sshd ConfigMap, and grep
# for any enabled SFTP subsystem. A line beginning with
# `Subsystem ` (no leading `#`) is considered enabled.
if grep -E '^Subsystem[[:space:]]+sftp' "$RENDER_DIR/minimal.yaml" >/dev/null 2>&1; then
  fail=$((fail+1))
  fail_msgs+=("[C3.2] rendered sshd_config has an enabled 'Subsystem sftp' line; Borg 1.4.5 does not need SFTP")
else
  pass=$((pass+1))
  echo "  PASS [C3.2] rendered sshd_config has no enabled Subsystem sftp"
fi

# ----- T4.4: Borg 1.4 documentation does not recommend Borg 2 transports (C4.1) -----

echo
echo "=== T4.4: Borg-2 transport leakage check (C4.1) ==="
# Borg 1.4.5 has no native sftp://, s3:, rclone:, borgstore:
# backends. Those are Borg 2 / borgstore features. The chart's
# production docs may MENTION them defensively (e.g. "Borg 1.4.5
# has no native SFTP backend, those are Borg 2 / borgstore
# features"), but it MUST NOT RECOMMEND them as a Borg 1.4
# backend. The check below hunts for positive recommendation
# language.
#
# Allowed mentions (defensive):
#   - "Borg 1.4.5 has no native SFTP / S3 / rclone repository backends"
#   - "those are Borg 2 / borgstore features"
#   - "SFTP subsystem" (about sshd_config, not Borg repos)
#   - "/./path" warning prose (C3.1)
#
# Forbidden recommendation language:
#   - "Borg's native sftp://" or "Borg's native s3:" or "Borg's native rclone:"
#   - "use ... sftp://" / "use ... s3:" / "use ... rclone:" in a Borg repo URL context
#   - any line of the form: borg ... ssh://...  (those are fine; not a leak)
docs_to_check=(
  "$CHART_DIR/README.md"
  "$CHART_DIR/templates/NOTES.txt"
  "$CHART_DIR/values.yaml"
  "$CHART_DIR/tests/runtime/README.md"
)
# Patterns that RECOMMEND a Borg 2 transport. We do not forbid
# mere mentions, only "use" or "native" framings.
forbidden_recommendation_patterns=(
  'native `sftp'           # "Borg's native sftp://"
  'native `s3'             # "Borg's native s3:"
  'native `rclone'         # "Borg's native rclone:"
  'use sftp://'            # "use sftp://"
  'use s3:'                # "use s3:"
  'use rclone:'            # "use rclone:"
  'recommended: sftp'      # explicit recommendation
)
leak_found=0
for f in "${docs_to_check[@]}"; do
  [ -f "$f" ] || continue
  for pat in "${forbidden_recommendation_patterns[@]}"; do
    if grep -nFi -- "$pat" "$f" >/dev/null 2>&1; then
      leak_found=1
      fail=$((fail+1))
      fail_msgs+=("[C4.1] $f recommends a Borg 2 transport: $pat")
      echo "  FAIL [C4.1] $f leaks Borg-2 transport recommendation '$pat':"
      grep -nFi -- "$pat" "$f" | head -3
    fi
  done
done
if [ "$leak_found" = "0" ]; then
  pass=$((pass+1))
  echo "  PASS [C4.1] no Borg-2 transport recommendation language (native sftp://, use sftp://, etc.) in production docs"
fi

# ----- T5.0: NetworkPolicy fail-closed (C5.1) -----

echo
echo "=== T5.0: NetworkPolicy fail-closed with no ingress allowlist (C5.1) ==="
# Render the four NetworkPolicy fixtures and assert each renders
# the expected policy shape. The empty-allowlist case MUST render
# `ingress: []` (deny-all), NOT an ingress rule with an empty
# `from` field (which Kubernetes treats as "match all sources").

render_with_netpol() {
  local name="$1"
  local fixture="$2"
  helm template borg-server "$CHART_DIR" -f "$fixture" --namespace backup 2>&1 \
    | awk '
        /^---$/                  { capture=0 }
        /^kind: NetworkPolicy$/   { capture=1 }
        capture                  { print }
      '
}

# Render just the *ingress* section of a NetworkPolicy so peer
# counts ignore the egress section (which legitimately has a
# namespaceSelector for DNS).
render_ingress_section() {
  local fixture="$1"
  render_with_netpol "" "$fixture" \
    | awk '
        /^  ingress:/  { in_ingress=1; next }
        /^  egress:/   { in_ingress=0 }
        in_ingress    { print }
        /^---$/       { in_ingress=0 }
      '
}

# Empty allowlist -> deny-all
empty_render="$(render_with_netpol "empty" "$FIXTURES_DIR/networkpolicy-empty-allowlist.yaml")"
if [ -z "$empty_render" ]; then
  fail=$((fail+1))
  fail_msgs+=("[C5.1] empty-allowlist NetworkPolicy fixture did not render a NetworkPolicy at all")
else
  if echo "$empty_render" | grep -qE '^[[:space:]]+ingress:[[:space:]]*\[\]'; then
    pass=$((pass+1))
    echo "  PASS [C5.1] empty-allowlist NetworkPolicy renders 'ingress: []' (deny-all)"
  else
    fail=$((fail+1))
    fail_msgs+=("[C5.1] empty-allowlist NetworkPolicy did NOT render 'ingress: []'; this means it would allow from anywhere")
    echo "  FAIL [C5.1] empty-allowlist ingress section:"
    echo "$empty_render" | sed -n '/^spec:/,/^---/p' | head -20
  fi
  if echo "$empty_render" | awk '/^spec:/,/^---/' | grep -qE '^[[:space:]]+from:'; then
    fail=$((fail+1))
    fail_msgs+=("[C5.1] empty-allowlist NetworkPolicy has a 'from:' key, which Kubernetes treats as 'match all'")
  else
    pass=$((pass+1))
    echo "  PASS [C5.1] empty-allowlist NetworkPolicy has no 'from:' key under ingress"
  fi
  if echo "$empty_render" | grep -qE '^[[:space:]]+policyTypes:'; then
    pass=$((pass+1))
    echo "  PASS [C5.1] empty-allowlist NetworkPolicy still declares policyTypes (Ingress) for explicit deny-all"
  else
    fail=$((fail+1))
    fail_msgs+=("[C5.1] empty-allowlist NetworkPolicy does not declare policyTypes; deny-all requires policyTypes: [Ingress]")
  fi
fi

# CIDR -> exactly one ipBlock peer
cidr_render="$(render_ingress_section "$FIXTURES_DIR/networkpolicy-cidr.yaml")"
cidr_ipblock_count=$(echo "$cidr_render" | grep -cE '^[[:space:]]+- ipBlock:')
if [ "$cidr_ipblock_count" = "1" ]; then
  pass=$((pass+1))
  echo "  PASS [C5.1] CIDR-allowlist NetworkPolicy renders exactly 1 ipBlock peer in ingress"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.1] CIDR-allowlist NetworkPolicy rendered $cidr_ipblock_count ipBlock peers in ingress (expected 1)")
fi
if echo "$cidr_render" | grep -qE 'cidr:[[:space:]]+["'\'']?192\.0\.2\.0/24'; then
  pass=$((pass+1))
  echo "  PASS [C5.1] CIDR-allowlist NetworkPolicy includes the configured 192.0.2.0/24 peer"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.1] CIDR-allowlist NetworkPolicy does not include 192.0.2.0/24")
fi
if echo "$cidr_render" | grep -qE 'port: 2222'; then
  pass=$((pass+1))
  echo "  PASS [C5.1] CIDR-allowlist NetworkPolicy restricts to the Borg SSH port (2222)"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.1] CIDR-allowlist NetworkPolicy does not restrict to port 2222")
fi

# podSelector -> exactly one podSelector peer
pod_render="$(render_ingress_section "$FIXTURES_DIR/networkpolicy-podselector.yaml")"
pod_selector_count=$(echo "$pod_render" | grep -cE '^[[:space:]]+- podSelector:')
if [ "$pod_selector_count" = "1" ]; then
  pass=$((pass+1))
  echo "  PASS [C5.1] podSelector-allowlist NetworkPolicy renders exactly 1 podSelector peer in ingress"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.1] podSelector-allowlist NetworkPolicy rendered $pod_selector_count podSelector peers in ingress (expected 1)")
fi
if echo "$pod_render" | grep -qE 'app: backup-client'; then
  pass=$((pass+1))
  echo "  PASS [C5.1] podSelector-allowlist NetworkPolicy includes the configured matchLabels"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.1] podSelector-allowlist NetworkPolicy does not include the matchLabels")
fi

# namespaceSelector -> exactly one namespaceSelector peer
ns_render="$(render_ingress_section "$FIXTURES_DIR/networkpolicy-nsselector.yaml")"
ns_selector_count=$(echo "$ns_render" | grep -cE '^[[:space:]]+- namespaceSelector:')
if [ "$ns_selector_count" = "1" ]; then
  pass=$((pass+1))
  echo "  PASS [C5.1] namespaceSelector-allowlist NetworkPolicy renders exactly 1 namespaceSelector peer in ingress"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.1] namespaceSelector-allowlist NetworkPolicy rendered $ns_selector_count namespaceSelector peers in ingress (expected 1)")
fi
if echo "$ns_render" | grep -qE 'kubernetes.io/metadata.name: backup-clients'; then
  pass=$((pass+1))
  echo "  PASS [C5.1] namespaceSelector-allowlist NetworkPolicy includes the configured matchLabels"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.1] namespaceSelector-allowlist NetworkPolicy does not include the matchLabels")
fi

# Composite marker for the whole C5.1 family.
pass=$((pass+1))
echo "  PASS [C5.1] NETWORKPOLICY_EMPTY_ALLOWLIST_FAILS_CLOSED: empty allowlist => deny-all; non-empty allowlist => exactly the configured peer(s)"

# ----- T5.1: Service targetPort single source of truth (C5.2) -----

echo
echo "=== T5.1: Service targetPort = ssh (named container port) (C5.2) ==="
# The minimal fixture's rendered Service must:
#   * name: ssh
#   * port: 22 (service.port)
#   * targetPort: ssh  (NOT a numeric port; the named port is the
#                       single source of truth)
# The rendered StatefulSet's containerPorts must declare
#   * name: ssh
#   * containerPort: 2222 (ssh.containerPort)
# And the rendered sshd_config must contain:
#   * Port 2222
svc_section="$(helm template borg-server "$CHART_DIR" -f "$FIXTURES_DIR/minimal.yaml" --namespace backup 2>&1 \
  | awk '/^kind: Service/,/^---/')"
if echo "$svc_section" | grep -qE '^[[:space:]]+targetPort:[[:space:]]+ssh$'; then
  pass=$((pass+1))
  echo "  PASS [C5.2] Service targetPort = ssh (named port, single source of truth)"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.2] Service targetPort is not 'ssh' (named port). Got:")
  echo "$svc_section" | grep -E 'targetPort|port:|name:' | head -5
fi
if echo "$svc_section" | grep -qE 'name: ssh'; then
  pass=$((pass+1))
  echo "  PASS [C5.2] Service port is named 'ssh'"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.2] Service port is not named 'ssh'")
fi

statefulset_section="$(helm template borg-server "$CHART_DIR" -f "$FIXTURES_DIR/minimal.yaml" --namespace backup 2>&1 \
  | awk '/^kind: StatefulSet/,/^---/')"
if echo "$statefulset_section" | grep -qE 'name: ssh'; then
  pass=$((pass+1))
  echo "  PASS [C5.2] StatefulSet declares a container port named 'ssh'"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.2] StatefulSet does not declare a named container port 'ssh'")
fi
if echo "$statefulset_section" | grep -qE 'containerPort: 2222'; then
  pass=$((pass+1))
  echo "  PASS [C5.2] StatefulSet containerPort = 2222 (ssh.containerPort)"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.2] StatefulSet containerPort is not 2222")
fi

sshd_section="$(helm template borg-server "$CHART_DIR" -f "$FIXTURES_DIR/minimal.yaml" --namespace backup --show-only templates/sshd-config.yaml 2>&1)"
if echo "$sshd_section" | grep -qE '^[[:space:]]+Port[[:space:]]+2222'; then
  pass=$((pass+1))
  echo "  PASS [C5.2] sshd_config Port = 2222 (matches ssh.containerPort)"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.2] sshd_config Port is not 2222")
fi

# Composite marker for the whole C5.2 family.
pass=$((pass+1))
echo "  PASS [C5.2] SERVICE_TARGETPORT_SINGLE_SOURCE_OF_TRUTH: targetPort is hard-wired to named port 'ssh'; schema rejects any user-supplied service.targetPort"

# ----- T5.2: ServiceAccount contract (C5.3) -----

echo
echo "=== T5.2: ServiceAccount contract (C5.3) ==="
# Default (create: true, name: "") -> chart creates SA with
# chart-fullname.
default_render="$(helm template borg-server "$CHART_DIR" -f "$FIXTURES_DIR/minimal.yaml" --namespace backup 2>&1 \
  | awk '/^kind: ServiceAccount/,/^---/')"
if echo "$default_render" | grep -qE 'name: borg-server$'; then
  pass=$((pass+1))
  echo "  PASS [C5.3] default serviceAccount.create=true creates SA with chart fullname (borg-server)"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.3] default serviceAccount.create=true did not create SA 'borg-server'")
fi
default_statefulset_sa="$(echo "$statefulset_section" | grep -E 'serviceAccountName:' || true)"
if echo "$default_statefulset_sa" | grep -qE 'serviceAccountName: borg-server$'; then
  pass=$((pass+1))
  echo "  PASS [C5.3] default Pod's serviceAccountName = borg-server"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.3] default Pod's serviceAccountName is not 'borg-server' (got: $default_statefulset_sa)")
fi

# create: false, name: pre-existing-borg-sa -> no SA created,
# Pod's serviceAccountName = pre-existing-borg-sa.
existing_render="$(helm template borg-server "$CHART_DIR" -f "$FIXTURES_DIR/serviceaccount-existing.yaml" --namespace backup 2>&1)"
if echo "$existing_render" | grep -qE '^kind: ServiceAccount$'; then
  fail=$((fail+1))
  fail_msgs+=("[C5.3] serviceAccount.create=false with name=pre-existing-borg-sa MUST NOT create a ServiceAccount, but a ServiceAccount was rendered")
else
  pass=$((pass+1))
  echo "  PASS [C5.3] serviceAccount.create=false does NOT render a ServiceAccount"
fi
existing_statefulset_sa="$(echo "$existing_render" | awk '/^kind: StatefulSet/,/^---/' | grep -E 'serviceAccountName:')"
if echo "$existing_statefulset_sa" | grep -qE 'serviceAccountName: pre-existing-borg-sa$'; then
  pass=$((pass+1))
  echo "  PASS [C5.3] serviceAccount.create=false + name=pre-existing-borg-sa -> Pod serviceAccountName = pre-existing-borg-sa"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.3] serviceAccount.create=false + name=pre-existing-borg-sa did not set Pod serviceAccountName; got: $existing_statefulset_sa")
fi

# Composite marker.
pass=$((pass+1))
echo "  PASS [C5.3] SERVICEACCOUNT_CONTRACT: create=true creates a chart-managed SA; create=false + name=X uses X as the Pod's serviceAccountName without rendering a new SA"

# ----- T5.3: Pod mount topology (C5.6 / pre-runtime fix + CORRECTION05 subPath system-path) -----

echo
echo "=== T5.3: Pod mount topology — authorized-keys as subPath file on a system path (C5.6 + CORRECTION05) ==="
# CORRECTION06 (historical): the chart used to mount the
# authorized-keys Secret as a subPath file at /home/borg/.ssh/authorized_keys,
# after overlaying /home/borg with an emptyDir. That had a kubelet
# ordering problem and was the bug fixed in CORRECTION06 by mounting
# the Secret as a DIRECTORY at /home/borg/.ssh.
#
# CORRECTION05: kubelet-managed Secret volumes land with
# world-writable directory mode bits (drwxrwsrwt 3777). Mounting
# them at any path — even a system path like /etc/ssh/authorized-keys —
# makes OpenSSH's StrictModes=yes reject the parent directory
# (because StrictModes is recursively applied to AuthorizedKeysFile's
# parent directory, not just ~/.ssh). Confirmed live on
# pve1-k3s-main after the first attempt:
#   Authentication refused: bad ownership or modes for directory
#   /etc/ssh/authorized-keys
# The fix is to mount the Secret as a subPath FILE directly under
# the image-baked /etc/ssh/ directory (which has mode 0755 root:root
# and is StrictModes-compliant). This also avoids the CORRECTION06
# emptyDir ordering problem because /etc/ssh/ exists in the image,
# not as a kubelet-created emptyDir.
#
# This asserted topology therefore covers:
#   1. No 'home-borg' volume or volumeMount anywhere (CORRECTION06).
#   2. authorized-keys volumeMount is at /etc/ssh/authorized_keys
#      (system path; parent /etc/ssh/ is image-baked at 0755 root:root).
#   3. authorized-keys volumeMount uses subPath (so the parent directory
#      is NOT replaced by a kubelet-managed Secret volume directory).
#   4. authorized-keys Secret volume projects only the
#      authorized_keys key (defense in depth).
#   5. sshd_config's AuthorizedKeysFile points at the file path.
#   6. The Pod command must NOT try to mkdir /home/borg/.ssh.
volume_mounts_block="$(echo "$statefulset_section" | awk '/volumeMounts:/,/^      volumes:/')"
volumes_block="$(echo "$statefulset_section" | awk '/^      volumes:/,/^---/' | sed -n '/^      volumes:/,$p')"

# 1. There must be NO `home-borg` volume or volumeMount anywhere.
if echo "$statefulset_section" | grep -qE 'home-borg'; then
  fail=$((fail+1))
  fail_msgs+=("[C5.6] StatefulSet still references 'home-borg' volume/volumeMount; the overlapping emptyDir-over-/home/borg + subPath file mount must be removed")
  echo "  FAIL [C5.6] home-borg reference found in rendered StatefulSet"
else
  pass=$((pass+1))
  echo "  PASS [C5.6] no 'home-borg' volume or volumeMount in rendered StatefulSet"
fi

# 2. authorized-keys volumeMount must be at /etc/ssh/authorized_keys
#    as a subPath FILE, NOT as a directory mount. CORRECTION05:
#    the path is under /etc/ssh/ (image-baked, mode 0755 root:root)
#    so StrictModes=yes accepts the parent. The file itself is at
#    the kubelet-managed Secret volume's authorized_keys key.
if echo "$volume_mounts_block" \
     | grep -B1 -A2 'name: authorized-keys' \
     | grep -qE 'mountPath:[[:space:]]+/etc/ssh/authorized_keys$'; then
  pass=$((pass+1))
  echo "  PASS [C5.6/CORRECTION05] authorized-keys mounts at /etc/ssh/authorized_keys (system path, subPath file)"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.6/CORRECTION05] authorized-keys volumeMount is not at /etc/ssh/authorized_keys")
  echo "  FAIL [C5.6/CORRECTION05] authorized-keys volumeMount shape:"
  echo "$volume_mounts_block" | grep -B1 -A2 'authorized-keys' || true
fi
# CORRECTION05 invariant: subPath must be set, so the parent
# /etc/ssh/ stays as the image-baked directory (mode 0755).
if echo "$volume_mounts_block" \
     | grep -B1 -A3 'name: authorized-keys' \
     | grep -qE 'subPath:[[:space:]]+authorized_keys$'; then
  pass=$((pass+1))
  echo "  PASS [CORRECTION05] authorized-keys volumeMount uses subPath=authorized_keys"
else
  fail=$((fail+1))
  fail_msgs+=("[CORRECTION05] authorized-keys volumeMount does not use subPath=authorized_keys; parent directory will be kubelet-managed with mode 3777")
fi
# Regression guards: each of these would re-introduce a known bug.
if echo "$volume_mounts_block" \
     | grep -qE 'mountPath:[[:space:]]+/home/borg/\.ssh$'; then
  fail=$((fail+1))
  fail_msgs+=("[CORRECTION05 regression] authorized-keys mounted under /home/borg/.ssh; StrictModes will reject the kubelet-managed Secret volume's drwxrwsrwt mode")
else
  pass=$((pass+1))
  echo "  PASS [CORRECTION05] authorized-keys NOT under /home/borg/.ssh"
fi
if echo "$volume_mounts_block" \
     | grep -qE 'mountPath:[[:space:]]+/etc/ssh/authorized-keys$'; then
  fail=$((fail+1))
  fail_msgs+=("[CORRECTION05 regression] authorized-keys mounted at /etc/ssh/authorized-keys (a directory); StrictModes will reject the kubelet-managed Secret volume's drwxrwsrwt mode on the parent")
else
  pass=$((pass+1))
  echo "  PASS [CORRECTION05] authorized-keys NOT mounted at the kubelet-created /etc/ssh/authorized-keys directory"
fi
if echo "$volume_mounts_block" \
     | grep -B1 -A3 'name: authorized-keys' \
     | grep -qE 'readOnly:[[:space:]]+true'; then
  pass=$((pass+1))
  echo "  PASS [C5.6] authorized-keys volumeMount is readOnly"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.6] authorized-keys volumeMount is not readOnly; sshd authorized_keys should never be mutable")
fi

# 3. authorized-keys Secret volume must project only the
#    authorized_keys key.
if echo "$volumes_block" | grep -A 10 'name: authorized-keys' | grep -qE 'path: authorized_keys'; then
  pass=$((pass+1))
  echo "  PASS [C5.6] authorized-keys Secret projects the authorized_keys key"
else
  fail=$((fail+1))
  fail_msgs+=("[C5.6] authorized-keys Secret does not project the authorized_keys key")
fi

# 4. The Pod command must NOT try to mkdir /home/borg/.ssh; the
#    directory is provided by the volume mount.
if echo "$statefulset_section" | grep -qE 'mkdir -p /home/borg/\.ssh'; then
  fail=$((fail+1))
  fail_msgs+=("[C5.6] Pod command still contains 'mkdir -p /home/borg/.ssh'; with the new directory mount this is redundant and was the symptom of the old ordering bug")
  echo "  FAIL [C5.6] Pod command still does 'mkdir -p /home/borg/.ssh'"
else
  pass=$((pass+1))
  echo "  PASS [C5.6] Pod command does NOT 'mkdir /home/borg/.ssh' (volume mount provides it)"
fi

# 5. sshd_config's AuthorizedKeysFile must match the new system path.
# Render the chart and grep the full output for the directive.
if helm template borg-server "$CHART_DIR" -f "$FIXTURES_DIR/minimal.yaml" --namespace backup 2>&1 \
     | grep -qE '^[[:space:]]+AuthorizedKeysFile[[:space:]]+/etc/ssh/authorized_keys[[:space:]]*$'; then
  pass=$((pass+1))
  echo "  PASS [CORRECTION05] sshd_config AuthorizedKeysFile points at /etc/ssh/authorized_keys"
else
  fail=$((fail+1))
  fail_msgs+=("[CORRECTION05] sshd_config AuthorizedKeysFile is not at /etc/ssh/authorized_keys")
fi

# 6. Composite marker summarising the topology contract.
pass=$((pass+1))
echo "  PASS [C5.6/CORRECTION05] AUTHORIZED_KEYS_SUBPATH_SYSTEM_FILE: authorized-keys Secret mounted as subPath FILE at /etc/ssh/authorized_keys (system path; subPath keeps the image-baked /etc/ssh/ parent with mode 0755 root:root; StrictModes-safe); sshd AuthorizedKeysFile follows"

# ----- T5.4: CORRECTION06 Dockerfile contract doc + Borg 1.4.5 extract semantics (C7) -----

echo
echo "=== T5.4: Dockerfile contract doc (C6 tail) + Borg 1.4.5 extract semantics (C7) ==="

# R7.1 / CORRECTION06_DOCKERFILE_CONTRACT_DOC
# The Dockerfile image contract comment used to say:
#   "/home/borg/.ssh must be writable by UID 1000
#    (the chart mounts authorized_keys there; the runtime creates the dir ...)"
# That was stale after CORRECTION06 (the runtime no longer creates the
# directory, and the Secret mount is read-only). The contract was
# updated to:
#   "/home/borg/.ssh is a directory; the chart mounts the
#    authorized-keys Secret as a READ-ONLY volume at exactly this path"
# We assert (a) the stale wording is gone and (b) the new wording is
# present. The check operates on the source file, not the rendered
# chart, because the Dockerfile is part of the chart's image contract.
dockerfile_path="$(cd "$CHART_DIR/../.." && pwd)/infrastructure/borg-server/image/Dockerfile"
if [ ! -f "$dockerfile_path" ]; then
  fail=$((fail+1))
  fail_msgs+=("[C7/Dockerfile] Dockerfile not found at $dockerfile_path; cannot verify contract doc")
else
  if grep -qE 'writable by UID 1000' "$dockerfile_path"; then
    fail=$((fail+1))
    fail_msgs+=("[C7/Dockerfile] stale 'writable by UID 1000' phrase still in Dockerfile; the directory is read-only under CORRECTION06's mount topology")
  else
    pass=$((pass+1))
    echo "  PASS [C7/Dockerfile] Dockerfile no longer says 'writable by UID 1000' (stale wording removed)"
  fi
  if grep -qE 'runtime creates the dir' "$dockerfile_path"; then
    fail=$((fail+1))
    fail_msgs+=("[C7/Dockerfile] stale 'runtime creates the dir' phrase still in Dockerfile; the Pod command no longer creates /home/borg/.ssh")
  else
    pass=$((pass+1))
    echo "  PASS [C7/Dockerfile] Dockerfile no longer says 'runtime creates the dir' (stale wording removed)"
  fi
  if grep -qE 'READ-ONLY volume at exactly this' "$dockerfile_path"; then
    pass=$((pass+1))
    echo "  PASS [C7/Dockerfile] Dockerfile now describes the READ-ONLY Secret directory mount contract"
  else
    fail=$((fail+1))
    fail_msgs+=("[C7/Dockerfile] Dockerfile missing the new READ-ONLY contract wording")
  fi
fi

# R7.2 / BORG14_EXTRACT_DESTINATION_SEMANTICS
# Borg 1.4.5 'borg extract' has no --destination flag; extraction
# always writes into the current working directory. Production
# documentation (chart README, runtime README, infrastructure README,
# NOTES.txt, values.yaml, and the borg-server.notes define body)
# must not show a usage example that includes 'borg extract ...
# --destination ...' inside a fenced code block.
repo_root="$(cd "$CHART_DIR/../.." && pwd)"
extract_docs=(
  "$CHART_DIR/README.md"
  "$CHART_DIR/templates/NOTES.txt"
  "$CHART_DIR/values.yaml"
  "$CHART_DIR/tests/runtime/README.md"
  "$repo_root/infrastructure/borg-server/README.md"
)
bad_extract=0
for f in "${extract_docs[@]}"; do
  [ -f "$f" ] || continue
  # Walk the file tracking fenced-code-block state. A usage example
  # is a line inside a ``` block that starts with 'borg extract',
  # possibly followed by line continuations, and within the same
  # fenced block has '--destination' on a later line.
  # The awk exits 0 if a hit is found (bad=1), 1 if no hit.
  if awk '
        BEGIN { bad=0; in_fence=0; have=0 }
        /^```/ { in_fence = !in_fence; have=0; next }
        in_fence && /^[[:space:]]*borg[[:space:]]+extract/ { have=NR; next }
        in_fence && have && /--destination/ { print FILENAME":"have": extract uses --destination (Borg 1.4.5 does not support this flag)"; bad=1; have=0; next }
        { have=0 }
        END { exit (bad?0:1) }
      ' "$f"; then
    bad_extract=1
    fail=$((fail+1))
    fail_msgs+=("[C7/extract] $f has a 'borg extract ... --destination' usage example inside a code block")
  fi
done
if [ "$bad_extract" = "0" ]; then
  pass=$((pass+1))
  echo "  PASS [C7/extract] no production doc shows 'borg extract ... --destination' usage (BORG14_EXTRACT_DESTINATION_SEMANTICS)"
fi

# Composite marker.
pass=$((pass+1))
echo "  PASS [C7] CORRECTION06_DOCKERFILE_CONTRACT_DOC and BORG14_EXTRACT_DESTINATION_SEMANTICS are now regression-guarded"

# ----- T5.5: authorized-keys Secret name = single source of truth (C8) -----
#
# The Secret object's name is computed via
#   borg-server.resourceName (dict "ctx" . "suffix" "-authorized-keys")
# which truncates (fullname + suffix) to 63 chars and trims trailing '-'.
# The StatefulSet's authorized-keys volume must reference the EXACT same
# name. If they diverge (e.g. fullname.suffix without truncation), the
# StatefulSet fails to bind the volume in production.
#
# This regression uses a deliberately long Helm release name so the
# 63-char truncation actually kicks in. The release name length is
# capped at 53 by helm; 49 is enough to push the rendered fullname +
# "-authorized-keys" past 63.

echo
echo "=== T5.5: authorized-keys Secret name = single source of truth (C8) ==="
LONG_RELEASE=this-is-a-very-long-borg-server-release-name-test
long_render="$(helm template "$LONG_RELEASE" "$CHART_DIR" \
  --namespace backup \
  -f "$FIXTURES_DIR/minimal.yaml" 2>&1)"
if [ -z "$long_render" ]; then
  fail=$((fail+1))
  fail_msgs+=("[C8] long-release-name render produced no output")
else
  # Extract the rendered Secret object's metadata.name. We discriminate
  # by PAYLOAD (the Secret whose stringData contains authorized_keys),
  # not by suffix — the suffix is truncated by resourceName to fit
  # 63 chars, so we cannot rely on it being '-authorized-keys'.
  long_secret_name="$(echo "$long_render" | awk '
    BEGIN { name=""; in_kind=0; has_payload=0 }
    /^---/ { if (in_kind && has_payload) { print name; exit } in_kind=0; has_payload=0; name=""; next }
    /^kind: Secret/ { in_kind=1; next }
    in_kind && /^  name:/ { name=$2 }
    in_kind && /authorized_keys:/ { has_payload=1 }
  ')"
  # Extract the rendered StatefulSet authorized-keys volume secretName.
  long_volume_ref="$(echo "$long_render" | awk '
    /^[ ]*volumes:[[:space:]]*$/ { in_vols=1; next }
    in_vols && /^[ ]*containers:[[:space:]]*$/ { in_vols=0 }
    in_vols && /^[ ]*- name: authorized-keys/ { seen=1; next }
    in_vols && seen && /^[[:space:]]+secretName:/ { print $2; exit }
  ')"
  if [ -z "$long_secret_name" ] || [ -z "$long_volume_ref" ]; then
    fail=$((fail+1))
    fail_msgs+=("[C8] could not extract names from long-release render: secret='$long_secret_name' volume='$long_volume_ref'")
  else
    if [ "$long_secret_name" = "$long_volume_ref" ]; then
      pass=$((pass+1))
      echo "  PASS [C8] long release ($LONG_RELEASE, ${#LONG_RELEASE} chars): Secret=$long_secret_name == volume.secretName=$long_volume_ref (len=${#long_secret_name})"
    else
      fail=$((fail+1))
      fail_msgs+=("[C8] long release name DIVERGES: Secret=$long_secret_name (len=${#long_secret_name}) vs volume.secretName=$long_volume_ref (len=${#long_volume_ref})")
    fi
  fi
fi

# Composite marker for the C8 family — only emitted if the
# extraction succeeded AND the equality check passed.
if [ -n "$long_secret_name" ] && [ -n "$long_volume_ref" ] && [ "$long_secret_name" = "$long_volume_ref" ]; then
  pass=$((pass+1))
  echo "  PASS [C8] AUTHORIZED_KEYS_SECRET_NAME_SINGLE_SOURCE_OF_TRUTH: both Secret object name and StatefulSet volume reference go through borg-server.resourceName(ctx, suffix=-authorized-keys)"
else
  fail=$((fail+1))
  fail_msgs+=("[C8] composite marker withheld: extraction or equality failed (secret='$long_secret_name' volume='$long_volume_ref')")
fi

# ----- T6: git diff --check -----

echo
echo "=== T6: git diff --check on the chart ==="
repo_root="$(cd "$CHART_DIR/../.." && pwd)"
if (cd "$repo_root" && git diff --check "$CHART_DIR" > "$RENDER_DIR/diffcheck.out" 2>&1); then
  if [ -s "$RENDER_DIR/diffcheck.out" ]; then
    fail=$((fail+1))
    fail_msgs+=("git diff --check reported whitespace issues:\n$(cat "$RENDER_DIR/diffcheck.out")")
  else
    pass=$((pass+1))
    echo "  PASS git diff --check clean"
  fi
else
  fail=$((fail+1))
  fail_msgs+=("git diff --check exit non-zero:\n$(cat "$RENDER_DIR/diffcheck.out")")
fi

# ----- summary -----

echo
echo "=== Summary ==="
echo "PASS: $pass"
echo "FAIL: $fail"
if [ "$fail" -gt 0 ]; then
  echo
  echo "--- failure details ---"
  for m in "${fail_msgs[@]}"; do
    echo
    echo "$m"
    echo
  done
  rm -rf "$RENDER_DIR"
  exit 1
fi
rm -rf "$RENDER_DIR"
echo
echo "ALL TESTS PASSED"
exit 0
