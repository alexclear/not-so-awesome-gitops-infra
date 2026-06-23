#!/usr/bin/env python3
"""
Verifier script for PyPI cache manifests.

Checks:
- infrastructure/pypi-cache/kustomization.yaml exists
- namespace is pypi-cache
- PVC exists and uses ceph-block-3
- Deployment exists, has exactly one replica, has probes, has PVC mount
- Service exists and exposes ClusterIP
- Ingress (if exists) uses nginx class and local-root-ca-issuer
- docs mention the in-cluster PIP_INDEX_URL
- no plaintext secrets were introduced
- no generated Flux gotk-components.yaml or gotk-sync.yaml was edited
"""

import os
import sys
import yaml


def read_yaml(path):
    """Read and parse a YAML file."""
    with open(path, "r") as f:
        return yaml.safe_load(f)


def check_file_exists(path):
    """Check if a file exists."""
    return os.path.isfile(path)


def find_yaml_files(directory):
    """Find all YAML files in a directory recursively."""
    yaml_files = []
    for root, _, files in os.walk(directory):
        for file in files:
            if file.endswith((".yaml", ".yml")):
                yaml_files.append(os.path.join(root, file))
    return yaml_files


def verify_kustomization():
    """Verify kustomization.yaml exists and has expected resources."""
    kustomization_path = "infrastructure/pypi-cache/kustomization.yaml"
    if not check_file_exists(kustomization_path):
        print(f"FAIL: {kustomization_path} does not exist")
        return False
    
    data = read_yaml(kustomization_path)
    if data.get("kind") != "Kustomization":
        print(f"FAIL: {kustomization_path} is not a Kustomization")
        return False
    
    resources = data.get("resources", [])
    expected_resources = ["namespace.yaml", "pvc.yaml", "deployment.yaml", "service.yaml", "ingress.yaml"]
    for res in expected_resources:
        if res not in resources:
            print(f"FAIL: {kustomization_path} missing resource: {res}")
            return False
    
    print(f"PASS: kustomization.yaml exists with all expected resources")
    return True


def verify_namespace():
    """Verify namespace is pypi-cache."""
    ns_path = "infrastructure/pypi-cache/namespace.yaml"
    if not check_file_exists(ns_path):
        print(f"FAIL: {ns_path} does not exist")
        return False
    
    data = read_yaml(ns_path)
    if data.get("kind") != "Namespace":
        print(f"FAIL: {ns_path} is not a Namespace")
        return False
    
    if data.get("metadata", {}).get("name") != "pypi-cache":
        print(f"FAIL: namespace name is not 'pypi-cache'")
        return False
    
    print(f"PASS: namespace is 'pypi-cache'")
    return True


def verify_pvc():
    """Verify PVC exists and uses ceph-block-3."""
    pvc_path = "infrastructure/pypi-cache/pvc.yaml"
    if not check_file_exists(pvc_path):
        print(f"FAIL: {pvc_path} does not exist")
        return False
    
    data = read_yaml(pvc_path)
    if data.get("kind") != "PersistentVolumeClaim":
        print(f"FAIL: {pvc_path} is not a PersistentVolumeClaim")
        return False
    
    ns = data.get("metadata", {}).get("namespace")
    if ns != "pypi-cache":
        print(f"FAIL: PVC namespace is '{ns}', expected 'pypi-cache'")
        return False
    
    sc = data.get("spec", {}).get("storageClassName")
    if sc != "ceph-block-3":
        print(f"FAIL: PVC storageClassName is '{sc}', expected 'ceph-block-3'")
        return False
    
    access_modes = data.get("spec", {}).get("accessModes", [])
    if "ReadWriteOnce" not in access_modes:
        print(f"FAIL: PVC accessModes should include 'ReadWriteOnce'")
        return False
    
    print(f"PASS: PVC exists with ceph-block-3 and ReadWriteOnce")
    return True


def verify_deployment():
    """Verify Deployment exists with proper configuration."""
    deploy_path = "infrastructure/pypi-cache/deployment.yaml"
    if not check_file_exists(deploy_path):
        print(f"FAIL: {deploy_path} does not exist")
        return False
    
    data = read_yaml(deploy_path)
    if data.get("kind") != "Deployment":
        print(f"FAIL: {deploy_path} is not a Deployment")
        return False
    
    ns = data.get("metadata", {}).get("namespace")
    if ns != "pypi-cache":
        print(f"FAIL: Deployment namespace is '{ns}', expected 'pypi-cache'")
        return False
    
    replicas = data.get("spec", {}).get("replicas")
    if replicas != 1:
        print(f"FAIL: Deployment replicas is {replicas}, expected 1")
        return False
    
    containers = data.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
    if not containers:
        print(f"FAIL: Deployment has no containers")
        return False
    
    container = containers[0]
    
    # Check for probes - startupProbe can replace liveness for slow-start containers
    startup = container.get("startupProbe")
    readiness = container.get("readinessProbe")
    liveness = container.get("livenessProbe")
    
    # Either startupProbe OR livenessProbe is acceptable (startupProbe is preferred)
    has_startup_or_liveness = startup is not None or liveness is not None
    if not has_startup_or_liveness:
        print(f"FAIL: Deployment missing startupProbe or livenessProbe")
        return False
    
    if not readiness:
        print(f"FAIL: Deployment missing readinessProbe")
        return False
    
    # Check for PVC mount
    volume_mounts = container.get("volumeMounts", [])
    has_pvc_mount = any(vm.get("name") == "devpi-data" for vm in volume_mounts)
    if not has_pvc_mount:
        print(f"FAIL: Deployment missing volume mount for 'devpi-data'")
        return False
    
    print(f"PASS: Deployment exists with 1 replica, probes, and PVC mount")
    return True


