#!/usr/bin/env bash
# verify_arc_harbor_ca_mount.sh
# Verifies that the SPbNIX Harbor CA is correctly mounted into the ARC DinD sidecar.
#
# This script checks:
# 1. The spbnix-k8s-docker runner scale-set values contain a volume referencing spbnix-harbor-ca.
# 2. The dind container mounts that volume at /etc/docker/certs.d/harbor-pve1.spbnix.local/ca.crt.
# 3. The mount uses subPath: ca.crt.
# 4. The mount is readOnly: true.
# 5. No insecure registry configuration is introduced.
# 6. No --insecure-skip-tls-verify workaround is introduced.
#
# Usage:
#   ./scripts/verify_arc_harbor_ca_mount.sh [--verbose]
#
# Exit codes:
#   0 - All checks passed
#   1 - One or more checks failed

set -euo pipefail

VERBOSE="${VERBOSE:-0}"
if [[ "${1:-}" == "--verbose" ]]; then
  VERBOSE=1
fi

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

HELM_RELEASE_FILE="infrastructure/github-actions-runner/runner-scale-set-docker-helm-release.yaml"
HARBOR_HOST="harbor-pve1.spbnix.local"
CA_SECRET="spbnix-harbor-ca"
CA_PATH="/etc/docker/certs.d/${HARBOR_HOST}/ca.crt"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

PASS_COUNT=0
FAIL_COUNT=0

pass() {
  echo -e "${GREEN}✓ PASS:${NC} $1"
  PASS_COUNT=$((PASS_COUNT + 1))
}

fail() {
  echo -e "${RED}✗ FAIL:${NC} $1"
  FAIL_COUNT=$((FAIL_COUNT + 1))
}

warn() {
  echo -e "${YELLOW}⚠ WARN:${NC} $1"
}

info() {
  if [[ "$VERBOSE" == "1" ]]; then
    echo -e "  INFO: $1"
  fi
}

echo "========================================"
echo "ARC Harbor CA Mount Verification"
echo "========================================"
echo

# Check 1: HelmRelease file exists
echo "--- File Existence ---"
if [[ -f "$HELM_RELEASE_FILE" ]]; then
  pass "HelmRelease file exists: $HELM_RELEASE_FILE"
else
  fail "HelmRelease file not found: $HELM_RELEASE_FILE"
  echo "ERROR: Cannot continue without the HelmRelease file."
  exit 1
fi
echo

# Check 2: Volume referencing spbnix-harbor-ca exists
echo "--- Volume Configuration ---"
if grep -q "name: ${CA_SECRET}" "$HELM_RELEASE_FILE"; then
  pass "Volume named '$CA_SECRET' exists in HelmRelease"
else
  fail "Volume named '$CA_SECRET' NOT found in HelmRelease"
fi

if grep -q "secretName: ${CA_SECRET}" "$HELM_RELEASE_FILE"; then
  pass "Volume references secret '$CA_SECRET'"
else
  fail "Volume does NOT reference secret '$CA_SECRET'"
fi
echo

# Check 3: dind container has volumeMount
echo "--- DinD Container Mount ---"
# Check for dind container definition (look for container with name: dind in containers section)
if grep -q "name: dind" "$HELM_RELEASE_FILE"; then
  pass "DinD container defined in HelmRelease"
else
  fail "DinD container NOT found in HelmRelease"
fi

# Check for volumeMount in dind container (look for the container section with volumeMounts)
# Use a broader pattern since indentation may vary
if grep -B 2 -A 8 "name: dind" "$HELM_RELEASE_FILE" | grep -q "volumeMounts"; then
  pass "DinD container has volumeMounts section"
else
  fail "DinD container does NOT have volumeMounts section"
fi

# Check for CA mount path
if grep -B 2 -A 8 "name: dind" "$HELM_RELEASE_FILE" | grep -q "mountPath: ${CA_PATH}"; then
  pass "DinD container mounts CA at correct path: $CA_PATH"
else
  fail "DinD container does NOT mount CA at: $CA_PATH"
fi

# Check for subPath: ca.crt
if grep -B 2 -A 8 "name: dind" "$HELM_RELEASE_FILE" | grep -q "subPath: ca.crt"; then
  pass "DinD container uses subPath: ca.crt"
else
  fail "DinD container does NOT use subPath: ca.crt"
