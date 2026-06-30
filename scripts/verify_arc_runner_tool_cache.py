#!/usr/bin/env python3
"""
verify_arc_runner_tool_cache.py

Verifies that the ARC runner tool cache is correctly configured for both
spbnix-k8s and spbnix-k8s-docker runner scale sets.

This script checks for each scale set:
1. The PVC is included in the Flux/Kustomize resource graph
2. The PVC exists and is correctly configured (name, namespace, access mode)
3. The HelmRelease targets the correct scale set
4. The runner container has the required environment variables
5. The runner container mounts the tool cache at the correct path
6. The pod volumes define the PVC correctly
7. Security context is properly configured for runner user access

For the Docker scale set (spbnix-k8s-docker), additional checks verify:
- DinD container/configuration still exists
- Docker-specific volumes/config are preserved

Usage:
    python scripts/verify_arc_runner_tool_cache.py [--verbose]

Exit codes:
    0 - All checks passed
    1 - One or more checks failed
    2 - Configuration issue requires attention before this can work
"""

import argparse
import sys
from pathlib import Path
from typing import Optional

import yaml

# Colors for output
RED = "\033[0;31m"
GREEN = "\033[0;32m"
YELLOW = "\033[1;33m"
NC = "\033[0m"  # No Color

PASS_COUNT = 0
FAIL_COUNT = 0
WARN_COUNT = 0


def pass_msg(msg: str) -> None:
    global PASS_COUNT
    print(f"{GREEN}✓ PASS:{NC} {msg}")
    PASS_COUNT += 1


def fail_msg(msg: str) -> None:
    global FAIL_COUNT
    print(f"{RED}✗ FAIL:{NC} {msg}")
    FAIL_COUNT += 1


def warn_msg(msg: str) -> None:
    global WARN_COUNT
    print(f"{YELLOW}⚠ WARN:{NC} {msg}")
    WARN_COUNT += 1


def info_msg(msg: str, verbose: bool = False) -> None:
    if verbose:
        print(f"  INFO: {msg}")


def load_yaml_file(filepath: Path) -> Optional[dict]:
    """Load and parse a YAML file."""
    try:
        with open(filepath, "r") as f:
            return yaml.safe_load(f)
    except FileNotFoundError:
        fail_msg(f"File not found: {filepath}")
        return None
    except yaml.YAMLError as e:
        fail_msg(f"Invalid YAML in {filepath}: {e}")
        return None


def check_pvc_in_kustomization(kustomization: dict, pvc_filename: str) -> bool:
    """Check that the PVC is included in kustomization.yaml resources."""
    resources = kustomization.get("resources", [])
    if pvc_filename in resources:
        pass_msg(f"Kustomization includes {pvc_filename}")
        return True
    else:
        fail_msg(f"Kustomization does NOT include {pvc_filename}")
        return False


def check_pvc_structure(pvc: dict) -> bool:
    """Verify the PVC has the correct structure and configuration."""
    success = True
    
    # Check metadata
    metadata = pvc.get("metadata", {})
    name = metadata.get("name")
    namespace = metadata.get("namespace")
    
    if name == "gha-runner-tool-cache":
        pass_msg(f"PVC name is correct: {name}")
    else:
        fail_msg(f"PVC name is incorrect: expected 'gha-runner-tool-cache', got '{name}'")
        success = False
    
    if namespace == "github-actions-runner":
        pass_msg(f"PVC namespace is correct: {namespace}")
    else:
        fail_msg(f"PVC namespace is incorrect: expected 'github-actions-runner', got '{namespace}'")
        success = False
    
    # Check spec
    spec = pvc.get("spec", {})
    access_modes = spec.get("accessModes", [])
    resources = spec.get("resources", {}).get("requests", {})
    storage = resources.get("storage")
    
    # Check access mode - MUST be RWX for maxRunners > 1
    if "ReadWriteMany" in access_modes:
        pass_msg(f"PVC access mode is ReadWriteMany (required for maxRunners > 1)")
    elif "ReadWriteOnce" in access_modes:
        fail_msg(
            f"PVC uses ReadWriteOnce but maxRunners > 1 requires ReadWriteMany. "
            f"Multiple runner pods cannot mount an RWO PVC simultaneously."
        )
        warn_msg("Deploy a RWX storage class (cephfs, NFS CSI, etc.) or set maxRunners=1")
        success = False
    else:
        fail_msg(f"PVC has unexpected access modes: {access_modes}")
        success = False
    
    # Check storage size
    if storage:
        pass_msg(f"PVC storage request: {storage}")
    else:
        fail_msg("PVC does not specify storage request")
        success = False
    
    # Check if storageClassName is commented or missing
    storage_class = spec.get("storageClassName")
    if storage_class:
        warn_msg(f"PVC has explicit storageClassName: {storage_class}")
    else:
        warn_msg("PVC has no storageClassName - will use cluster default")
        warn_msg("Ensure cluster default supports RWX access mode")
    
    return success


