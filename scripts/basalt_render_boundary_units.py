#!/usr/bin/env python3
"""The rendering of the production units for the recovery boundary.

The witnesses of the recovery lifecycle exercise the **production** units
of the role: they are rendered by the role's own engine, with the
variables of a **disposable** runner, and they are the units that the
service manager runs on the host.

The engine commands are replaced by **harmless substitutes**: the
witnesses observe the ownership of the control groups and the life of
the units, and they never start an inference engine.

Usage:

    python3 scripts/basalt_render_boundary_units.py OUTPUT_DIR
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPOSITORY = os.path.dirname(HERE)
ANSIBLE = os.path.join(REPOSITORY, "ansible")
sys.path.insert(0, os.path.join(ANSIBLE, "tests"))

from ansible_template import template_renderer  # noqa: E402

TEMPLATES = os.path.join(ANSIBLE, "roles", "basalt", "templates")

# The variables of the **disposable** runner. They are the variables of
# the role, and every one of them names a place of the runner and not a
# place of the production host.
VARIABLES = {
    "basalt_user": "root",
    "basalt_group": "root",
    "basalt_install_root": "/opt/basalt",
    "basalt_release_dir": "/opt/basalt",
    "basalt_logs_dir": "/var/log/basalt-qual",
    "basalt_start_timeout": 120,
    "basalt_lock_wait_s": 60,
    "basalt_activation_timeout": 900,
    "basalt_engine_ready_s": 30,
    "basalt_service_name": "basalt-qual-engine",
    "basalt_reconcile_unit_name": "basalt-qual-reconcile",
    "basalt_activate_unit_name": "basalt-qual-activate",
    "basalt_incumbent_unit_name": "basalt-qual-incumbent",
    "basaltctl_binary": "/opt/basalt/bin/basaltctl",
    "basaltctl_config_file": "/opt/basalt/basaltctl.json",
    "basalt_api_key_file": "/opt/basalt/keys/basalt.key",
    "basalt_config_file": "/opt/basalt/basalt.json",
    "basalt_strata_control_python": "/bin/sh",
    "basalt_strata_control": "/opt/basalt/incumbent-control.sh",
    "basalt_strata_profile": "launch-iq3_s-128k",
    "basalt_model_alias": "qwen3.8-flash-next-iq3_s",
    "basalt_bind_host": "127.0.0.1",
    "basalt_port": 18081,
    "basalt_max_context": 131072,
    "basalt_incumbent_process_match": "strata --serve",
}

# The units that the witnesses render. The engine's unit is **not**
# rendered: the witnesses replace it with a harmless substitute that
# fails to start, because the failure of the engine is the trigger of
# the recovery.
UNITS = (
    ("basalt_incumbent.service.j2", "basalt-qual-incumbent.service"),
    ("basalt_activate.service.j2", "basalt-qual-activate.service"),
    ("basalt_reconcile.service.j2", "basalt-qual-reconcile.service"),
)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: basalt_render_boundary_units.py OUTPUT_DIR", file=sys.stderr)
        return 2
    output = argv[0]
    os.makedirs(output, exist_ok=True)
    renderer = template_renderer()
    if renderer is None:
        print("no usable Ansible installation is available", file=sys.stderr)
        return 1
    for template_name, unit_name in UNITS:
        with open(os.path.join(TEMPLATES, template_name), "r", encoding="utf-8") as handle:
            template = handle.read()
        rendered = renderer(template, dict(VARIABLES))
        path = os.path.join(output, unit_name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(rendered if isinstance(rendered, str) else str(rendered))
        print("rendered " + path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
