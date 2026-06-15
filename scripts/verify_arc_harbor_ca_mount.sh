#!/usr/bin/env bash
# verify_arc_harbor_ca_mount.sh
# Verifies that the ARC DinD runner pod template is correctly configured with
# the full explicit DinD template and Harbor CA mount.
#
# This script checks:
# 1. The HelmRelease contains a full explicit DinD template (not a partial override)
# 2. initContainers.init-dind-externals exists with required fields
# 3. containers.dind exists with required fields (image, privileged securityContext, etc.)
# 4. containers.runner exists with required fields
# 5. All required volumes exist (work, dind-sock, dind-externals)
# 6. Harbor CA secret volume and dind mount exist
# 7. No insecure registry configuration is introduced
# 8. No --insecure-skip-tls-verify workaround is introduced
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
echo "ARC DinD Full Template Verification"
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

# Check 2: Full explicit DinD template structure exists
echo "--- Full DinD Template Structure ---"

# Check for template.spec.initContainers section
if grep -q "initContainers:" "$HELM_RELEASE_FILE"; then
  pass "template.spec.initContainers section exists"
else
  fail "template.spec.initContainers section NOT found (partial override detected)"
fi

# Check for template.spec.containers section
if grep -q "containers:" "$HELM_RELEASE_FILE"; then
  pass "template.spec.containers section exists"
else
  fail "template.spec.containers section NOT found (partial override detected)"
fi

# Check for template.spec.volumes section
if grep -q "volumes:" "$HELM_RELEASE_FILE"; then
  pass "template.spec.volumes section exists"
else
  fail "template.spec.volumes section NOT found (partial override detected)"
fi
echo

# Check 3: Required initContainers.init-dind-externals
echo "--- Init Container: init-dind-externals ---"

if grep -A 5 "name: init-dind-externals" "$HELM_RELEASE_FILE" | grep -q "name: init-dind-externals"; then
  pass "init-dind-externals container defined"
else
  fail "init-dind-externals container NOT found"
fi

if grep -A 10 "name: init-dind-externals" "$HELM_RELEASE_FILE" | grep -q "image: ghcr.io/actions/actions-runner:latest"; then
  pass "init-dind-externals has correct image: ghcr.io/actions/actions-runner:latest"
else
  fail "init-dind-externals missing correct image"
fi

if grep -A 10 "name: init-dind-externals" "$HELM_RELEASE_FILE" | grep -q 'mountPath: /home/runner/tmpDir'; then
  pass "init-dind-externals mounts dind-externals volume at /home/runner/tmpDir"
else
  fail "init-dind-externals missing dind-externals mount"
fi
echo

# Check 4: Required containers.dind
echo "--- Container: dind ---"

if grep -A 5 "name: dind" "$HELM_RELEASE_FILE" | grep -q "name: dind"; then
  pass "dind container defined"
else
  fail "dind container NOT found"
fi

if grep -A 10 "name: dind" "$HELM_RELEASE_FILE" | grep -q "image: docker:dind"; then
  pass "dind has correct image: docker:dind"
else
  fail "dind missing correct image"
fi

if grep -A 20 "name: dind" "$HELM_RELEASE_FILE" | grep -q "privileged: true"; then
  pass "dind has privileged: true securityContext"
else
  fail "dind missing privileged securityContext"
fi

if grep -A 15 "name: dind" "$HELM_RELEASE_FILE" | grep -q "dockerd"; then
  pass "dind has dockerd command"
else
  fail "dind missing dockerd command"
fi

if grep -A 15 "name: dind" "$HELM_RELEASE_FILE" | grep -q "DOCKER_GROUP_GID"; then
  pass "dind has DOCKER_GROUP_GID environment variable"
else
  fail "dind missing DOCKER_GROUP_GID env"
fi

if grep -A 30 "name: dind" "$HELM_RELEASE_FILE" | grep -q "startupProbe"; then
  pass "dind has startupProbe for docker info"
else
  fail "dind missing startupProbe"
fi
echo

# Check 5: Required containers.runner
echo "--- Container: runner ---"

if grep -A 5 "name: runner" "$HELM_RELEASE_FILE" | grep -q "name: runner"; then
  pass "runner container defined"