def check_runner_container_in_helm_release(helm_release: dict, scale_set_name: str) -> bool:
    """Verify the runner container has the required configuration for tool cache."""
    success = True
    
    # Check this targets the expected scale set
    release_name = helm_release.get("spec", {}).get("releaseName", "")
    if release_name == scale_set_name:
        pass_msg(f"HelmRelease targets correct scale set: {release_name}")
    else:
        fail_msg(f"HelmRelease targets wrong scale set: {release_name} (expected '{scale_set_name}')")
        return False
    
    # Check template.spec exists in values (HelmRelease stores pod template in spec.values.template)
    values = helm_release.get("spec", {}).get("values", {})
    template = values.get("template", {})
    if not template:
        fail_msg("HelmRelease spec.values does NOT have template (pod template not defined)")
        return False
    
    template_spec = template.get("spec", {})
    if not template_spec:
        fail_msg("HelmRelease spec.values.template does NOT have spec")
        return False
    
    # Check containers exist
    containers = template_spec.get("containers", [])
    if not containers:
        fail_msg("spec.template.spec does NOT have containers")
        return False
    
    # Find the runner container
    runner_container = None
    for container in containers:
        if container.get("name") == "runner":
            runner_container = container
            break
    
    if runner_container:
        pass_msg("Runner container is named exactly 'runner'")
    else:
        fail_msg("Runner container NOT found or not named 'runner'")
        return False
    
    # Check runner image
    runner_image = runner_container.get("image", "")
    if "actions-runner:latest" in runner_image:
        pass_msg(f"Runner image is correct: {runner_image}")
    else:
        warn_msg(f"Runner image may differ from default: {runner_image}")
    
    # Check runner command
    runner_command = runner_container.get("command", [])
    if "/home/runner/run.sh" in runner_command:
        pass_msg("Runner command is correct: /home/runner/run.sh")
    else:
        fail_msg(f"Runner command is incorrect: {runner_command}")
        success = False
    
    # Check environment variables
    env = runner_container.get("env", [])
    env_dict = {e.get("name"): e.get("value") for e in env}
    
    expected_env_vars = {
        "RUNNER_TOOL_CACHE": "/home/runner/_work/_tool",
        "AGENT_TOOLSDIRECTORY": "/home/runner/_work/_tool",
    }
    
    for env_name, expected_value in expected_env_vars.items():
        if env_name in env_dict:
            actual_value = env_dict[env_name]
            if actual_value == expected_value:
                pass_msg(f"Runner env var {env_name}={expected_value}")
            else:
                fail_msg(f"Runner env var {env_name} has wrong value: {actual_value} (expected: {expected_value})")
                success = False
        else:
            fail_msg(f"Runner env var NOT found: {env_name} (required for tool cache)")
            success = False
    
    # Check volume mounts
    volume_mounts = runner_container.get("volumeMounts", [])
    mount_paths = {vm.get("name"): vm.get("mountPath") for vm in volume_mounts}
    
    # Check work volume mount
    if "work" in mount_paths and mount_paths["work"] == "/home/runner/_work":
        pass_msg("Runner mounts 'work' volume at /home/runner/_work")
    else:
        fail_msg("Runner does NOT mount 'work' volume at /home/runner/_work")
        success = False
    
    # Check runner-tool-cache volume mount
    if "runner-tool-cache" in mount_paths and mount_paths["runner-tool-cache"] == "/home/runner/_work/_tool":
        pass_msg("Runner mounts 'runner-tool-cache' at /home/runner/_work/_tool")
    else:
        fail_msg("Runner does NOT mount 'runner-tool-cache' at /home/runner/_work/_tool")
        success = False
    
    # Check volumes in template.spec
    volumes = template_spec.get("volumes", [])
    volume_names = [v.get("name") for v in volumes]
    
    if "work" in volume_names:
        pass_msg("Pod volumes include 'work'")
    else:
        fail_msg("Pod volumes do NOT include 'work'")
        success = False
    
    if "runner-tool-cache" in volume_names:
        pass_msg("Pod volumes include 'runner-tool-cache'")
    else:
        fail_msg("Pod volumes do NOT include 'runner-tool-cache'")
        success = False
    
    # Verify runner-tool-cache is a PVC
    for volume in volumes:
        if volume.get("name") == "runner-tool-cache":
            pvc_claim = volume.get("persistentVolumeClaim", {})
            if pvc_claim.get("claimName") == "gha-runner-tool-cache":
                pass_msg("runner-tool-cache volume references PVC 'gha-runner-tool-cache'")
            else:
                fail_msg(f"runner-tool-cache volume references wrong PVC: {pvc_claim.get('claimName')}")
                success = False
            break
    
    # Check security context
    security_context = template_spec.get("securityContext", {})
    fs_group = security_context.get("fsGroup")
    
    # The GitHub Actions runner typically runs as UID 1001
    # fsGroup allows pods to read/write volumes with that GID
    if fs_group:
        pass_msg(f"Pod securityContext.fsGroup is set: {fs_group}")
        if fs_group == 1001:
            pass_msg("fsGroup=1001 matches typical GitHub runner UID")
        else:
            warn_msg(f"fsGroup={fs_group} may need adjustment for runner user (typically 1001)")
    else:
        warn_msg("Pod securityContext.fsGroup is NOT set - runner may lack write access to PVC")
        warn_msg("Consider adding securityContext.fsGroup: 1001 to allow runner user write access")
    
    return success


