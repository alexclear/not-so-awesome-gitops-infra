#!/usr/bin/env python3
"""Render the deployment's Jinja expressions with Ansible's own engine.

A syntax check does not evaluate templates, so the decision expressions of
the PolyStrata roles are rendered here against the captured VM 200 facts.

The renderer uses Ansible's public ``Templar`` API, which does not need the
task executor and therefore does not need the POSIX semaphores that a
sandboxed control host may forbid. When no usable Ansible installation is
found, :func:`template_renderer` returns ``None`` and the calling test skips
with an explicit reason instead of reporting a pass it was not verified for.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable


def _wrapper_environment() -> tuple[str, list[str]] | None:
    """Return the interpreter and site-packages of the installed Ansible CLI.

    A nix or venv installation wraps the Ansible entry point in a script that
    adds its dependencies to ``sys.path``. That wrapper is parsed here so the
    renderer uses exactly the Ansible installation the operator runs.
    """
    executable = shutil_which("ansible-playbook") or shutil_which("ansible")
    if executable is None:
        return None
    wrapper = Path(executable).resolve()
    candidates = [wrapper, wrapper.parent / ".ansible-wrapped"]
    for candidate in candidates:
        if not candidate.is_file():
            continue
        text = candidate.read_text(encoding="utf-8", errors="replace")
        shebang = text.splitlines()[0] if text else ""
        match = re.search(r"(/nix/store/[^ ]*/bin/python3[\d.]*)", shebang)
        interpreter = match.group(1) if match else sys.executable
        paths = re.findall(r"'([^']*/site-packages)'", text)
        if paths:
            return interpreter, paths
        if "site.addsitedir" in text:
            return interpreter, []
    return None


def shutil_which(program: str) -> str | None:
    """Return the path of an executable, without importing shutil early."""
    import shutil

    return shutil.which(program)


def _candidate_environments() -> list[tuple[str, list[str]]]:
    environments: list[tuple[str, list[str]]] = []
    wrapper = _wrapper_environment()
    if wrapper is not None:
        environments.append(wrapper)
    environments.append((sys.executable, []))
    return environments


def template_renderer() -> Callable[[str, dict[str, Any]], Any] | None:
    """Return a callable that renders a template with the given variables.

    The returned callable raises on a template error, so a broken expression
    fails the test instead of being silently ignored.
    """
    script = r"""
import json
import os
import sys

from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar

try:
    from ansible.plugins.loader import filter_loader as _filter_loader
except ImportError:  # pragma: no cover - older ansible-core
    from ansible.plugins.loader import Jinja2Loader

    _filter_loader = None

try:
    from ansible._internal._datatag._tags import TrustedAsTemplate

    def _trusted(value):
        return TrustedAsTemplate().tag(value)
except ImportError:  # ansible-core without the datatag API
    from ansible.utils.unsafe_proxy import wrap_var

    def _trusted(value):
        return wrap_var(value)


template_text = sys.stdin.read()
variables = json.loads(sys.argv[1])

plugin_path = os.environ.get("ANSIBLE_FILTER_PLUGINS", "")
if plugin_path and _filter_loader is not None:
    _filter_loader.add_directory(plugin_path)

templar = Templar(loader=DataLoader(), variables=variables)
result = templar.template(_trusted(template_text))
if hasattr(result, "__iter__") and not isinstance(result, (str, bytes, dict, list)):
    result = str(result)
print(json.dumps(result, default=str))
"""

    for interpreter, paths in _candidate_environments():
        probe = (
            "import ansible.template, ansible.parsing.dataloader, jinja2; print('ok')"
        )
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.pathsep.join(paths)
        environment.setdefault("ANSIBLE_LOCAL_TEMP", "/tmp/ansible-local")
        environment.setdefault("ANSIBLE_REMOTE_TEMP", "/tmp/.ansible-tmp")
        environment["ANSIBLE_FILTER_PLUGINS"] = str(
            Path(__file__).resolve().parent / "filter_plugins"
        )
        try:
            result = subprocess.run(
                [interpreter, "-c", probe],
                capture_output=True,
                text=True,
                check=False,
                env=environment,
            )
        except OSError:
            continue
        if result.returncode != 0 or "ok" not in result.stdout:
            continue

        def render(template: str, variables: dict[str, Any]) -> Any:
            completed = subprocess.run(
                [interpreter, "-c", script, json.dumps(variables)],
                input=template,
                capture_output=True,
                text=True,
                check=False,
                env=environment,
            )
            if completed.returncode != 0:
                raise RuntimeError(
                    "template rendering failed: "
                    f"{completed.stderr.strip() or completed.stdout.strip()}"
                )
            rendered = json.loads(completed.stdout.strip())
            if isinstance(rendered, str):
                # Ansible renders a template to its string representation; a
                # mapping or list is decoded back so the caller can assert on
                # the individual fields.
                try:
                    return json.loads(rendered)
                except ValueError:
                    return rendered
            return rendered

        return render
    return None