def verify_image_registry():
    """Verify deployment uses internal registry.spbnix.com image, not docker.io/devpi/devpi-server."""
    deploy_path = "infrastructure/pypi-cache/deployment.yaml"
    if not check_file_exists(deploy_path):
        print(f"FAIL: {deploy_path} does not exist")
        return False
    
    data = read_yaml(deploy_path)
    containers = data.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
    if not containers:
        print(f"FAIL: Deployment has no containers")
        return False
    
    container = containers[0]
    image = container.get("image", "")
    
    # Reject docker.io/devpi/devpi-server (official image unavailable)
    if "docker.io/devpi/devpi-server" in image:
        print(f"FAIL: Image '{image}' uses docker.io/devpi/devpi-server which is unavailable")
        print(f"HINT: Use registry.spbnix.com/infra/devpi-server:6.11.0-py312 instead")
        return False
    
    # Require registry.spbnix.com image
    if not image.startswith("registry.spbnix.com/"):
        print(f"FAIL: Image '{image}' is not from registry.spbnix.com")
        print(f"HINT: Use registry.spbnix.com/infra/devpi-server:6.11.0-py312")
        return False
    
    print(f"PASS: Image uses internal registry.spbnix.com: {image}")
    return True


def verify_service():
    """Verify Service exists and exposes ClusterIP."""
    svc_path = "infrastructure/pypi-cache/service.yaml"
    if not check_file_exists(svc_path):
        print(f"FAIL: {svc_path} does not exist")
        return False
    
    data = read_yaml(svc_path)
    if data.get("kind") != "Service":
        print(f"FAIL: {svc_path} is not a Service")
        return False
    
    ns = data.get("metadata", {}).get("namespace")
    if ns != "pypi-cache":
        print(f"FAIL: Service namespace is '{ns}', expected 'pypi-cache'")
        return False
    
    svc_type = data.get("spec", {}).get("type")
    if svc_type != "ClusterIP":
        print(f"FAIL: Service type is '{svc_type}', expected 'ClusterIP'")
        return False
    
    ports = data.get("spec", {}).get("ports", [])
    if not ports:
        print(f"FAIL: Service has no ports defined")
        return False
    
    print(f"PASS: Service exists with ClusterIP type")
    return True


def verify_ingress():
    """Verify Ingress (if exists) uses correct configuration."""
    ingress_path = "infrastructure/pypi-cache/ingress.yaml"
    if not check_file_exists(ingress_path):
        print(f"INFO: ingress.yaml does not exist, skipping ingress checks")
        return True
    
    data = read_yaml(ingress_path)
    if data.get("kind") != "Ingress":
        print(f"FAIL: {ingress_path} is not an Ingress")
        return False
    
    ns = data.get("metadata", {}).get("namespace")
    if ns != "pypi-cache":
        print(f"FAIL: Ingress namespace is '{ns}', expected 'pypi-cache'")
        return False
    
    annotations = data.get("metadata", {}).get("annotations", {})
    issuer = annotations.get("cert-manager.io/cluster-issuer")
    if issuer != "local-root-ca-issuer":
        print(f"FAIL: Ingress cert-manager issuer is '{issuer}', expected 'local-root-ca-issuer'")
        return False
    
    ingress_class = data.get("spec", {}).get("ingressClassName")
    if ingress_class != "nginx":
        print(f"FAIL: Ingress class is '{ingress_class}', expected 'nginx'")
        return False
    
    rules = data.get("spec", {}).get("rules", [])
    hosts = [rule.get("host") for rule in rules]
    if "pypi-cache-pve1.spbnix.local" not in hosts:
        print(f"FAIL: Ingress should have host 'pypi-cache-pve1.spbnix.local'")
        return False
    
    print(f"PASS: Ingress exists with nginx class and local-root-ca-issuer")
    return True


def verify_docs():
    """Verify docs mention the in-cluster PIP_INDEX_URL."""
    docs_path = "docs/operations/pypi-cache.md"
    if not check_file_exists(docs_path):
        print(f"FAIL: {docs_path} does not exist")
        return False
    
    with open(docs_path, "r") as f:
        content = f.read()
    
    expected_url = "http://pypi-cache.pypi-cache.svc.cluster.local/root/pypi/+simple/"
    if expected_url not in content:
        print(f"FAIL: docs do not mention in-cluster PIP_INDEX_URL")
        return False
    
    print(f"PASS: docs mention the in-cluster PIP_INDEX_URL")
    return True