def check_docker_scale_set_dind(docker_helm_release: dict) -> bool:
    """Verify the Docker runner scale set retains DinD configuration."""
    success = True
    
    # Check this is the spbnix-k8s-docker scale set
    release_name = docker_helm_release.get("spec", {}).get("releaseName", "")
    if release_name == "spbnix-k8s-docker":
        pass_msg(f"Docker HelmRelease correctly targets: {release_name}")
    else:
        fail_msg(f"Docker HelmRelease has unexpected release name: {release_name}")
        return False
    
    # Check that it has DinD template
    values = docker_helm_release.get("spec", {}).get("values", {})
    template = values.get("template", {})
    template_spec = template.get("spec", {})
    
    if not template_spec:
        fail_msg("Docker HelmRelease has no spec.values.template.spec")
        return False
    
    # Check for DinD-specific elements
    containers = template_spec.get("containers", [])
    init_containers = template_spec.get("initContainers", [])
    all_containers = containers + init_containers
    
    # Check for dind container
    has_dind = any(c.get("name") == "dind" for c in all_containers)
    if has_dind:
        pass_msg("Docker scale set retains DinD 'dind' container")
    else:
        fail_msg("Docker scale set is MISSING 'dind' container - DinD configuration lost!")
        success = False
    
    # Check for init-dind-externals init container
    has_init_dind = any(c.get("name") == "init-dind-externals" for c in all_containers)
    if has_init_dind:
        pass_msg("Docker scale set retains 'init-dind-externals' init container")
    else:
        warn_msg("Docker scale set is missing 'init-dind-externals' init container")
    
    # Check for DinD-specific volumes
    volumes = template_spec.get("volumes", [])
    volume_names = [v.get("name") for v in volumes]
    
    dind_required_volumes = ["dind-sock", "dind-externals", "spbnix-harbor-ca"]
    for vol_name in dind_required_volumes:
        if vol_name in volume_names:
            pass_msg(f"Docker scale set retains '{vol_name}' volume")
        else:
            fail_msg(f"Docker scale set is MISSING '{vol_name}' volume - DinD configuration may be broken!")
            success = False
    
    # Check for Docker-related env vars in runner container
    runner_container = next((c for c in containers if c.get("name") == "runner"), None)
    if runner_container:
        env = runner_container.get("env", [])
        env_dict = {e.get("name"): e.get("value") for e in env}
        
        if "DOCKER_HOST" in env_dict:
            pass_msg("Docker scale set runner has DOCKER_HOST env var")
        else:
            warn_msg("Docker scale set runner may be missing DOCKER_HOST env var")
        
        if "RUNNER_WAIT_FOR_DOCKER_IN_SECONDS" in env_dict:
            pass_msg("Docker scale set runner has RUNNER_WAIT_FOR_DOCKER_IN_SECONDS env var")
        else:
            warn_msg("Docker scale set runner may be missing RUNNER_WAIT_FOR_DOCKER_IN_SECONDS env var")
    else:
        fail_msg("Could not find runner container to check Docker env vars")
        success = False
    
    return success


