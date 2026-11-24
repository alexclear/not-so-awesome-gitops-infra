# -*- coding: utf-8 -*-
"""Record the commands that the executor of the provenance really ran.

The acceptance of the file of the provenance has to observe the command
that the `command` module really executed and not only the source of the
task that asked for it: the defect that the acceptance guards against is
the **scope of a variable**, and the scope is only observable in the
arguments that the executor received.

The callback writes the argument list of every command that ran into the
file that the environment names, together with the exit status of the
command and with the content of its standard streams.
"""

from __future__ import annotations

import json
import os

from ansible.plugins.callback import CallbackBase

DOCUMENTATION = """
    name: record_commands
    type: aggregate
    short_description: Record the commands that the executor really ran.
    description: Record the commands that the executor really ran.
    requirements: []
"""


class CallbackModule(CallbackBase):
    """Write the commands that ran into a file."""

    CALLBACK_VERSION = 2.0
    CALLBACK_TYPE = "aggregate"
    CALLBACK_NAME = "record_commands"
    CALLBACK_NEEDS_ENABLED = False

    def __init__(self) -> None:
        super().__init__()
        self._path = os.environ.get("PROVENANCE_ACCEPTANCE_RECORD", "")
        self._records: dict[str, list] = {}

    def v2_runner_on_ok(self, result) -> None:
        self._record(result)

    def v2_runner_on_failed(self, result, ignore_errors: bool = False) -> None:
        self._record(result)

    def v2_runner_on_unreachable(self, result) -> None:
        self._record(result)

    def v2_playbook_on_stats(self, stats) -> None:
        self._flush()

    def _record(self, result) -> None:
        """Record the command of a task, if the task ran one."""
        name = result._task.get_name() if result._task is not None else ""
        if not name:
            return
        payload = result._result if isinstance(result._result, dict) else {}
        invocation = payload.get("cmd")
        if invocation is None:
            # The module reports the command that it really ran in the
            # field `cmd` of the result, and it reports it as a list of
            # the arguments that it received. A task that declared the
            # command as a string is reported as a list of one argument.
            invocation = payload.get("module_args", {}).get("cmd")
        if isinstance(invocation, list):
            invocation = " ".join(str(part) for part in invocation)
        if not isinstance(invocation, str):
            return
        self._records[name] = {
            "cmd": invocation,
            "rc": payload.get("rc"),
            "stdout": payload.get("stdout", ""),
            "stderr": payload.get("stderr", ""),
        }
        self._flush()

    def _flush(self) -> None:
        """Write the records into the file that the environment names."""
        if not self._path:
            return
        try:
            with open(self._path, "w", encoding="utf-8") as handle:
                json.dump(self._records, handle, sort_keys=True, indent=2)
        except OSError:
            # A callback that cannot write its record must not fail the
            # play: the acceptance reports the missing record itself.
            pass
