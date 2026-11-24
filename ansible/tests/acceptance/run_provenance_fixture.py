#!/usr/bin/env python3
"""Acceptance of the file of the provenance of the enrichment.

The runner executes the **real** file `provenance.yml` of the role of
the integration through the engine of Ansible, against a simulated
guest. It observes the **arguments that the executor really received**
and the **outcome of every task**, and it therefore sees the defects
that a reading of the source of the task file cannot see.

The control that the acceptance exists for is the **scope of the path
of the datagram**. The file used to declare the path in the `vars` of
the task that writes the datagram, and the `vars` of a task have the
scope of that task alone: the task that sent the datagram therefore
read an undefined path, and the task that removed the file removed
nothing. The acceptance runs the file and observes that the sender
received a path that it could read, and that the file was removed.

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

sys.path.insert(0, str(ACCEPTANCE.parent))

from netflow_v9 import (  # noqa: E402
    MalformedDatagram,
    address_of,
    decode_netflow_v9,
    integer_of,
)

# The exit status of a run that could not be executed at all. It is
# distinct from a failure of a check, so that a skipped acceptance is
# never read as a green gate.
EXIT_NOT_EXECUTED = 3

# The identifier of the run of the acceptance. The play of the
# acceptance supplies it, and the discriminator of the run is derived
# from it.
ACCEPTANCE_RUN_ID = "acceptance-run"

# The **identity of the exporter** of the fixture. The address is the
# address that the sender binds to, and it is the address that the
# collector is expected to resolve. The name is the name that the
# static metadata of the outlet attaches to that address, and it is the
# name that the outlet of the laboratory declares for the exporter
# `ubuntu-flow-collector-01`.
PROVENANCE_SOURCE_ADDRESS = "127.0.0.1"
PROVENANCE_EXPORTER_NAME = "ubuntu-flow-collector-01"


def write_outlet_declaration(
    directory: Path,
    source_address: str = PROVENANCE_SOURCE_ADDRESS,
    exporter_name: str = PROVENANCE_EXPORTER_NAME,
) -> Path:
    """Write the declaration of the outlet of the analytics path.

    The qualification reads the declaration of the outlet from the
    guest, because the declaration is the authority on the names of
    the exporters. The acceptance therefore writes a declaration that
    carries the exporter of the fixture, and it points the
    configuration directory of the role at it.

    The declaration carries the **static** provider with the exporter
    of the fixture, exactly as the outlet of the laboratory does.
    """
    config = directory / "outlet-config"
    config.mkdir(parents=True, exist_ok=True)
    declaration = config / "outlet.yaml"
    declaration.write_text(
        "metadata:\n"
        "  providers:\n"
        "    - type: static\n"
        "      exporters:\n"
        f"        {source_address}/32:\n"
        f"          name: {exporter_name}\n"
        "networks:\n"
        "  networks:\n"
        "    192.168.50.0/24:\n"
        "      name: lab-internal\n"
        "      role: internal\n"
        "      tenant: laboratory\n",
        encoding="utf-8",
    )
    return config


def ansible_playbook() -> list[str] | None:
    """Return the command that runs a playbook, or None.

    A nix installation wraps the Ansible entry point in a script that
    adds the site-packages of its own interpreter to the path. The
    wrapper is parsed here, so that the acceptance runs with exactly the
    Ansible installation the operator runs.
    """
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


def write_config(directory: Path, port: int) -> None:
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

    return outcomes


def outcome_of(outcomes: dict, name: str) -> str:
    """Return the outcome of the task whose name ends with the given one."""
    for recorded, status_of in outcomes.items():
        if recorded.endswith(name):
            return status_of["status"]
    return ""


class Listener:
    """The UDP listener that receives the datagram of the provenance.

    The acceptance proves that the **real** generator writes a datagram
    that a **real** decoder reads, and it proves it on the **wire**: the
    listener receives the datagram that the real sender put on the wire.

    The listener is a plain UDP socket of the control host, and it
    answers the port that the role is told to send to.
    """

    def __init__(self) -> None:
        import socket

        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.settimeout(10)
        self.port = int(self.socket.getsockname()[1])

    def receive(self) -> bytes:
        """Return the datagram that the listener received."""
        try:
            return self.socket.recv(65535)
        except OSError:
            return b""

    def close(self) -> None:
        """Release the socket of the listener."""
        self.socket.close()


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

    def requests(self) -> int:
        """Return the number of the requests that the server answered."""
        try:
            return int(
                (self.control / "requests").read_text(encoding="utf-8").strip() or 0
            )
        except (OSError, ValueError):
            return 0

        except (OSError, ValueError):
            return 0


def run_play(
    command: list[str],
    directory: Path,
    port: int,
    records: Path,
    listener_port: int,
    provenance_port: int,
    destination_port: int,
    source_address: str = PROVENANCE_SOURCE_ADDRESS,
    exporter_name: str = PROVENANCE_EXPORTER_NAME,
    observed_address: str = PROVENANCE_SOURCE_ADDRESS,
    source_role: str = "provenance",
    source_name: str = "netbox-provenance",
    second_row: bool = False,
    second_address: str = PROVENANCE_SOURCE_ADDRESS,
    second_exporter_name: str = PROVENANCE_EXPORTER_NAME,
    second_source_name: str = "netbox-provenance",
    second_source_role: str = "provenance",
    destination_name: str = "",
    destination_role: str = "",
) -> tuple[int, str, dict]:
    """Run the acceptance play and return its outcome."""
    environment = dict(os.environ)
    site_packages = python_path()
    if site_packages:
        existing = environment.get("PYTHONPATH", "")
        environment["PYTHONPATH"] = (
            f"{site_packages}{os.pathsep}{existing}" if existing else site_packages
        )
    environment["ANSIBLE_CALLBACK_PLUGINS"] = str(ACCEPTANCE / "callback_plugins")
    environment["ANSIBLE_CALLBACKS_ENABLED"] = "record_commands"
    environment["PROVENANCE_ACCEPTANCE_RECORD"] = str(records)
    # The fake `docker` of the acceptance is put first on the PATH, so
    # that the role reaches the daemon of Docker instead of failing on
    # its absence.
    environment["PATH"] = (
        f"{ACCEPTANCE / 'library_shim'}{os.pathsep}{environment.get('PATH', '')}"
    )
    # The **real** programs of the deployment. The shims of the
    # acceptance delegate to them, and the acceptance therefore exercises
    # the real generator and the real sender instead of a fake that
    # writes a marker.
    environment["NETBOX_ACCEPTANCE_PROVENANCE_FLOW"] = str(
        ROOT / "roles" / "flow_akvorado_netbox" / "files" / "netbox_provenance_flow"
    )
    environment["NETBOX_ACCEPTANCE_PROVENANCE_SEND"] = str(
        ROOT / "roles" / "flow_akvorado_netbox" / "files" / "netbox_provenance_send"
    )
    # The **discriminator** of the run. The fake archive of the
    # acceptance answers a row only for the port of this very run, and
    # the acceptance therefore observes that the rows that the
    # qualification accepted are the rows of this run.
    environment["NETBOX_ACCEPTANCE_PROVENANCE_PORT"] = str(provenance_port)
    environment["NETBOX_ACCEPTANCE_PROVENANCE_DESTINATION_PORT"] = str(
        destination_port
    )
    # The **identity of the exporter** that the collector resolved. The
    # fake archive answers the address and the name of the exporter,
    # and the acceptance therefore observes the identity of the
    # exporter **at the collector**.
    environment["NETBOX_ACCEPTANCE_PROVENANCE_SOURCE_ADDRESS"] = observed_address
    environment["NETBOX_ACCEPTANCE_PROVENANCE_EXPORTER_NAME"] = exporter_name
    # The **name** and the **role** of the provenance in the rows of the
    # archive. They are **separate** declarations of NetBox, and the
    # acceptance therefore reproduces the counterexample in which the
    # name is right and the role is wrong.
    environment["NETBOX_ACCEPTANCE_PROVENANCE_SRC_NAME"] = source_name
    environment["NETBOX_ACCEPTANCE_PROVENANCE_SRC_ROLE"] = source_role
    # The **enrichment of the destination**. The outlet enriches the
    # **two** ends of the flow, and the qualification accepts the pair of
    # the name and of the role on either end.
    environment["NETBOX_ACCEPTANCE_PROVENANCE_DST_NAME"] = destination_name
    environment["NETBOX_ACCEPTANCE_PROVENANCE_DST_ROLE"] = destination_role
    # The **second** row of the answer of the archive. The counterexample
    # of the identity of the exporter is an answer that carries the
    # address and the name in **two different** rows.
    if second_row:
        environment["NETBOX_ACCEPTANCE_PROVENANCE_SECOND_ROW"] = "yes"
        environment["NETBOX_ACCEPTANCE_PROVENANCE_2ND_SOURCE_ADDRESS"] = second_address
        environment["NETBOX_ACCEPTANCE_PROVENANCE_2ND_EXPORTER_NAME"] = second_exporter_name
        environment["NETBOX_ACCEPTANCE_PROVENANCE_2ND_SRC_NAME"] = second_source_name
        environment["NETBOX_ACCEPTANCE_PROVENANCE_2ND_SRC_ROLE"] = second_source_role
        # The **second** row carries the **same** discriminator as the
        # first one: the two rows belong to the **same** flow, and the
        # predicate of the qualification is therefore evaluated on the
        # two of them.
        environment["NETBOX_ACCEPTANCE_PROVENANCE_2ND_PORT"] = str(provenance_port)
        environment["NETBOX_ACCEPTANCE_PROVENANCE_2ND_DESTINATION_PORT"] = str(
            destination_port
        )
    # The **fake archive** of the acceptance. The fake evaluates the
    # predicate of the query against the rows that it simulates, and the
    # qualification therefore observes a **real** evaluation of its
    # predicate and not a constant.
    environment["NETBOX_ACCEPTANCE_CLICKHOUSE"] = str(
        ACCEPTANCE / "library_shim" / "clickhouse"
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
        f"flow_akvorado_netbox_provenance_listener=127.0.0.1:{listener_port}",
        "-e",
        '{"flow_akvorado_netbox_internal_networks": {"192.168.50.0/24": {}}}',
        "-e",
        "flow_akvorado_netbox_provenance_source_id=256",
        "-e",
        "flow_akvorado_netbox_provenance_sequence=0",
        # The **declaration of the outlet**. The qualification reads the
        # names of the exporters from the declaration, and the acceptance
        # therefore points the configuration directory of the role at the
        # declaration that it wrote.
        "-e",
        f"flow_akvorado_netbox_config_dir={directory / 'outlet-config'}",
        # The **address of the exporter**. The socket of the sender
        # binds to it, and it is the address that the collector is
        # expected to resolve.
        "-e",
        f"flow_akvorado_netbox_provenance_source_address={source_address}",
        # The **indexes of the interfaces** and the **rate of the
        # sampling**. The outlet of Akvorado refuses a flow whose two
        # indexes are zero and a flow whose rate is zero.
        "-e",
        "flow_akvorado_netbox_provenance_input_interface=2",
        "-e",
        "flow_akvorado_netbox_provenance_output_interface=2",
        "-e",
        "flow_akvorado_netbox_provenance_sampling_rate=1",
    ]
    completed = subprocess.run(
        command
        + ["-i", str(directory / "inventory.ini")]
        + definitions
        + [str(ACCEPTANCE / "provenance_fixture.yml")],
        cwd=str(directory),
        capture_output=True,
        text=True,
        check=False,
        env=environment,
    )
    output = completed.stdout + completed.stderr
    return completed.returncode, output, parse_task_outcomes(output)


def read_records(path: Path) -> dict:
    """Return the commands that the executor really ran.

    The name of a task that a role ran carries the name of the role as
    its prefix, and the helper therefore answers with the command of the
    task whose name **ends** with the name that the caller asks for.
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return payload