def main():
    parser = argparse.ArgumentParser(
        description="Verify ARC runner tool cache configuration"
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Show verbose INFO messages"
    )
    args = parser.parse_args()
    
    global PASS_COUNT, FAIL_COUNT, WARN_COUNT
    
    print("=" * 60)
    print("ARC Runner Tool Cache Verification")
    print("=" * 60)
    print()
    
    repo_root = Path(__file__).parent.parent.resolve()
    
    # File paths
    kustomization_file = repo_root / "infrastructure/github-actions-runner/kustomization.yaml"
    pvc_file = repo_root / "infrastructure/github-actions-runner/runner-tool-cache-pvc.yaml"
    helm_release_file = repo_root / "infrastructure/github-actions-runner/runner-scale-set-helm-release.yaml"
    docker_helm_release_file = repo_root / "infrastructure/github-actions-runner/runner-scale-set-docker-helm-release.yaml"
    
    # Load all files
    kustomization = load_yaml_file(kustomization_file)
    pvc = load_yaml_file(pvc_file)
    helm_release = load_yaml_file(helm_release_file)
    docker_helm_release = load_yaml_file(docker_helm_release_file)
    
    if kustomization is None or pvc is None or helm_release is None or docker_helm_release is None:
        print()
        fail_msg("Cannot continue - one or more files failed to load")
        sys.exit(1)
    
    print("--- Kustomization Resources ---")
    check_pvc_in_kustomization(kustomization, "runner-tool-cache-pvc.yaml")
    print()
    
    print("--- PVC Configuration ---")
    pvc_ok = check_pvc_structure(pvc)
    print()
    
    print("=" * 60)
    print("Generic Runner Scale Set (spbnix-k8s)")
    print("=" * 60)
    print()
    print("--- Runner Container Configuration ---")
    runner_ok = check_runner_container_in_helm_release(helm_release, "spbnix-k8s")
    print()
    
    print("=" * 60)
    print("Docker-Capable Runner Scale Set (spbnix-k8s-docker)")
    print("=" * 60)
    print()
    print("--- Runner Container Configuration ---")
    docker_runner_ok = check_runner_container_in_helm_release(docker_helm_release, "spbnix-k8s-docker")
    print()
    print("--- DinD Configuration Preservation ---")
    docker_dind_ok = check_docker_scale_set_dind(docker_helm_release)
    print()
    
    # Summary
    print("=" * 60)
    print("Summary")
    print("=" * 60)
    print(f"Passed: {GREEN}{PASS_COUNT}{NC}")
    print(f"Failed: {RED}{FAIL_COUNT}{NC}")
    print(f"Warnings: {YELLOW}{WARN_COUNT}{NC}")
    print()
    
    if FAIL_COUNT > 0:
        print(f"{RED}Verification FAILED. Please review the failures above.{NC}")
        sys.exit(1)
    else:
        if WARN_COUNT > 0:
            print(f"{YELLOW}Verification passed with warnings. Review above for details.{NC}")
        else:
            print(f"{GREEN}All checks passed! The ARC runner tool cache is correctly configured.{NC}")
        print()
        print("Both runner scale sets now have persistent tool cache:")
        print("  - spbnix-k8s (non-DinD)")
        print("  - spbnix-k8s-docker (DinD-enabled)")
        print()
        print("Next steps:")
        print("  1. Commit and push these changes")
        print("  2. Wait for Flux to reconcile")
        print("  3. Verify in cluster:")
        print("     kubectl get pvc -n github-actions-runner")
        print("     kubectl get pods -n github-actions-runner")
        print("  4. Force new runner pod (generic):")
        print("     kubectl delete pod -n github-actions-runner -l actions.github.com/scale-set-name=spbnix-k8s")
        print("  5. Force new runner pod (Docker):")
        print("     kubectl delete pod -n github-actions-runner -l actions.github.com/scale-set-name=spbnix-k8s-docker")
        print("  6. Test tool cache in a workflow:")
        print("     - name: Verify tool cache")
        print("       run: echo $RUNNER_TOOL_CACHE && ls -la $RUNNER_TOOL_CACHE")
        sys.exit(0)


if __name__ == "__main__":
    main()
