#!/usr/bin/env python3
"""Run a playbook through the Ansible CLI's own entry point.

The console script of a nix or venv installation is a shell wrapper
that overwrites ``sys.argv[0]`` with the name of the installed script.
This runner calls the module entry point instead, so that the arguments
of the playbook are the ones of the playbook.
"""

from __future__ import annotations

import sys

from ansible.cli.playbook import main


if __name__ == "__main__":
    sys.argv[0] = "ansible-playbook"
    raise SystemExit(main())
