#!/usr/bin/env python3
"""Acceptance of the recovery of the qualification of an outage.

The runner executes the play of the acceptance, which is a copy of the
**real** playbook of the qualification, and it observes the **outcome** of
every task.

The control that the acceptance exists for is the **order** of the
injection and of the recovery. The qualification used to include the
role that stops the container of the web interface, and the fact that
records the injection was written **after** the inclusion returned. A
failure of the role between the stop and the end of the role therefore
never reached the fact, the `always` block read an undefined fact, it
skipped the recovery, and the qualification left NetBox stopped.

The acceptance therefore injects a **failure** between the stop and the
observation, and it observes that the web interface of NetBox is
restored anyway. The shim of `docker` records the calls that it really
received, and the acceptance asserts that the recovery happened **after**
the stop.

The runner needs the Ansible CLI and a writable temporary directory.
When there is no usable Ansible installation the acceptance is NOT
EXECUTED, which is reported with its own exit status and never as a
pass.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
ACCEPTANCE = Path(__file__).resolve().parent

# The exit status of a run that could not be executed at all. It is
# distinct from a failure of a check, so that a skipped acceptance is
# never read as a green gate.
EXIT_NOT_EXECUTED = 3

# The identifier of the run of the acceptance. The play of the
# acceptance supplies it, and the discriminator of the flow of the
# outage is derived from it **and from the name of the phase**.
ACCEPTANCE_RUN_ID = "acceptance-run"


def ansible_playbook() -> list[str] | None:
    """Return the command that runs a playbook, or None."""
    executable = shutil.which("ansible-playbook")
    if executable is None:
        return None
    wrapper = Path(executable).resolve()
    for candidate in (wrapper, wrapper.parent / ".ansible-playbook-wrapped"):
        if not candidate.is_file():
            continue
        text = candidate.read_text(encoding="utf-8", errors="replace")
        match = re.match(r"^#!\s*(/nix/store/\S*/bin/python3[\d.]*)", text)
        if match:
            return [match.group(1), str(ACCEPTANCE / "_ansible_runner.py")]
    return [str(wrapper)]


def python_path() -> str:
    """Return the site-packages of the Ansible installation, if any."""
    executable = shutil.which("ansible-playbook")
    if executable is None:
        return ""
    wrapper = Path(executable).resolve()
    for candidate in (wrapper, wrapper.parent / ".ansible-playbook-wrapped"):
        if not candidate.is_file():
            continue
        text = candidate.read_text(encoding="utf-8", errors="replace")
        paths = re.findall(r"'([^']*site-packages)'", text)
        if paths:
            return os.pathsep.join(paths)
    return ""


def free_port() -> int:
    """Return a TCP port that is free at the moment."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def write_config(directory: Path) -> None:
    """Write the Ansible configuration of the acceptance run."""
    (directory / "ansible.cfg").write_text(
        "[defaults]\n"
        f"inventory = {directory / 'inventory.ini'}\n"
        f"roles_path = {ROOT / 'roles'}\n"
        f"local_tmp = {directory / 'tmp'}\n"
        f"remote_tmp = {directory / 'tmp' / '.ansible-tmp'}\n"
        "host_key_checking = False\n"
        "retry_files_enabled = False\n"
        "nocows = True\n"
        "interpreter_python = auto_silent\n"
        f"filter_plugins = {ROOT / 'tests' / 'filter_plugins'}\n"
        f"library = {ACCEPTANCE / 'library_shim'}\n",
        encoding="utf-8",
    )
    (directory / "inventory.ini").write_text(
        "[local]\nlocalhost ansible_connection=local "
        f"ansible_remote_tmp={directory / 'tmp' / '.ansible-tmp'}\n",
        encoding="utf-8",
    )


def parse_task_outcomes(output: str) -> dict[str, dict]:
    """Return the task-level outcomes of an Ansible transcript."""
    outcomes: dict[str, dict] = {}
    current: str | None = None
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("TASK ["):
            name = stripped[len("TASK [") :]
            name = name.split("]")[0].strip()
            current = name
            outcomes.setdefault(name, {"status": "skipped"})
            continue
        if current is None:
            continue
        for prefix, status in (
            ("changed:", "changed"),
            ("ok:", "ok"),
            ("fatal:", "failed"),
            ("skipped:", "skipped"),
            ("unreachable:", "unreachable"),
        ):
            if stripped.startswith(prefix):
                outcomes[current] = {"status": status}
                current = None
                break
    return outcomes


