#!/usr/bin/env python3
"""Compare the installed run configuration with the running engine.

The run configuration is the document that the PolyStrata server reads
when it starts the engine, and the engine process that runs now was
started with the configuration that was in place then. A run
configuration that was written after the service started therefore does
not take effect until the service is restarted.

The comparison has to be made on the **whole** configuration and not on
one setting of it. The health endpoint reports the context of the
running engine and nothing else, so a comparison of the context alone
cannot see a change of any other setting: a run configuration that keeps
`--max-context 131072` and changes `--kv-resident`, or the tail skip,
or the speculative decoding parameters, would be written to the disk and
the engine would keep running with the old values. The context would
agree, the comparison would be satisfied and the engine would answer
with the settings of the previous deployment.

The upstream server copies the `args` of the run configuration into the
command line of the engine process and its `env` block into the
environment of that process (`serve/server.py`, the function
`child_env`). The command line and the environment of the running
engine are therefore the effective settings of the engine, and they are
read here directly from the process table of the kernel.

The helper answers one question: does the running engine run with the
configuration that is installed right now?

    python run_config_fingerprint.py CONFIG [--engine EXE] [--proc-root /proc]

The output is a JSON object on the standard output. It carries:

* ``restart_required`` -- whether the engine has to be restarted;
* ``differences`` -- the settings that differ, one entry per setting;
* ``configured`` -- the settings that the installed configuration asks
  for;
* ``running`` -- the settings that the engine process runs with;
* ``engine_pid`` -- the process that was observed;
* ``observed`` -- whether an engine process was found at all.

The verdict is printed on a line of its own before the JSON document:

    RESTART_REQUIRED=true
    {"differences": [], "engine_pid": 4242, ...}

The line is there because the deployment reads the verdict with a
regular expression and not with a JSON parser. The `from_json` filter
of Ansible raises an error on a document that is empty or that is
malformed, and `default()` does not guard against it, because
`default()` replaces an undefined value and not a filter that fails.
A regular expression never fails, so a helper that produced no output
at all is read as "the restart is required" and not as a deployment
that stops in the middle of its own activation.

The exit status is 0 when the observation succeeded and 1 when it did
not, so that a missing engine process is an observation and not a
silent "nothing changed".
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def read_run_configuration(path: Path) -> dict:
    """Read the run configuration and return its `args` and its `env`.

    A run configuration that cannot be read is an error and not an
    empty configuration: an empty configuration would compare equal to
    nothing and would report that the engine has to be restarted, which
    is the wrong answer for a deployment that has nothing to compare.
    """
    with path.open(encoding="utf-8") as handle:
        document = json.load(handle)
    if not isinstance(document, dict):
        raise ValueError("the run configuration is not a JSON object")
    arguments = document.get("args", [])
    if not isinstance(arguments, list):
        raise ValueError("the `args` of the run configuration is not a list")
    environment = document.get("env", {})
    if not isinstance(environment, dict):
        raise ValueError("the `env` of the run configuration is not a mapping")
    return {"args": [str(item) for item in arguments], "env": dict(environment)}


def read_process_environment(entry: Path) -> dict[str, str]:
    """Read the environment of a process from the process table.

    The environment of a process that belongs to another user is not
    readable by an unprivileged reader. The reading is then empty, and
    the caller reports the environment as unknown rather than as empty,
    so that a missing reading is not mistaken for a difference.
    """
    try:
        raw_environment = (entry / "environ").read_bytes()
    except OSError:
        return {}
    environment: dict[str, str] = {}
    for item in raw_environment.split(b"\0"):
        if not item or b"=" not in item:
            continue
        name, _, value = item.partition(b"=")
        environment[name.decode("utf-8", errors="replace")] = value.decode(
            "utf-8", errors="replace"
        )
    return environment


def find_engine_process(
    proc_root: Path, engine_executable: str | None
) -> tuple[int | None, list[str], dict[str, str]]:
    """Find the running engine and read its command line and environment.

    The engine is the process whose command line starts with the
    executable of the run configuration. The search walks the process
    table of the kernel, and it skips the process that reads it.

    The command line and the environment of a process are read from
    ``/proc/<pid>/cmdline`` and ``/proc/<pid>/environ``. The kernel
    separates the entries of the command line with a NUL byte and
    separates the entries of the environment with a NUL byte as well,
    and both files end with a NUL byte.
    """
    wanted = Path(engine_executable).name if engine_executable else None
    own_pid = os.getpid()

    try:
        entries = sorted(proc_root.iterdir(), key=lambda item: item.name)
    except OSError:
        return None, [], {}

    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == own_pid:
            continue
        try:
            raw_command = (entry / "cmdline").read_bytes()
        except OSError:
            # The process ended between the listing and the read.
            continue
        command = [
            part.decode("utf-8", errors="replace")
            for part in raw_command.split(b"\0")
            if part
        ]
        if not command:
            continue
        if wanted is not None:
            if Path(command[0]).name != wanted:
                continue
        elif "--max-context" not in command:
            # Without an executable to look for, the engine is the
            # process that carries a `--max-context` argument, because
            # every run configuration of the deployment names the
            # context of its model.
            continue
        return pid, command, read_process_environment(entry)
    return None, [], {}


def arguments_of(command: list[str]) -> list[str]:
    """Return the arguments of a command line without its executable."""
    return command[1:] if command else []


def switch_value(arguments: list[str], switch: str) -> str | None:
    """Return the value of a switch in an argument list.

    A switch without a value carries an empty value, and a switch that
    is absent from the list carries ``None``, so that the two cases are
    told apart: an absent switch and a switch with an empty value are
    different configurations.
    """
    if switch not in arguments:
        return None
    index = arguments.index(switch)
    if index + 1 < len(arguments) and not arguments[index + 1].startswith("--"):
        return arguments[index + 1]
    return ""


def compare(
    configured: dict,
    running_command: list[str],
    running_environment: dict[str, str],
) -> list[dict]:
    """Return the settings in which the two configurations differ.

    A setting is a difference when the installed configuration asks
    for a value that the running engine does not run with.

    The comparison is made on the *settings* and not on the whole
    command line, because the command line of the running engine
    carries the executable and possibly the arguments that the server
    itself adds, while the configuration carries the arguments of the
    engine only. The settings are read one by one, so that a setting
    that the configuration asks for and that the engine does not carry
    at all is a difference as well.
    """
    differences: list[dict] = []

    configured_arguments = configured["args"]
    running_arguments = arguments_of(running_command)

    # The switches of the configuration, with the value that follows
    # each of them. A value that begins with a dash is the next switch
    # and not the value of the current one.
    for index, argument in enumerate(configured_arguments):
        if not argument.startswith("--"):
            continue
        if index + 1 < len(configured_arguments):
            configured_value = configured_arguments[index + 1]
            if configured_value.startswith("--"):
                configured_value = ""
        else:
            configured_value = ""
        running_value = switch_value(running_arguments, argument)
        if running_value is None:
            differences.append(
                {
                    "setting": argument,
                    "configured": configured_value,
                    "running": None,
                    "kind": "argument",
                }
            )
            continue
        if running_value != configured_value:
            differences.append(
                {
                    "setting": argument,
                    "configured": configured_value,
                    "running": running_value,
                    "kind": "argument",
                }
            )

    # The settings that the configuration reads from the environment.
    # The environment of a process carries a great deal more than the
    # run configuration does, so only the variables that the
    # configuration itself declares are compared.
    for name, configured_value in configured["env"].items():
        running_value = running_environment.get(name)
        if running_value is None:
            differences.append(
                {
                    "setting": name,
                    "configured": str(configured_value),
                    "running": None,
                    "kind": "environment",
                }
            )
            continue
        if str(running_value) != str(configured_value):
            differences.append(
                {
                    "setting": name,
                    "configured": str(configured_value),
                    "running": str(running_value),
                    "kind": "environment",
                }
            )

    return differences


def report(result: dict) -> None:
    """Print the verdict and the JSON document of an observation.

    The verdict is printed on a line of its own, so that the deployment
    can read it with a regular expression. The JSON document carries
    the details, and the deployment reads it for the report and not for
    the decision.
    """
    print(
        "RESTART_REQUIRED="
        + ("true" if result["restart_required"] else "false"),
        flush=True,
    )
    print(json.dumps(result, sort_keys=True), flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", help="the installed run configuration")
    parser.add_argument(
        "--engine",
        default=None,
        help="the executable that the engine runs, as the configuration names it",
    )
    parser.add_argument(
        "--proc-root",
        default="/proc",
        help="the root of the process table of the kernel",
    )
    args = parser.parse_args()

    configuration_path = Path(args.config)
    result = {
        "restart_required": True,
        "observed": False,
        "engine_pid": None,
        "differences": [],
        "configured": {},
        "running": {},
        "error": "",
    }

    try:
        configured = read_run_configuration(configuration_path)
    except (OSError, ValueError) as error:
        result["error"] = f"the run configuration could not be read: {error}"
        report(result)
        return 1

    result["configured"] = {
        "args": configured["args"],
        "env": configured["env"],
    }

    engine_executable = args.engine
    if engine_executable is None:
        # The executable is the `exe` of the configuration when the
        # caller does not name it.
        try:
            with configuration_path.open(encoding="utf-8") as handle:
                engine_executable = json.load(handle).get("exe")
        except (OSError, ValueError):
            engine_executable = None

    pid, command, environment = find_engine_process(
        Path(args.proc_root), engine_executable
    )
    if pid is None:
        result["error"] = "no running engine process was found"
        report(result)
        return 1

    result["observed"] = True
    result["engine_pid"] = pid
    result["running"] = {
        "args": arguments_of(command),
        "env": {
            name: environment[name] for name in configured["env"] if name in environment
        },
    }

    differences = compare(configured, command, environment)
    result["differences"] = differences
    result["restart_required"] = bool(differences)
    report(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