def command_of(records: dict, name: str) -> dict | None:
    """Return the command of the task whose name ends with the given one."""
    for recorded, payload in records.items():
        if recorded.endswith(name):
            return payload
    return None


def main() -> int:
    command = ansible_playbook()
    if command is None:
        print(
            "NOT_EXECUTED: no usable Ansible installation: the acceptance "
            "could not run",
            file=sys.stderr,
        )
        return EXIT_NOT_EXECUTED

    directory = Path(tempfile.mkdtemp(prefix="netbox-provenance-"))
    failures: list[str] = []

    # The **discriminator** of the run.
    #
    # The role derives the port of the source of the flow from the
    # identifier of the run **and from the name of the phase**, and the
    # acceptance derives it the very same way: the fake archive of the
    # acceptance therefore answers the rows of this very run, and the
    # acceptance observes that the rows that the qualification accepted
    # are the rows of this run.
    #
    # The derivation is reproduced here rather than read from the role:
    # the acceptance checks the **behaviour** of the role, and a
    # derivation that the role changed would then make the fake archive
    # answer no row at all, and the acceptance would report the change.
    #
    # The **phase** is part of the derivation. The qualification of the
    # provenance and the qualification of the outage are two **phases**
    # of the same run, and a discriminator that was **not** specific to
    # the phase would make the two flows indistinguishable: the proof of
    # the continuity of the outage would then accept a row of the flow of
    # the provenance.
    provenance_port = (
        int(
            hashlib.md5(
                f"{ACCEPTANCE_RUN_ID}:provenance".encode("utf-8")
            ).hexdigest(),
            16,
        )
        % 49152
    ) + 1024
    # The **second** half of the discriminator: the port of the
    # destination. The role derives it with a **different** digest of the
    # identifier of the run and of the phase, and the acceptance
    # reproduces that derivation here.
    destination_port = (
        int(
            hashlib.sha1(
                f"{ACCEPTANCE_RUN_ID}:provenance".encode("utf-8")
            ).hexdigest(),
            16,
        )
        % 49152
    ) + 1024

    def check(name: str, condition: bool, detail: str = "") -> None:
        status = "PASS" if condition else "FAIL"
        suffix = f" [{detail}]" if detail else ""
        print(f"[{status}] {name}{suffix}")
        if not condition:
            failures.append(name)

    api = FakeNetBox(directory / "control")
    listener = Listener()
    records = directory / "records.json"
    try:
        write_config(directory, api.port)
        write_outlet_declaration(directory)
        api.start()
        status, output, outcomes = run_play(
            command,
            directory,
            api.port,
            records,
            listener.port,
            # The **discriminator** of the run. The port is derived the
            # same way that the role derives it, so that the fake
            # archive answers the rows of this very run.
            provenance_port,
            destination_port,
        )

        # The play itself has to succeed: the file of the provenance runs
        # against a guest that answers everything, and a failure of the
        # play is a failure of the file.
        check("the file of the provenance runs without a failure", status == 0)

        executed = read_records(records)

        # The **sender** has to receive a path that it can read. The
        # defect that the acceptance guards against is a path that the
        # task that sends the datagram reads as undefined, and the
        # sender therefore receives no path at all.
        sender = command_of(executed, "Put the datagram of the flow of the provenance on the wire")
        check(
            "the sender received a path that it could read",
            sender is not None and sender.get("rc") == 0,
            json.dumps(sender) if sender else "the sender did not run",
        )

        # The **generator** has to receive a path as well, and the file
        # has to be the file that the sender read.
        generator = command_of(executed, "Generate the datagram of the flow of the provenance")
        check(
            "the generator received a path that it could write",
            generator is not None and generator.get("rc") == 0,
            json.dumps(generator) if generator else "the generator did not run",
        )

        if generator and sender:
            generated = re.search(r"--output\s+(\S+)", generator.get("cmd", ""))
            sent = re.search(r"--file\s+(\S+)", sender.get("cmd", ""))
            check(
                "the generator and the sender used the same path",
                bool(generated)
                and bool(sent)
                and generated.group(1) == sent.group(1),
                f"{generated.group(1) if generated else 'absent'} / "
                f"{sent.group(1) if sent else 'absent'}",
            )
            check(
                "the path of the datagram was not empty",
                bool(sent) and sent.group(1) not in ("", "None", "undefined"),
                sent.group(1) if sent else "absent",
            )
            check(
                "the path of the datagram was not the literal of an undefined "
                "variable",
                bool(sent) and "undefined" not in sent.group(1).lower(),
                sent.group(1) if sent else "absent",
            )
            check(
                "the path of the datagram was a temporary file",
                bool(sent) and sent.group(1).endswith(".netflow"),
                sent.group(1) if sent else "absent",
            )

        # The **removal** has to run: the datagram of the flow is not
        # left behind on the disk of the guest. The removal is a task of
        # the module `file` and not a command, and the acceptance
        # therefore observes the **outcome** of the task.
        removal = None
        for recorded, status_of in outcomes.items():
            if recorded.endswith(
                "Remove the datagram of the flow of the provenance"
            ):
                removal = status_of
                break
        check(
            "the datagram of the flow was removed",
            removal is not None and removal["status"] in ("ok", "changed"),
            json.dumps(removal) if removal else "the removal did not run",
        )

        # The API of NetBox has really been read: the qualification
        # reads the prefix of the provenance and it does not invent it.
        check("the API of NetBox was read", api.requests() >= 1, str(api.requests()))

        # --- The **real** ingestion of the datagram -------------------------------
        #
        # The datagram that the **real** generator wrote and that the
        # **real** sender put on the wire is received here, and it is
        # decoded with the **independent** decoder of RFC 3954.
        #
        # The acceptance therefore proves that the bytes that reach the
        # listener are a datagram that a collector can read, and it
        # proves that the record of the flow carries the values that the
        # qualification declared. A fake generator and a fake sender
        # proved neither.
        datagram = listener.receive()
        check(
            "the datagram of the provenance really reached the wire",
            len(datagram) > 0,
            f"{len(datagram)} byte(s)",
        )

        decoded: dict = {}
        if datagram:
            try:
                decoded = decode_netflow_v9(datagram)
                check(
                    "the datagram of the wire is a datagram of RFC 3954",
                    True,
                    f"{len(datagram)} byte(s)",
                )
            except MalformedDatagram as error:
                check(
                    "the datagram of the wire is a datagram of RFC 3954",
                    False,
                    str(error),
                )

        if decoded:
            templates = decoded.get("templates", {})
            records = decoded.get("records", [])
            check(
                "the datagram carries the template of the record",
                256 in templates,
                str(sorted(templates)),
            )
            fields = dict(templates.get(256, []))
            check(
                "the template declares the descriptors of the fields",
                fields.get(8) == 4
                and fields.get(12) == 4
                and fields.get(4) == 1
                and fields.get(22) == 4
                and fields.get(21) == 4
                and fields.get(2) == 8
                and fields.get(1) == 8,
                json.dumps(fields),
            )
            check(
                "the template declares the indexes of the interfaces",
                # `INPUT_SNMP` is 10 and `OUTPUT_SNMP` is 14, and the
                # enricher of the outlet of Akvorado refuses a flow
                # whose two indexes are zero.
                fields.get(10) == 4
                and fields.get(14) == 4,
                json.dumps(fields),
            )
            check(
                "the template declares the rate of the sampling",
                # `SAMPLING_INTERVAL` is 34, and the enricher of the
                # outlet refuses a flow whose rate is zero when the
                # outlet declares no default rate.
                fields.get(34) == 4,
                json.dumps(fields),
            )
            check(
                "the datagram carries exactly one record of the flow",
                len(records) == 1,
                str(len(records)),
            )

        if decoded and decoded.get("records"):
            record = decoded["records"][0]
            check(
                "the record carries the source address of the provenance",
                address_of(record[8]) == "198.51.100.1",
                address_of(record[8]),
            )
            check(
                "the record carries the destination of the flow",
                address_of(record[12]) == "192.168.50.69",
                address_of(record[12]),
            )
            check(
                "the record carries the discriminator of the run",
                integer_of(record[7]) == provenance_port,
                f"{integer_of(record[7])} against {provenance_port}",
            )
            check(
                "the record carries the second half of the discriminator",
                integer_of(record[11]) == destination_port,
                f"{integer_of(record[11])} against {destination_port}",
            )
            check(
                "the record carries the protocol of the flow",
                record[4][0] == 6,
                str(record[4][0]),
            )
            check(
                "the record carries the counters of the flow",
                integer_of(record[2]) == 100 and integer_of(record[1]) == 10000,
                f"{integer_of(record[2])} packets and "
                f"{integer_of(record[1])} octets",
            )
            check(
                "the record carries the switched times of the exporter",
                integer_of(record[22]) <= integer_of(record[21]),
                f"{integer_of(record[22])} and {integer_of(record[21])}",
            )
            check(
                "the record carries a nonzero index of the input interface",
                # The enricher of the outlet of Akvorado refuses a flow
                # whose `InIf` and whose `OutIf` are both zero.
                integer_of(record[10]) > 0,
                str(integer_of(record[10])),
            )
            check(
                "the record carries a nonzero index of the output interface",
                integer_of(record[14]) > 0,
                str(integer_of(record[14])),
            )
            check(
                "the record carries a nonzero rate of the sampling",
                # The enricher of the outlet refuses a flow whose rate is
                # zero when the outlet declares no default rate, and the
                # laboratory declares none.
                integer_of(record[34]) > 0,
                str(integer_of(record[34])),
            )

        # The **scope** of the path of the datagram. A path that a task
        # declares in its own `vars` is visible to that task alone, and
        # the task that sends the datagram would therefore read an
        # undefined path. The acceptance therefore refuses a file that
        # declares the path that way, whatever the execution observed.
        #
        # The check is on the **source** of the file and not only on the
        # execution: a file that declares the path in the `vars` of a
        # task is a defect even when the execution happens to find the
        # path elsewhere.
        source = (
            ROOT / "roles" / "flow_akvorado_netbox" / "tasks" / "provenance.yml"
        ).read_text(encoding="utf-8")
        scoped = []
        for block in source.split("\n- name: ")[1:]:
            if "flow_akvorado_netbox_provenance_datagram_file" not in block:
                continue
            variables = block.split("\n  vars:", 1)
            if len(variables) > 1:
                scoped.append(variables[0].splitlines()[0].strip())
        check(
            "no task declares the path of the datagram in its own variables",
            not scoped,
            ", ".join(scoped),
        )

        # --- The identity of the exporter at the collector --------------------------
        #
        # The qualification observes the identity of the exporter **at
        # the collector**, and it accepts **only** the intended
        # identity. The acceptance therefore reproduces the
        # counterexample of the review: the daemon of Docker forwards
        # the datagram through a NAT that may replace the source address
        # with the address of the gateway of the bridge, and the
        # collector then resolves **another** exporter.
        #
        # The qualification must **refuse** that run: a qualification
        # that certified a provenance attributed to another exporter
        # would prove nothing about the identity of the exporter.
        try:
            write_config(directory, api.port)
            # The declaration of the outlet is **unchanged**: the
            # laboratory declares the exporter of the fixture, and the
            # declaration is not what the defect changes. The defect is
            # in the **transport**: the daemon of Docker forwards the
            # datagram through a NAT that replaces the source address.
            write_outlet_declaration(directory)
            api.start()
            # The socket of the sender still binds to the address of
            # the fixture: the binding is **not** the defect. The
            # daemon of Docker forwards the datagram through a NAT
            # that replaces the source address, and the **collector**
            # therefore resolves the gateway of the bridge.
            status, output, outcomes = run_play(
                command,
                directory,
                api.port,
                records,
                listener.port,
                provenance_port,
                destination_port,
                source_address=PROVENANCE_SOURCE_ADDRESS,
                exporter_name=PROVENANCE_EXPORTER_NAME,
                observed_address="172.17.0.1",
            )

            check(
                "the qualification refused a provenance that the collector "
                "attributed to another exporter",
                status != 0,
                f"the play answered with the status {status}",
            )
            check(
                "the qualification asserted the identity of the exporter "
                "that the collector resolved",
                outcome_of(
                    outcomes,
                    "Assert that the enrichment of the flow of the provenance "
                    "is NetBox-derived",
                )
                == "failed",
                outcome_of(
                    outcomes,
                    "Assert that the enrichment of the flow of the provenance "
                    "is NetBox-derived",
                ),
            )
        finally:
            api.stop()

        # --- The counterexample of the **role** of the provenance -------------------
        #
        # The name of the provenance and the role of the provenance are
        # **two separate** declarations of NetBox, and the role
        # `provenance` is a **substring** of the name `netbox-provenance`.
        # The revision that preceded this one searched the **whole** output
        # for the name and for the role, and the two searches were
        # **vacuous**: the search for the role was satisfied by the
        # **name** of the row, and a row that carried the right name and
        # the **wrong** role therefore passed the assertion.
        #
        # The counterexample is a row whose source carries the **right
        # name** and the **wrong role**, and the qualification has to
        # **refuse** it: the row carries no enriched attribute.
        try:
            write_config(directory, api.port)
            write_outlet_declaration(directory)
            api.start()
            status, output, outcomes = run_play(
                command,
                directory,
                api.port,
                records,
                listener.port,
                provenance_port,
                destination_port,
                source_address=PROVENANCE_SOURCE_ADDRESS,
                exporter_name=PROVENANCE_EXPORTER_NAME,
                observed_address=PROVENANCE_SOURCE_ADDRESS,
                source_name="netbox-provenance",
                source_role="UNCLASSIFIED",
            )

            check(
                "the qualification refused a provenance whose role was wrong",
                status != 0,
                f"the play answered with the status {status}",
            )
            check(
                "the qualification asserted the enrichment of the flow "
                "structurally",
                outcome_of(
                    outcomes,
                    "Assert that the enrichment of the flow of the provenance "
                    "is NetBox-derived",
                )
                == "failed",
                outcome_of(
                    outcomes,
                    "Assert that the enrichment of the flow of the provenance "
                    "is NetBox-derived",
                ),
            )
        finally:
            api.stop()

        # --- The counterexample of the **identity** in **two rows** ----------------
        #
        # The revision that preceded this one searched the **whole** output
        # for the address and for the name, and the two searches were
        # **separate**: two rows that carry the address and the name
        # **separately** satisfied both of them, and neither of the two
        # rows carried the pair that the qualification is about.
        #
        #   Row 1: 172.18.0.1     ubuntu-flow-collector-01
        #   Row 2: 192.168.50.69  wrong-exporter
        try:
            write_config(directory, api.port)
            write_outlet_declaration(directory)
            api.start()
            status, output, outcomes = run_play(
                command,
                directory,
                api.port,
                records,
                listener.port,
                provenance_port,
                destination_port,
                source_address=PROVENANCE_SOURCE_ADDRESS,
                exporter_name=PROVENANCE_EXPORTER_NAME,
                observed_address="172.17.0.1",
                second_row=True,
                second_address=PROVENANCE_SOURCE_ADDRESS,
                second_exporter_name="wrong-exporter",
            )

            check(
                "the qualification refused a provenance whose address and "
                "whose name were in two different rows",
                status != 0,
                f"the play answered with the status {status}",
            )
            check(
                "the qualification asserted the identity of the exporter "
                "that the collector resolved",
                outcome_of(
                    outcomes,
                    "Assert that the enrichment of the flow of the provenance "
                    "is NetBox-derived",
                )
                == "failed",
                outcome_of(
                    outcomes,
                    "Assert that the enrichment of the flow of the provenance "
                    "is NetBox-derived",
                ),
            )
        finally:
            api.stop()

        # --- The counterexample of the **enrichment** and of the **identity** -----
        #
        # The two assertions of the revision that preceded this one were
        # **separate** existential assertions over **different** subsets of
        # the answer, and their combination is **not** the invariant:
        #
        #   exists r: E(r) and I(r)
        #
        # is **not** the same as
        #
        #   (exists r: E(r)) and (exists r: I(r))
        #
        # The counterexample is the answer that carries the **enrichment**
        # in one row and the **identity of the exporter** in another one,
        # and **neither** of the two rows carries the two of them:
        #
        #   | Column          | Row A             | Row B             |
        #   | --------------- | ----------------- | ----------------- |
        #   | SrcNetName      | netbox-provenance | netbox-provenance |
        #   | SrcNetRole      | provenance        | UNCLASSIFIED      |
        #   | ExporterAddress | Correct           | Correct           |
        #   | ExporterName    | wrong-exporter    | Correct           |
        #
        # The revision that preceded this one passed the run: the
        # enrichment existed in Row A and the identity existed in Row B.
        # The predicate is now **one** predicate, and the qualification
        # therefore **refuses** the run.
        try:
            write_config(directory, api.port)
            write_outlet_declaration(directory)
            api.start()
            status, output, outcomes = run_play(
                command,
                directory,
                api.port,
                records,
                listener.port,
                provenance_port,
                destination_port,
                source_address=PROVENANCE_SOURCE_ADDRESS,
                exporter_name="wrong-exporter",
                observed_address=PROVENANCE_SOURCE_ADDRESS,
                source_name="netbox-provenance",
                source_role="provenance",
                second_row=True,
                second_address=PROVENANCE_SOURCE_ADDRESS,
                second_exporter_name=PROVENANCE_EXPORTER_NAME,
                second_source_name="netbox-provenance",
                second_source_role="UNCLASSIFIED",
            )

            check(
                "the qualification refused a provenance whose enrichment and "
                "whose identity of the exporter were in two different rows",
                status != 0,
                f"the play answered with the status {status}",
            )
            check(
                "the qualification asserted the whole of the predicate on "
                "one row",
                outcome_of(
                    outcomes,
                    "Assert that the enrichment of the flow of the provenance "
                    "is NetBox-derived",
                )
                == "failed",
                outcome_of(
                    outcomes,
                    "Assert that the enrichment of the flow of the provenance "
                    "is NetBox-derived",
                ),
            )
        finally:
            api.stop()

        # --- The counterexample of the **name** with the right address ------------
        #
        # The address is right and the name is wrong: the collector
        # resolved the right exporter and attached another name to it, and
        # the qualification therefore has to refuse the run.
        try:
            write_config(directory, api.port)
            write_outlet_declaration(directory)
            api.start()
            status, output, outcomes = run_play(
                command,
                directory,
                api.port,
                records,
                listener.port,
                provenance_port,
                destination_port,
                source_address=PROVENANCE_SOURCE_ADDRESS,
                exporter_name="wrong-exporter",
                observed_address=PROVENANCE_SOURCE_ADDRESS,
            )

            check(
                "the qualification refused a provenance whose name of the "
                "exporter was wrong",
                status != 0,
                f"the play answered with the status {status}",
            )
            check(
                "the qualification asserted the identity of the exporter "
                "that the collector resolved",
                outcome_of(
                    outcomes,
                    "Assert that the enrichment of the flow of the provenance "
                    "is NetBox-derived",
                )
                == "failed",
                outcome_of(
                    outcomes,
                    "Assert that the enrichment of the flow of the provenance "
                    "is NetBox-derived",
                ),
            )
        finally:
            api.stop()
    finally:
        api.stop()
        listener.close()

    if failures:
        print(f"FAIL: {len(failures)} check(s) failed", file=sys.stderr)
        return 1
    print(
        "PASS: the file of the provenance runs and the path of the datagram "
        "is known"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