fi

# Check for readOnly: true
if grep -B 2 -A 8 "name: dind" "$HELM_RELEASE_FILE" | grep -q "readOnly: true"; then
  pass "DinD container CA mount is readOnly: true"
else
  fail "DinD container CA mount is NOT readOnly: true"
fi
echo

# Check 4: No insecure registry configuration
echo "--- Security Checks (No Workarounds) ---"
if grep -qi "insecure-registries" "$HELM_RELEASE_FILE"; then
  fail "Found 'insecure-registries' in HelmRelease (workaround not allowed)"
else
  pass "No 'insecure-registries' configuration found"
fi

if grep -qi "insecure-skip-tls-verify" "$HELM_RELEASE_FILE"; then
  fail "Found '--insecure-skip-tls-verify' in HelmRelease (workaround not allowed)"
else
  pass "No '--insecure-skip-tls-verify' configuration found"
fi

if grep -qi "registry.spbnix.com" "$HELM_RELEASE_FILE"; then
  fail "Found 'registry.spbnix.com' in HelmRelease (split-DNS workaround not allowed)"
else
  pass "No 'registry.spbnix.com' configuration found"
fi
echo

# Check 5: ExternalSecret exists
echo "--- ExternalSecret Configuration ---"
if [[ -f "infrastructure/github-actions-runner/spbnix-harbor-ca.externalsecret.yaml" ]]; then
  pass "ExternalSecret file exists: spbnix-harbor-ca.externalsecret.yaml"
  
  if grep -q "name: ${CA_SECRET}" "infrastructure/github-actions-runner/spbnix-harbor-ca.externalsecret.yaml"; then
    pass "ExternalSecret named '$CA_SECRET' exists"
  else
    fail "ExternalSecret does NOT have correct name"
  fi
  
  if grep -q "secretKey: ca.crt" "infrastructure/github-actions-runner/spbnix-harbor-ca.externalsecret.yaml"; then
    pass "ExternalSecret maps to 'ca.crt' key"
  else
    fail "ExternalSecret does NOT map to 'ca.crt' key"
  fi
else
  fail "ExternalSecret file NOT found: spbnix-harbor-ca.externalsecret.yaml"
fi
echo

# Check 6: Kustomization includes the new resources
echo "--- Kustomization Configuration ---"
if grep -q "spbnix-harbor-ca.externalsecret.yaml" "infrastructure/github-actions-runner/kustomization.yaml"; then
  pass "Kustomization includes spbnix-harbor-ca.externalsecret.yaml"
else
  fail "Kustomization does NOT include spbnix-harbor-ca.externalsecret.yaml"
fi
echo

# Summary
echo "========================================"
echo "Summary"
echo "========================================"
echo -e "Passed: ${GREEN}${PASS_COUNT}${NC}"
echo -e "Failed: ${RED}${FAIL_COUNT}${NC}"
echo

if [[ "$FAIL_COUNT" -gt 0 ]]; then
  echo -e "${RED}Verification FAILED. Please review the failures above.${NC}"
  exit 1
else
  echo -e "${GREEN}All checks passed! The Harbor CA is correctly configured for DinD.${NC}"
  echo
  echo "Next steps:"
  echo "  1. Commit and push these changes"
  echo "  2. Wait for Flux to reconcile"
  echo "  3. Verify in cluster:"
  echo "     kubectl get externalsecret spbnix-harbor-ca -n github-actions-runner"
  echo "     kubectl get secret spbnix-harbor-ca -n github-actions-runner"
  echo "  4. Force new runner pod:"
  echo "     kubectl delete pod -n github-actions-runner -l actions.github.com/scale-set-name=spbnix-k8s-docker"
  echo "  5. Verify CA in dind container:"
  echo "     POD=\$(kubectl get pod -n github-actions-runner -l actions.github.com/scale-set-name=spbnix-k8s-docker -o jsonpath='{.items[0].metadata.name}')"
  echo "     kubectl exec -n github-actions-runner \$POD -c dind -- ls -l /etc/docker/certs.d/harbor-pve1.spbnix.local/ca.crt"
  echo "  6. Test Docker pull:"
  echo "     kubectl exec -n github-actions-runner \$POD -c runner -- docker pull harbor-pve1.spbnix.local/dockerhub-cache/library/busybox:latest"
  exit 0
fi