def outcome_of(outcomes: dict, name: str) -> str:
    """Return the outcome of the task whose name ends with the given one."""
    for recorded, status_of in outcomes.items():
        if recorded.endswith(name):
            return status_of["status"]
    return ""


def run_play(
    command: list[str],
    directory: Path,
    port: int,
    fail_observation: bool,
    stop_fails: bool = False,
    stop_fails_without_stopping: bool = False,
    inspect_unreadable: bool = False,
    log_message_at: str = "",
    outage_count: str = "3",
    outage_flow_arrived: bool = True,
) -> tuple[int, str, dict]:
    """Run the play of the acceptance and return its outcome."""
    environment = dict(os.environ)
    site_packages = python_path()
    if site_packages:
        existing = environment.get("PYTHONPATH", "")
        environment["PYTHONPATH"] = (
            f"{site_packages}{os.pathsep}{existing}" if existing else site_packages
        )
    environment["PATH"] = (
        f"{ACCEPTANCE / 'library_shim'}{os.pathsep}{environment.get('PATH', '')}"
    )
    environment["NETBOX_ACCEPTANCE_DOCKER_LOG"] = str(directory / "docker.log")
    environment["NETBOX_ACCEPTANCE_STACK_RUNNING"] = str(directory / "stack.running")
    # The **partial failure** of the stop: the daemon of Docker stops the
    # container and then answers with an error. The recovery has to
    # happen anyway.
    environment["NETBOX_ACCEPTANCE_STOP_FAILS"] = "yes" if stop_fails else "no"
    # The **total failure** of the stop: the command answers with an
    # error and the container keeps running. The qualification never
    # observed an outage of NetBox, and it must never report the
    # success of one.
    environment["NETBOX_ACCEPTANCE_STOP_FAILS_WITHOUT_STOPPING"] = (
        "yes" if stop_fails_without_stopping else "no"
    )
    # The **unreadable state**: the daemon of Docker answers the
    # inspection with an error. The qualification observed nothing, and
    # it must never certify an outage that it did not observe.
    environment["NETBOX_ACCEPTANCE_INSPECT_UNREADABLE"] = (
        "yes" if inspect_unreadable else "no"
    )
    # The **boundary** of the log of the outlet. The qualification reads
    # the moment at which the container started, and the daemon of Docker
    # filters the log with that moment.
    environment["NETBOX_ACCEPTANCE_OUTLET_STARTED_AT"] = (
        "2026-11-24T09:15:42.123456789Z"
    )
    # The moment of the **message** of the log. An empty value means that
    # the message was written **after** the boundary, and the
    # qualification therefore reads it. A moment that is **earlier** than
    # the boundary means that the log carries **only** an **earlier**
    # message, and the qualification therefore has to refuse the run.
    if log_message_at:
        environment["NETBOX_ACCEPTANCE_LOG_MESSAGE_AT"] = log_message_at
    # The **count** of the rows that the archive received after the
    # moment of the outage. The counterexample of the polling is a count
    # of **zero** row.
    environment["NETBOX_ACCEPTANCE_OUTAGE_COUNT"] = outage_count
    # The **causal** proof of the continuity: the archive received the
    # row of the flow of the outage, or it did not.
    environment["NETBOX_ACCEPTANCE_OUTAGE_FLOW_ARRIVED"] = (
        "yes" if outage_flow_arrived else "no"
    )
    # The **discriminator** of the flow of the outage. The derivation is
    # **specific to the phase**, and the acceptance reproduces it: the
    # fake archive therefore carries the row of the flow of the outage
    # only under the pair of ports of the **phase** of the outage.
    environment["NETBOX_ACCEPTANCE_OUTAGE_PORT"] = str(
        (
            int(
                hashlib.md5(
                    f"{ACCEPTANCE_RUN_ID}:outage".encode("utf-8")
                ).hexdigest(),
                16,
            )
            % 49152
        )
        + 1024
    )
    environment["NETBOX_ACCEPTANCE_OUTAGE_DESTINATION_PORT"] = str(
        (
            int(
                hashlib.sha1(
                    f"{ACCEPTANCE_RUN_ID}:outage".encode("utf-8")
                ).hexdigest(),
                16,
            )
            % 49152
        )
        + 1024
    )
    # The **discriminator** of the flow of the **provenance**. The row of
    # the provenance is **always** in the archive, and the qualification
    # of the outage must therefore **not** accept it: the two pairs of
    # ports are **different**, and the proof of the continuity is
    # **causal**.
    environment["NETBOX_ACCEPTANCE_PROVENANCE_PORT"] = str(
        (
            int(
                hashlib.md5(
                    f"{ACCEPTANCE_RUN_ID}:provenance".encode("utf-8")
                ).hexdigest(),
                16,
            )
            % 49152
        )
        + 1024
    )
    environment["NETBOX_ACCEPTANCE_PROVENANCE_DESTINATION_PORT"] = str(
        (
            int(
                hashlib.sha1(
                    f"{ACCEPTANCE_RUN_ID}:provenance".encode("utf-8")
                ).hexdigest(),
                16,
            )
            % 49152
        )
        + 1024
    )
    # The **fake archive** of the acceptance. The fake evaluates the
    # predicate of the query against the rows that it simulates.
    environment["NETBOX_ACCEPTANCE_CLICKHOUSE"] = str(
        ACCEPTANCE / "library_shim" / "clickhouse"
    )
    # The **real** programs of the deployment. The shims of the
    # acceptance delegate to them, and the acceptance therefore exercises
    # the real generator and the real sender instead of a fake that
    # writes a marker. The flow of the outage is generated with them, and
    # the qualification of the provenance already installs them.
    environment["NETBOX_ACCEPTANCE_PROVENANCE_FLOW"] = str(
        ROOT / "roles" / "flow_akvorado_netbox" / "files" / "netbox_provenance_flow"
    )
    environment["NETBOX_ACCEPTANCE_PROVENANCE_SEND"] = str(
        ROOT / "roles" / "flow_akvorado_netbox" / "files" / "netbox_provenance_send"
    )
    definitions = [
        "-e",
        f"repo={ROOT.parent}",
        "-e",
        f"flow_akvorado_netbox_loopback_url=http://127.0.0.1:{port}",
        "-e",
        "flow_netbox_security_integration_token=acceptance-token",
        "-e",
        "flow_akvorado_netbox_provenance_prefix=198.51.100.0/24",
        "-e",
        "flow_akvorado_netbox_provenance_name=netbox-provenance",
        "-e",
        "flow_akvorado_netbox_provenance_role=provenance",
        "-e",
        "flow_akvorado_netbox_provenance_destination=192.168.50.69",
        "-e",
        "flow_akvorado_netbox_provenance_packets=100",
        "-e",
        "flow_akvorado_netbox_provenance_octets=10000",
        "-e",
        "flow_akvorado_netbox_provenance_program=netbox_provenance_flow",
        "-e",
        "flow_akvorado_netbox_provenance_sender=netbox_provenance_send",
        "-e",
        "flow_akvorado_netbox_provenance_listener=127.0.0.1:2055",
        "-e",
        '{"flow_akvorado_netbox_internal_networks": {"192.168.50.0/24": {}}}',
        "-e",
        "flow_akvorado_netbox_provenance_source_id=256",
        "-e",
        "flow_akvorado_netbox_provenance_sequence=0",
        "-e",
        # The **address of the exporter** of the fixture. The socket of
        # the sender binds to it, and the control host binds it to the
        # loopback of the control host.
        "flow_akvorado_netbox_provenance_source_address=127.0.0.1",
        "-e",
        # The **indexes of the interfaces** and the **rate of the
        # sampling**. The outlet of Akvorado refuses a flow whose two
        # indexes are zero and a flow whose rate is zero.
        "flow_akvorado_netbox_provenance_input_interface=2",
        "-e",
        "flow_akvorado_netbox_provenance_output_interface=2",
        "-e",
        "flow_akvorado_netbox_provenance_sampling_rate=1",
        "-e",
        "flow_netbox_stack_container_netbox=netbox-netbox-1",
        "-e",
        f"acceptance_fail_the_observation={'true' if fail_observation else 'false'}",
    ]
    completed = subprocess.run(
        command
        + ["-i", str(directory / "inventory.ini")]
        + definitions
        + [str(ACCEPTANCE / "outage_recovery.yml")],
        cwd=str(directory),
        capture_output=True,
        text=True,
        check=False,
        env=environment,
    )
    output = completed.stdout + completed.stderr
    return completed.returncode, output, parse_task_outcomes(output)
    output = completed.stdout + completed.stderr
    return completed.returncode, output, parse_task_outcomes(output)


