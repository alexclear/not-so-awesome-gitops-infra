# -*- coding: utf-8 -*-
"""Record the argument lists that the executor really received.

The acceptance has to observe the command that the `command` module
executed and not only the source of the task that asked for it. The
`omit` placeholder removes a module *option* and it does not remove an
element of a *list*, so an argument list that carries it depends on the
behaviour of the templating engine of the Ansible release that runs the
deployment.

The callback writes the argument list of every command that ran into the
file that the environment names, so that the runner can assert on the
arguments that the executor received.
"""

from __future__ import annotations

import json
import os

from ansible.plugins.callback import CallbackBase

DOCUMENTATION = """
    name: record_argv
    type: aggregate
    short_description: Record the argument lists that the executor received.
    description: Record the argument lists that the executor received.
    requirements: []
"""

# The names of the tasks whose argument lists are recorded. The tasks
# are the ones of the transaction of the engine, and they are the ones
# that carry an optional argument.
RECORDED = (
    "Plan the build of the selected PolyStrata engine",
    "Move the engine that runs now aside",
    "Record the built phase of the engine transaction",
)


class CallbackModule(CallbackBase):
    """Write the argument list of the recorded tasks into a file."""

    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "record_argv"
    CALLBACK_NEEDS_ENABLED = False

    def __init__(self) -> None:
        super().__init__()
        self._path = os.environ.get("POLYSTRATA_ACCEPTANCE_ARGV_RECORD", "")
        self._records: dict[str, list] = {}

    def v2_runner_on_ok(self, result) -> None:
        self._record(result)

    def v2_runner_on_failed(self, result, ignore_errors: bool = False) -> None:
        self._record(result)

    def v2_playbook_on_stats(self, stats) -> None:
        self._flush()

    def _record(self, result) -> None:
        """Record the argument list of a task, if the task is recorded.

        The record is written out at once, and not only at the end of
        the playbook: a play that ends with an interrupted run has to
        leave the arguments that it observed behind, so that the
        acceptance can report them.
        """
        name = result._task.get_name() if result._task is not None else ""
        if name not in RECORDED:
            return
        arguments = result._result.get("cmd")
        if not isinstance(arguments, list):
            return
        self._records[name] = arguments
        self._flush()

    def _flush(self) -> None:
        """Write the records into the file that the environment names."""
        if not self._path or not self._records:
            return
        try:
            with open(self._path, "w", encoding="utf-8") as handle:
                json.dump(self._records, handle, sort_keys=True, indent=2)
        except OSError:
            # A callback that cannot write its record must not fail the
            # play: the acceptance reports the missing record itself.
            pass