def verify_no_secrets():
    """Verify no plaintext secrets were introduced."""
    pypi_dir = "infrastructure/pypi-cache"
    yaml_files = find_yaml_files(pypi_dir)
    
    for yaml_file in yaml_files:
        data = read_yaml(yaml_file)
        kind = data.get("kind", "")
        
        # Check for Secret resources
        if kind == "Secret":
            print(f"FAIL: Plaintext Secret found in {yaml_file}")
            return False
        
        # Check for any data/stringData with "password", "token", "secret" in keys
        if kind in ["Secret", "ConfigMap"]:
            for key in data.get("data", {}).keys():
                if any(s in key.lower() for s in ["password", "token", "secret", "key"]):
                    print(f"FAIL: Suspicious key '{key}' in {yaml_file}")
                    return False
    
    print(f"PASS: No plaintext secrets found in pypi-cache manifests")
    return True


def verify_no_gotk_changes():
    """Verify no generated Flux gotk-components.yaml or gotk-sync.yaml was edited."""
    import subprocess
    
    # Check both generated Flux files under clusters/k3s-local/flux-system/
    flux_system_dir = "clusters/k3s-local/flux-system"
    if os.path.isdir(flux_system_dir):
        for filename in ["gotk-components.yaml", "gotk-sync.yaml"]:
            filepath = os.path.join(flux_system_dir, filename)
            if check_file_exists(filepath):
                # Check for tracked changes
                result = subprocess.run(
                    ["git", "diff", "--name-only", filepath],
                    capture_output=True, text=True
                )
                if result.stdout.strip():
                    print(f"FAIL: {filepath} was modified")
                    return False
    
    # Check for any new gotk files anywhere
    for root, _, files in os.walk("clusters"):
        for file in files:
            if "gotk" in file.lower() and file.endswith(".yaml"):
                filepath = os.path.join(root, file)
                result = subprocess.run(
                    ["git", "status", "--porcelain", filepath],
                    capture_output=True, text=True
                )
                if result.stdout.strip():
                    if result.stdout.strip().startswith("??"):
                        print(f"FAIL: New gotk file added: {filepath}")
                        return False
    
    print(f"PASS: No gotk-components.yaml or gotk-sync.yaml changes detected")
    return True


def verify_no_argo_apps_changed():
    """Verify no applications-helm or applications-raw were modified or added.
    
    This check FAILS if ANY changes are found - there are no allowed exceptions.
    The pypi-cache implementation must stay confined to infrastructure/.
    """
    import subprocess
    
    has_any_changes = False
    
    # Check tracked changes
    result = subprocess.run(
        ["git", "diff", "--name-only", "applications-helm/", "applications-raw/"],
        capture_output=True, text=True
    )
    changed = [f for f in result.stdout.strip().split("\n") if f]
    if changed:
        print(f"FAIL: Changed files in applications directories: {changed}")
        has_any_changes = True
    
    # Check for staged changes
    result_staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "applications-helm/", "applications-raw/"],
        capture_output=True, text=True
    )
    staged = [f for f in result_staged.stdout.strip().split("\n") if f]
    if staged:
        print(f"FAIL: Staged changes in applications directories: {staged}")
        has_any_changes = True
    
    # Check for untracked files
    result_untracked = subprocess.run(
        ["git", "status", "--porcelain", "--", "applications-helm/", "applications-raw/"],
        capture_output=True, text=True
    )
    untracked = [f[3:].strip() for f in result_untracked.stdout.strip().split("\n") if f.startswith("??") or f.startswith("A ")]
    if untracked:
        print(f"FAIL: Untracked files in applications directories: {untracked}")
        has_any_changes = True
    
    if has_any_changes:
        return False
    
    print(f"PASS: No changes in applications directories")
    return True


def main():
    """Run all verification checks."""
    print("=" * 60)
    print("PyPI Cache Manifest Verifier")
    print("=" * 60)
    print()
    
    checks = [
        ("Kustomization exists", verify_kustomization),
        ("Namespace is pypi-cache", verify_namespace),
        ("PVC uses ceph-block-3", verify_pvc),
        ("Deployment configuration", verify_deployment),
        ("Image registry", verify_image_registry),
        ("Service configuration", verify_service),
        ("Ingress configuration", verify_ingress),
        ("Documentation", verify_docs),
        ("No secrets", verify_no_secrets),
        ("No gotk changes", verify_no_gotk_changes),
        ("No ArgoCD app changes", verify_no_argo_apps_changed),
    ]
    
    results = []
    for name, check_func in checks:
        print(f"\n[{name}]")
        try:
            results.append(check_func())
        except Exception as e:
            print(f"ERROR: {e}")
            results.append(False)
    
    print()
    print("=" * 60)
    passed = sum(results)
    total = len(results)
    print(f"Results: {passed}/{total} checks passed")
    print("=" * 60)
    
    if all(results):
        print("\n✓ All verification checks passed!")
        return 0
    else:
        print("\n✗ Some verification checks failed. Please review the output above.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