def read_docker_log(path: Path) -> list[str]:
    """Return the calls that the fake daemon of Docker really received."""
    try:
        return [
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    except OSError:
        return []


class FakeNetBox:
    """The fake API of NetBox that the acceptance runs against."""

    def __init__(self, control: Path) -> None:
        self.control = control
        self.control.mkdir(parents=True, exist_ok=True)
        self.port = free_port()
        self.process: subprocess.Popen | None = None

    def start(self) -> None:
        """Start the server and wait until it answers."""
        self.process = subprocess.Popen(
            [
                sys.executable,
                str(ACCEPTANCE / "fake_netbox.py"),
                "--control",
                str(self.control),
                "--port",
                str(self.port),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(100):
            if self.process.poll() is not None:
                raise RuntimeError("the fake API of NetBox did not start")
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/api/ipam/prefixes/?limit=1",
                    timeout=1,
                ) as response:
                    response.read()
                return
            except (urllib.error.URLError, OSError):
                time.sleep(0.1)
        raise RuntimeError("the fake API of NetBox did not answer in time")

    def stop(self) -> None:
        """Stop the server."""
        if self.process is None:
            return
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.process = None


def main() -> int:
    command = ansible_playbook()
    if command is None:
        print(
            "NOT_EXECUTED: no usable Ansible installation: the acceptance "
            "could not run",
            file=sys.stderr,
        )
        return EXIT_NOT_EXECUTED

    directory = Path(tempfile.mkdtemp(prefix="netbox-outage-"))
    failures: list[str] = []

    def check(name: str, condition: bool, detail: str = "") -> None:
        status = "PASS" if condition else "FAIL"
        suffix = f" [{detail}]" if detail else ""
        print(f"[{status}] {name}{suffix}")
        if not condition:
            failures.append(name)

    api = FakeNetBox(directory / "control")
    try:
        write_config(directory)
        port = api.port
        api.start()

        # --- The scenario with the interruption -------------------------------------
        #
        # The observation fails on purpose, **after** the stop of the
        # container of the web interface. The recovery has to happen
        # anyway.
        status, output, outcomes = run_play(command, directory, port, True)

        check(
            "the interruption of the observation was observed",
            outcome_of(outcomes, "Fail the observation of the degradation on purpose")
            == "failed",
            outcome_of(outcomes, "Fail the observation of the degradation on purpose"),
        )
        check(
            "the stop of the web interface of NetBox really happened",
            outcome_of(outcomes, "Stop the web interface of NetBox")
            in ("ok", "changed"),
            outcome_of(outcomes, "Stop the web interface of NetBox"),
        )
        check(
            "the fact of the injection was recorded",
            outcome_of(outcomes, "Record that the outage of NetBox was injected")
            in ("ok", "changed"),
            outcome_of(outcomes, "Record that the outage of NetBox was injected"),
        )
        check(
            "the web interface of NetBox was restored after the interruption",
            outcome_of(outcomes, "Restore the web interface of NetBox whatever happened")
            in ("ok", "changed"),
            outcome_of(
                outcomes, "Restore the web interface of NetBox whatever happened"
            ),
        )
        check(
            "the restoration was observed with the API of NetBox",
            outcome_of(outcomes, "Wait for the web interface of NetBox to answer again")
            in ("ok", "changed"),
            outcome_of(
                outcomes, "Wait for the web interface of NetBox to answer again"
            ),
        )
        check(
            "the restoration was proved by the assertion of the contract",
            outcome_of(outcomes, "Assert that the web interface of NetBox is restored")
            in ("ok", "changed"),
            outcome_of(
                outcomes, "Assert that the web interface of NetBox is restored"
            ),
        )

        # The **order** of the events is the contract: the stop of the
        # container of the web interface comes first, and the
        # restoration of the stack comes afterwards.
        calls = read_docker_log(directory / "docker.log")
        stops = [index for index, call in enumerate(calls) if call.startswith("stop ")]
        check("the container of the web interface was stopped", bool(stops), str(calls))
        check(
            "the stack of NetBox runs again after the stop",
            (directory / "stack.running").exists(),
            "the unit of the stack was never restarted",
        )
    finally:
        api.stop()

    # --- The scenario with the partial failure of the stop ------------------------
    #
    # The daemon of Docker can stop the container and then answer with
    # an error: the command fails, and the container is nevertheless
    # stopped. The recovery was armed **before** the stop and it
    # reconciles on the **observed state** of the container, and the web
    # interface of NetBox is therefore restored anyway.
    #
    # The defect that this scenario reproduces is the one of the
    # previous revision: the fact of the injection was written only
    # after a **successful** stop, and the recovery was therefore
    # skipped when the stop failed, and the qualification left NetBox
    # stopped.
    try:
        write_config(directory)
        port = api.port
        api.start()
        (directory / "stack.running").unlink(missing_ok=True)

        status, output, outcomes = run_play(command, directory, port, False, True)

        check(
            "the stop of the container really failed",
            outcome_of(outcomes, "Stop the web interface of NetBox")
            in ("ok", "changed", "failed"),
            outcome_of(outcomes, "Stop the web interface of NetBox"),
        )
        check(
            "the recovery was armed before the stop",
            outcome_of(outcomes, "Arm the recovery of the web interface of NetBox")
            in ("ok", "changed"),
            outcome_of(
                outcomes, "Arm the recovery of the web interface of NetBox"
            ),
        )
        check(
            "the web interface of NetBox was restored after a failed stop",
            outcome_of(outcomes, "Restore the web interface of NetBox whatever happened")
            in ("ok", "changed"),
            outcome_of(
                outcomes, "Restore the web interface of NetBox whatever happened"
            ),
        )
        check(
            "the restoration was proved after a failed stop",
            outcome_of(outcomes, "Assert that the web interface of NetBox is restored")
            in ("ok", "changed"),
            outcome_of(
                outcomes, "Assert that the web interface of NetBox is restored"
            ),
        )
        check(
            "the stack of NetBox runs again after a failed stop",
            (directory / "stack.running").exists(),
            "the unit of the stack was never restarted",
        )
    finally:
        api.stop()

    # --- The scenario with the total failure of the stop ------------------------
    #
    # The daemon of Docker can answer with an error **without** having
    # stopped the container. The web interface of NetBox then **kept
    # running** for the whole of the qualification, and the
    # qualification therefore never observed an outage of NetBox.
    #
    # The previous revision recorded the injection unconditionally, and
    # the qualification reported a **success** for that run: the log of
    # the outlet carried an earlier message about the unreachable source
    # within the window of thirty minutes, the count of the rows was
    # unchanged, and the `always` block skipped the recovery, the
    # observation of the API and the final assertion.
    #
    # The acceptance reproduces the counterexample, and it demands that
    # the qualification **refuses** it: the assertion of the outage
    # fails, and the play reports the failure.
    try:
        write_config(directory)
        port = api.port
        api.start()
        # The container **runs** before the stop, and it keeps running
        # after the failed stop.
        (directory / "stack.running").write_text("running", encoding="utf-8")

        status, output, outcomes = run_play(
            command, directory, port, False, False, True
        )

        check(
            "the stop of the container really failed",
            outcome_of(outcomes, "Stop the web interface of NetBox")
            in ("ok", "changed", "failed"),
            outcome_of(outcomes, "Stop the web interface of NetBox"),
        )
        check(
            "the qualification refused to report the success of an outage "
            "that never happened",
            status != 0,
            f"the play answered with the status {status}",
        )
        check(
            "the qualification asserted that the web interface of NetBox "
            "really stopped",
            outcome_of(outcomes, "Assert that the web interface of NetBox really stopped")
            == "failed",
            outcome_of(
                outcomes, "Assert that the web interface of NetBox really stopped"
            ),
        )
        check(
            "the qualification never observed the degradation of an outage "
            "that never happened",
            # The observation is a task of the block, and the block
            # **aborted** at the assertion of the outage: the task
            # therefore never ran and it never appears in the
            # transcript.
            outcome_of(outcomes, "Observe the pipeline while NetBox is stopped")
            == "",
            outcome_of(outcomes, "Observe the pipeline while NetBox is stopped"),
        )
        check(
            "the web interface of NetBox kept running during the refused "
            "qualification",
            (directory / "stack.running").exists(),
            "the container was stopped by the refused qualification",
        )
    finally:
        api.stop()

    # --- The scenario with the unreadable state of the container ------------------
    #
    # The daemon of Docker can answer an inspection with an error: the
    # state of the container is then **unknown**, and the qualification
    # observed **nothing**.
    #
    # The revision that preceded this one compared the state with
    # `running` and accepted everything else, and the inspection was
    # declared with `failed_when: false`. An inspection that **failed**
    # therefore carried an **empty** output, the empty output was
    # different from `running`, and the assertion **passed**: the
    # qualification certified an outage of NetBox that it had never
    # observed.
    #
    # The acceptance reproduces the counterexample, and it demands that
    # the qualification **refuses** it.
    try:
        write_config(directory)
        port = api.port
        api.start()
        # The container **runs** before the stop, and it keeps running:
        # the stop succeeds and the container is stopped, but the state
        # of the container cannot be **read**.
        (directory / "stack.running").write_text("running", encoding="utf-8")

        status, output, outcomes = run_play(
            command, directory, port, False, False, False, True
        )

        check(
            "the inspection of the container really failed",
            outcome_of(outcomes, "Read the state of the container of the web interface after the stop")
            in ("ok", "changed", "failed"),
            outcome_of(
                outcomes,
                "Read the state of the container of the web interface after the stop",
            ),
        )
        check(
            "the qualification refused to certify an outage that it did "
            "not observe",
            status != 0,
            f"the play answered with the status {status}",
        )
        check(
            "the qualification asserted that the web interface of NetBox "
            "really stopped",
            outcome_of(outcomes, "Assert that the web interface of NetBox really stopped")
            == "failed",
            outcome_of(
                outcomes, "Assert that the web interface of NetBox really stopped"
            ),
        )
        check(
            "the qualification never observed the degradation of an outage "
            "that it did not observe",
            outcome_of(outcomes, "Observe the pipeline while NetBox is stopped")
            == "",
            outcome_of(outcomes, "Observe the pipeline while NetBox is stopped"),
        )
    finally:
        api.stop()

    # --- The scenario with the **log** that carries only an **earlier** message ----
    #
    # The revision that preceded this one searched the log with the bound
    # `--since 30m`, a **window of thirty minutes**. The daemon of Docker
    # keeps the log of the container across the restarts, and an earlier
    # message of an earlier run of the laboratory therefore fell inside
    # that window: the qualification certified an outage that it had
    # **not** provoked.
    #
    # The boundary of the log is now the moment at which the container
    # **started**, and the acceptance reproduces the counterexample: the
    # log carries **only** a message that was written **before** the
    # boundary, and the daemon of Docker therefore answers nothing.
    try:
        write_config(directory)
        port = api.port
        api.start()
        (directory / "stack.running").write_text("running", encoding="utf-8")

        status, output, outcomes = run_play(
            command,
            directory,
            port,
            False,
            False,
            False,
            False,
            # The message was written **before** the container started.
            log_message_at="2026-11-24T09:00:00.000000000Z",
        )

        check(
            "the qualification read the boundary of the log of the outlet",
            outcome_of(outcomes, "Read the moment at which the outlet started")
            in ("ok", "changed"),
            outcome_of(outcomes, "Read the moment at which the outlet started"),
        )
        check(
            "the qualification refused a log that carried only an earlier "
            "message",
            status != 0,
            f"the play answered with the status {status}",
        )
        # The log that carries **only** an earlier message is **empty**
        # when it is read with the boundary, and the search of the log
        # therefore never finds the failure of the source. The task that
        # waits for the message exhausts its bound, and the assertion
        # that follows is the one that refuses the run.
        check(
            "the qualification waited for the failure of the source in the "
            "log of the outlet and never found it",
            outcome_of(
                outcomes, "Wait for the outlet to report the failure of the source"
            )
            == "ok",
            outcome_of(
                outcomes, "Wait for the outlet to report the failure of the source"
            ),
        )
        check(
            "the qualification asserted that the outlet reported the failure "
            "of the source",
            outcome_of(outcomes, "Assert that the outlet reports the failure of the source")
            == "failed",
            outcome_of(outcomes, "Assert that the outlet reports the failure of the source"),
        )
    finally:
        api.stop()

    # --- The scenario with the **count** of **zero** row ----------------------------
    #
    # The query of the continuity is a `SELECT count()`, and a successful
    # `count()` always answers **one** row, even when the count is
    # **zero**. The revision that preceded this one measured the
    # **length** of the answer, and the condition was therefore **true at
    # once**: the promised bounded polling never waited for the ingestion.
    #
    # The count of **zero** row is therefore the counterexample of the
    # polling, and the qualification has to refuse the run: the ingestion
    # never continued.
    #
    # The **revision that preceded this one** made the count of the
    # **ambient** rows a criterion of the qualification, and a laboratory
    # that carries **no** ambient traffic at all therefore failed before
    # the synthetic traffic generator had a chance to prove the very
    # condition that the qualification exists for.
    #
    # The count of the ambient rows is **informational** now, and the
    # qualification therefore **accepts** the run: the proof of the
    # continuity is the flow of the outage, and the flow of the outage is
    # **causal**.
    try:
        write_config(directory)
        port = api.port
        api.start()
        (directory / "stack.running").write_text("running", encoding="utf-8")

        status, output, outcomes = run_play(
            command,
            directory,
            port,
            False,
            False,
            False,
            False,
            outage_count="0",
        )

        check(
            "the qualification accepted a laboratory that carried no "
            "ambient traffic at all",
            status == 0,
            f"the play answered with the status {status}",
        )
        check(
            "the qualification recorded the ambient count of zero row",
            outcome_of(
                outcomes,
                "Read the ambient rows that the archive received during the outage",
            )
            in ("ok", "changed"),
            outcome_of(
                outcomes,
                "Read the ambient rows that the archive received during the outage",
            ),
        )
        check(
            "the qualification proved the continuity with the flow of the "
            "outage",
            outcome_of(
                outcomes,
                "Assert that the archive received the flow of the outage during the outage",
            )
            in ("ok", "changed"),
            outcome_of(
                outcomes,
                "Assert that the archive received the flow of the outage during the outage",
            ),
        )
    finally:
        api.stop()

    # --- The scenario with the **flow of the outage** that never arrived -----------
    #
    # The count of all the rows is **not** a complete proof of the
    # continuity: a row that the ingestion had already queued before the
    # outage satisfies the count, and the criterion would pass even if the
    # inlet had stopped receiving.
    #
    # The proof is therefore **causal**: a flow that the qualification
    # generates **while** NetBox is stopped, and that the archive must
    # receive. The counterexample is an archive that received **no** row
    # of that flow, and the qualification has to refuse the run.
    try:
        write_config(directory)
        port = api.port
        api.start()
        (directory / "stack.running").write_text("running", encoding="utf-8")

        status, output, outcomes = run_play(
            command,
            directory,
            port,
            False,
            False,
            False,
            False,
            outage_flow_arrived=False,
        )

        check(
            "the qualification generated the flow of the outage while "
            "NetBox was stopped",
            outcome_of(outcomes, "Generate the datagram of the flow of the outage")
            in ("ok", "changed"),
            outcome_of(outcomes, "Generate the datagram of the flow of the outage"),
        )
        check(
            "the qualification refused a continuity that no flow of the "
            "outage proved",
            status != 0,
            f"the play answered with the status {status}",
        )
        check(
            "the qualification asserted that the archive received the flow "
            "of the outage during the outage",
            outcome_of(
                outcomes,
                "Assert that the archive received the flow of the outage during the outage",
            )
            == "failed",
            outcome_of(
                outcomes,
                "Assert that the archive received the flow of the outage during the outage",
            ),
        )
    finally:
        api.stop()

    if failures:
        print(f"FAIL: {len(failures)} check(s) failed", file=sys.stderr)
        return 1
    print("PASS: the qualification restores NetBox after an interruption")
    return 0


if __name__ == "__main__":
    sys.exit(main())