else
  fail "runner container NOT found"
fi

if grep -A 10 "name: runner" "$HELM_RELEASE_FILE" | grep -q "image: ghcr.io/actions/actions-runner:latest"; then
  pass "runner has correct image: ghcr.io/actions/actions-runner:latest"
else
  fail "runner missing correct image"
fi

if grep -A 10 "name: runner" "$HELM_RELEASE_FILE" | grep -q "/home/runner/run.sh"; then
  pass "runner has correct command: /home/runner/run.sh"
else
  fail "runner missing correct command"
fi

if grep -A 10 "name: runner" "$HELM_RELEASE_FILE" | grep -q "DOCKER_HOST"; then
  pass "runner has DOCKER_HOST environment variable"
else
  fail "runner missing DOCKER_HOST env"
fi

if grep -A 10 "name: runner" "$HELM_RELEASE_FILE" | grep -q "RUNNER_WAIT_FOR_DOCKER_IN_SECONDS"; then
  pass "runner has RUNNER_WAIT_FOR_DOCKER_IN_SECONDS environment variable"
else
  fail "runner missing RUNNER_WAIT_FOR_DOCKER_IN_SECONDS env"
fi
echo

# Check 6: Required volumes
echo "--- Required Volumes ---"

if grep -A 3 "name: work" "$HELM_RELEASE_FILE" | grep -q "emptyDir:"; then
  pass "work volume exists (emptyDir)"
else
  fail "work volume NOT found or not emptyDir"
fi

if grep -A 3 "name: dind-sock" "$HELM_RELEASE_FILE" | grep -q "emptyDir:"; then
  pass "dind-sock volume exists (emptyDir)"
else
  fail "dind-sock volume NOT found or not emptyDir"
fi

if grep -A 3 "name: dind-externals" "$HELM_RELEASE_FILE" | grep -q "emptyDir:"; then
  pass "dind-externals volume exists (emptyDir)"
else
  fail "dind-externals volume NOT found or not emptyDir"
fi

if grep -A 3 "name: ${CA_SECRET}" "$HELM_RELEASE_FILE" | grep -q "secret:"; then
  pass "Harbor CA volume exists (secret)"
else
  fail "Harbor CA volume NOT found or not secret type"
fi
echo

# Check 7: Harbor CA mount in dind container
echo "--- Harbor CA Mount in DinD ---"

# Check for CA mount path in dind container
if grep -B 2 -A 15 "name: dind" "$HELM_RELEASE_FILE" | grep -q "mountPath: ${CA_PATH}"; then
  pass "DinD container mounts CA at correct path: $CA_PATH"
else
  fail "DinD container does NOT mount CA at: $CA_PATH"
fi

# Check for subPath: ca.crt
if grep -B 2 -A 15 "name: dind" "$HELM_RELEASE_FILE" | grep -q "subPath: ca.crt"; then
  pass "DinD container uses subPath: ca.crt"
else
  fail "DinD container does NOT use subPath: ca.crt"
fi

# Check for readOnly: true
if grep -B 2 -A 15 "name: dind" "$HELM_RELEASE_FILE" | grep -q "readOnly: true"; then
  pass "DinD container CA mount is readOnly: true"
else
  fail "DinD container CA mount is NOT readOnly: true"
fi
echo

# Check 8: No containerMode.type: dind (we're using full template instead)
echo "--- Container Mode Configuration ---"
if grep -q "containerMode:" "$HELM_RELEASE_FILE"; then
  if grep -A 2 "containerMode:" "$HELM_RELEASE_FILE" | grep -q "type: dind"; then
    fail "containerMode.type: dind found - should be empty/removed when using full explicit template"
  else
    pass "No containerMode.type: dind (correct - using full explicit template)"
  fi
else
  pass "No containerMode block (correct - using full explicit template)"
fi
echo

# Check 9: Security checks (no workarounds)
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

# Check 10: ExternalSecret exists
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

# Check 11: Kustomization includes the new resources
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
  echo -e "${GREEN}All checks passed! The ARC DinD runner template is correctly configured.${NC}"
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
  echo "  7. Rerun k9b Harbor workflow and verify docker pull proof passes"
  exit 0
fi
