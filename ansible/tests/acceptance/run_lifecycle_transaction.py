#!/usr/bin/env python3
"""Acceptance of the *whole* PolyStrata deployment lifecycle.

The runner of `run_engine_transaction.py` exercises the build
transaction and the activation transaction, each one against a guest
that it prepares itself. That is what made it possible for the two
transactions to be green while the lifecycle between them was broken:
a guest that the runner prepared has no trace of the transaction that
the previous run committed, and a guest that the runner prepared has
no record of the phase that the previous run reached.

This runner exercises the two roles *together* and *sequentially*, in
the order in which the deployment runs them, against one guest that
keeps its state between the runs:

1. A *fresh installation*, end to end. The guest carries no engine at
   all. The build has to compile the first engine without a rollback
   target, the activation has to accept the state that the build left
   behind, and the deployment has to succeed.

2. A *replacement*, end to end. The guest carries the engine of the
   previous model. The build moves it aside, the activation replaces it,
   and the deployment has to succeed.

3. The *run after the cleanup*. The guest carries the state that the
   previous run committed: an engine in place, no preserved engine and
   a committed transaction record. The deployment has to classify that
   state as an unchanged deployment and has to succeed. The cleanup of
   the previous run must not have deleted the record of the committed
   deployment: without it, this run finds an executable at the expected
   path and no record, which is what an interrupted upgrade leaves
   behind, and the state cannot be established.

4. An *interrupted preservation*. The guest carries a preserved engine
   and a new engine in place, but no identity: the preservation was
   interrupted between the move of the engine and the writing of its
   identity. A rollback has to refuse it before it moves anything.

5. The *counterexamples of the state contract*. A committed engine
   whose bytes changed behind the back of the record, a committed
   record that carries no identity, a committed deployment whose active
   engine is gone, and a guest that carries an engine and no record at
   all: every one of them has to be read as an unknown state, and the
   build has to refuse the last one without touching the guest.

6. The *mutation control* of the committed identity. A helper that
   records the identity of the committed engine and never checks it
   does not enforce anything, and the acceptance has to observe the
   difference between the two helpers.

7. The *interrupted cleanup*. The commit of a deployment and the
   removal of its recovery copy are two separate operations, and an
   interruption between them leaves a committed deployment that still
   carries the recovery copy of the engine that it replaced. That
   leftover is not the rollback target of the next replacement: the
   engine that the record committed is. The scenario runs the whole
   sequence -- the deployment, the commit, the interrupted cleanup, the
   next deployment, the failure of the next activation and the rollback
   -- and the engine that comes back has to be the engine that the
   record committed.

8. The *negative controls* of the recovery-artifact contract. A
   removal that manufactures a commit out of an uncommitted deployment,
   and an orphan recovery directory that is accepted as a rollback
   target, have to be refused.

The guests that stand for an installation that **predates** the
transaction records carry an engine and no record, which is exactly the
state that an interrupted upgrade leaves behind. The build refuses such
a guest by default, and the acceptance resolves it with the explicit
adoption of the engine, which is the protocol that a real deployment of
such a guest has to go through.

The assertions are made on the *task outcomes* and not on the presence
of a task banner in the transcript, and the exit status of every play is
asserted as well. Ansible's block semantics make that difference
decisive: an outer ``rescue`` can recover an inner failure and let the
execution continue, so the presence of a name in the transcript proves
nothing about the outcome of the task.

Every scenario carries a *negative control*: the mutation of the
lifecycle that has to turn the acceptance red. A suite that stays
green when the lifecycle is broken proves nothing about the lifecycle.

The runner needs the Ansible CLI and a writable temporary directory.
When there is no usable Ansible installation the acceptance is NOT
EXECUTED, which is reported with its own exit status and never as a
pass.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
ACCEPTANCE = Path(__file__).resolve().parent

# The exit status of a run that could not be executed at all. It is
# distinct from a failure of a check, so that a skipped acceptance is
# never read as a green gate.
EXIT_NOT_EXECUTED = 3

# The fingerprint that the stub of the upstream procedure writes into
# the metadata of the engine that it builds. The acceptance play passes
# it as the fingerprint of the pinned source.
SOURCE_FINGERPRINT = "fingerprint"


def ansible_playbook() -> list[str] | None:
    """Return the command that runs a playbook, or None.

    A nix or venv installation wraps the Ansible entry point in a
    script that adds its dependencies to ``sys.path``. The wrapper is
    parsed here, so that the acceptance runs with exactly the Ansible
    installation the operator runs.
    """
    import re

    executable = shutil.which("ansible-playbook")
    if executable is None:
        return None
    wrapper = Path(executable).resolve()
    for candidate in (wrapper, wrapper.parent / ".ansible-wrapped"):
        if not candidate.is_file():
            continue
        text = candidate.read_text(encoding="utf-8", errors="replace")
        first = text.splitlines()[0] if text else ""
        match = re.match(r"^#!\s*(/nix/store/\S+/bin/python3[\d.]*)", first)
        if match:
            return [match.group(1), str(ACCEPTANCE / "_ansible_runner.py")]
    return [str(wrapper)]


def python_path() -> str:
    """Return the site-packages of the Ansible installation, if any."""
    import re

    executable = shutil.which("ansible-playbook")
    if executable is None:
        return ""
    wrapper = Path(executable).resolve()
    for candidate in (wrapper, wrapper.parent / ".ansible-wrapped"):
        if not candidate.is_file():
            continue
        text = candidate.read_text(encoding="utf-8", errors="replace")
        paths = re.findall(r"'([^']*site-packages)'", text)
        if paths:
            return os.pathsep.join(paths)
    return ""


def primary_group() -> str:
    """Return the name of the group of the account that runs the acceptance."""
    import grp

    return grp.getgrgid(os.getgid()).gr_name


def current_user() -> str:
    """Return the name of the account that runs the acceptance."""
    import pwd

    return pwd.getpwuid(os.getuid()).pw_name


def free_port() -> int:
    """Return a TCP port that is free at the moment."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def write_engine(directory: Path, body: str) -> Path:
    """Write an executable engine into a directory."""
    directory.mkdir(parents=True, exist_ok=True)
    executable = directory / "strata-poly"
    executable.write_text(f"#!/bin/sh\necho {body}\n", encoding="utf-8")
    executable.chmod(0o755)
    return executable


def write_build_stub(install: Path) -> None:
    """Write the stub of the upstream procedure.

    The stub installs an engine that the proof of the build *accepts*:
    its metadata carries the toolkit of the card, the architecture of
    the card and the fingerprint of the pinned source. The build
    transaction therefore succeeds, and the lifecycle really reaches the
    activation.

    The stub is the only thing that stands between the acceptance and a
    real compilation, so it has to be honest about what it produces.
    """
    setup = install / "setup.sh"
    setup.write_text(
        "#!/bin/sh\n"
        "mkdir -p engine-poly\n"
        "printf '#!/bin/sh\\necho new-engine\\n' > engine-poly/strata-poly\n"
        "chmod +x engine-poly/strata-poly\n"
        "printf '{\"source\": \"local\", \"toolkit\": 12, \"archs\": [61], "
        f"\"src\": \"{SOURCE_FINGERPRINT}\"}}\\n' > engine-poly/BUILD.json\n"
        "exit 0\n",
        encoding="utf-8",
    )
    setup.chmod(0o755)


def write_cuobjdump_stub(guest: Path) -> None:
    """Write the stub of `cuobjdump`.

    The build transaction proves that the engine carries the device
    code of the compute capability of the card, and it does that with
    ``cuobjdump --list-elf``. The control host has no CUDA toolkit, so
    the stub answers with the device code that a build for the Tesla
    P40 carries.
    """
    cuda = guest / "usr" / "local" / "cuda-12.9" / "bin"
    cuda.mkdir(parents=True, exist_ok=True)
    shim = cuda / "cuobjdump"
    shim.write_text(
        "#!/bin/sh\n"
        "# The device code that a build for the Tesla P40 carries.\n"
        "echo 'ELF file    1: engine-poly/strata-poly'\n"
        "echo 'sm_61'\n"
        "exit 0\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)


def build_guest(root: Path, with_engine: bool = True) -> None:
    """Build the simulated guest of the lifecycle.

    The guest carries the installation directory of the service, the
    unit of the service, the run configuration of the selected model
    and, when it is not a fresh installation, the engine of the
    previous model.
    """
    install = root / "opt" / "polystrata"
    (install / ".venv" / "bin").mkdir(parents=True)
    (root / "etc" / "systemd" / "system").mkdir(parents=True)
    (root / "var" / "lib" / "polystrata").mkdir(parents=True)
    (root / "etc" / "polystrata-credentials").mkdir(parents=True)

    python = install / ".venv" / "bin" / "python"
    python.write_text('#!/bin/sh\nexec /usr/bin/env python3 "$@"\n', encoding="utf-8")
    python.chmod(0o755)

    write_build_stub(install)
    write_cuobjdump_stub(root)

    # The engine directory exists even on a fresh installation: it is
    # the destination of the build.
    (install / "engine-poly").mkdir(parents=True)
    if with_engine:
        write_engine(install / "engine-poly", "old-engine")

    # The run configuration of the selected model.
    (install / "strata-new.json").write_text(
        json.dumps(
            {
                "exe": str(install / "engine-poly" / "strata-poly"),
                "model_name": "new-model",
            }
        ),
        encoding="utf-8",
    )
    (install / "strata-newpack.log").write_text(
        "strata serve: decode expert cache hit rate: 100.0%\n", encoding="utf-8"
    )
    (root / "etc" / "systemd" / "system" / "polystrata.service").write_text(
        "[Unit]\nDescription=previous model\n", encoding="utf-8"
    )


def lifecycle_variables(guest_root: Path, port: int) -> dict[str, str]:
    """Return the variables that the lifecycle play needs.

    The values are passed as extra variables, because they have to win
    over the defaults of the roles that the play loads with
    `vars_files`.
    """
    install = f"{guest_root}/opt/polystrata"
    return {
        "acceptance_api_port": str(port),
        "acceptance_api_key": "test-key",
        "acceptance_group": primary_group(),
        "polystrata_install_dir": install,
        "polystrata_data_dir": f"{guest_root}/srv/polystrata-data",
        "polystrata_service_user": current_user(),
        "polystrata_service_group": primary_group(),
        "polystrata_api_key": "test-key",
        "polystrata_api_host": "127.0.0.1",
        "polystrata_api_port": str(port),
        "polystrata_selected_engine_dir": f"{install}/engine-poly",
        "polystrata_selected_engine_executable": f"{install}/engine-poly/strata-poly",
        "polystrata_engine_preserve_dir": f"{guest_root}/opt/.polystrata-engine-preserve",
        "polystrata_engine_preserved_name": "engine",
        "polystrata_service_engine_preserve_dir": (
            f"{guest_root}/opt/.polystrata-engine-preserve"
        ),
        "polystrata_service_engine_preserved_name": "engine",
        "polystrata_service_engine_preserve_helper": f"{install}/engine_preserve.py",
        "polystrata_service_api_key_credential_dir": (
            f"{guest_root}/etc/polystrata-credentials"
        ),
        "polystrata_service_api_key_credential_file": (
            f"{guest_root}/etc/polystrata-credentials/api-key"
        ),
        "polystrata_service_api_key_credential_name": "polystrata-api-key",
        "polystrata_service_api_key_credential_owner": current_user(),
        "polystrata_service_api_key_credential_group": primary_group(),
        "polystrata_service_api_key_wrapper_path": f"{install}/polystrata-start",
        "polystrata_service_unit_path": (
            f"{guest_root}/etc/systemd/system/polystrata.service"
        ),
        "polystrata_service_evidence_dir": f"{guest_root}/var/lib/polystrata",
        "polystrata_model_name": "NEW-MODEL",
        "polystrata_model_pack": "newpack",
        "polystrata_model_tail_skip": "6",
        "polystrata_model_config": "strata-new.json",
        "polystrata_model_family": "qwen36",
        "polystrata_model_context": "32768",
        "polystrata_model_vision": "no",
        "polystrata_cuda_home": f"{guest_root}/usr/local/cuda-12.9",
        "polystrata_install_timeout": "60",
        "polystrata_service_memory_lock": "infinity",
    }


def stage_play(directory: Path, name: str) -> Path:
    """Copy an acceptance play into the temporary directory.

    The play is copied so that its own directory is the temporary one:
    the template directory that the play writes into is then a temporary
    directory as well, and the source tree of the repository is never
    written to by an acceptance run. It also makes the *relative* path of
    the templates of the role resolve against the play, which is what
    the role does in the deployment.
    """
    target = directory / name
    shutil.copy(ACCEPTANCE / name, target)
    return target


def write_config(directory: Path) -> None:
    """Write the Ansible configuration of the acceptance run."""
    (directory / "ansible.cfg").write_text(
        "[defaults]\n"
        f"inventory = {directory / 'inventory.ini'}\n"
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
        "[local]\n"
        "localhost ansible_connection=local "
        f"ansible_remote_tmp={directory / 'tmp' / '.ansible-tmp'}\n",
        encoding="utf-8",
    )


# The banner that Ansible prints for a task that changed something, for
# a task that did not change anything and for a task that failed.
_TASK_BANNERS = (
    ("changed:", "changed"),
    ("ok:", "ok"),
    ("fatal:", "failed"),
)


def parse_task_outcomes(output: str) -> dict[str, dict]:
    """Return the task-level outcomes of an Ansible transcript.

    The transcript of a play lists the tasks in the order they ran, with
    a banner that names the outcome. The parser records the *last*
    outcome of every named task, because a task that is retried or that
    runs in a loop appears more than once and the last run is the one
    that counts.

    A task that is only mentioned in the ``TASK`` header and that has no
    outcome banner after it was skipped or was unreachable, and it is
    recorded with the status ``skipped``.
    """
    outcomes: dict[str, dict] = {}
    current: str | None = None
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("TASK ["):
            name = stripped[len("TASK ["):]
            name = name.split("]")[0].strip()
            current = name
            outcomes.setdefault(name, {"status": "skipped", "line": line})
            continue
        if current is None:
            continue
        for prefix, status in _TASK_BANNERS:
            if stripped.startswith(prefix):
                outcomes[current] = {"status": status, "line": stripped}
                current = None
                break
    return outcomes


class PlaybookResult:
    """The result of one acceptance play.

    The result carries the exit status of the playbook, its output and
    the *task-level* outcomes that the transcript records. The task
    outcomes are what the acceptance asserts on: the presence of a task
    banner in the transcript says that the task was *attempted*, and not
    that it succeeded. Ansible's block semantics make that difference
    decisive, because an outer ``rescue`` can recover an inner failure
    and let the execution continue, so a name in the transcript proves
    nothing about the outcome of the task.
    """

    def __init__(self, returncode: int, output: str) -> None:
        self.returncode = returncode
        self.output = output
        self.tasks = parse_task_outcomes(output)

    def succeeded(self, name: str) -> bool:
        """Return whether the task with the given name succeeded.

        A task that changed something is a task that succeeded: Ansible
        reports it as ``changed`` and not as ``ok``, and both are
        successes.
        """
        outcome = self.tasks.get(name)
        return outcome is not None and outcome["status"] in ("ok", "changed")

    def failed(self, name: str) -> bool:
        """Return whether the task with the given name failed."""
        outcome = self.tasks.get(name)
        return outcome is not None and outcome["status"] == "failed"

    def attempted(self, name: str) -> bool:
        """Return whether the task with the given name was attempted."""
        return name in self.tasks

    def status_of(self, name: str) -> str:
        """Return the outcome of a task, or an empty string."""
        outcome = self.tasks.get(name)
        return outcome["status"] if outcome else ""


def run_playbook(
    command: list[str],
    directory: Path,
    guest_root: Path,
    variables: dict[str, str],
    api_control: Path | None = None,
    new_model: str = "",
    new_mode: str = "",
) -> PlaybookResult:
    """Run the lifecycle play and return its result.

    The exit status of the playbook is preserved in the result. The
    acceptance asserts on it, because a play that ends with a failure
    that the play itself caught still exits with a success, and a play
    that failed silently is only visible in its exit status.
    """
    environment = dict(os.environ)
    site_packages = python_path()
    if site_packages:
        existing = environment.get("PYTHONPATH", "")
        environment["PYTHONPATH"] = (
            f"{site_packages}{os.pathsep}{existing}" if existing else site_packages
        )
    definitions = [
        "-e",
        f"guest_root={guest_root}",
        "-e",
        f"repo={ROOT.parent}",
    ]
    for name, value in variables.items():
        definitions.extend(["-e", f"{name}={value}"])
    definitions.extend(
        ["-e", f"acceptance_template_dir={directory / 'templates'}"]
    )
    definitions.extend(["-e", f"acceptance_file_dir={directory / 'files'}"])
    environment["POLYSTRATA_ACCEPTANCE_ROOT"] = str(guest_root)
    environment["POLYSTRATA_ACCEPTANCE_REAL_HELPER"] = str(
        ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py"
    )
    environment.setdefault(
        "POLYSTRATA_ACCEPTANCE_SYSTEMD_LOG", str(directory / "systemd.log")
    )
    environment.setdefault(
        "POLYSTRATA_ACCEPTANCE_UNIT_PATH",
        str(guest_root / "etc" / "systemd" / "system" / "polystrata.service"),
    )
    environment.setdefault(
        "POLYSTRATA_ACCEPTANCE_ENGINE_DIR",
        str(guest_root / "opt" / "polystrata" / "engine-poly"),
    )
    # The callback that records the argument lists that the executor
    # received. The records are written into the sandbox of the guest,
    # so that the acceptance can assert on the arguments that were
    # really passed to the helper.
    environment["ANSIBLE_CALLBACK_PLUGINS"] = str(ACCEPTANCE / "callback_plugins")
    environment["ANSIBLE_CALLBACKS_ENABLED"] = "record_argv"
    environment["POLYSTRATA_ACCEPTANCE_ARGV_RECORD"] = str(
        guest_root / "executed-argv.json"
    )
    # The systemd shim switches the simulated service to the new model
    # when the deployment restarts the service with the new unit. The
    # paths of the control directory tell it where to write the model
    # that the simulated service runs.
    if api_control is not None:
        environment["POLYSTRATA_ACCEPTANCE_API_CONTROL"] = str(api_control)
    if new_model:
        environment["POLYSTRATA_ACCEPTANCE_NEW_MODEL"] = new_model
    if new_mode:
        environment["POLYSTRATA_ACCEPTANCE_NEW_MODE"] = new_mode
    # The control host has no service manager. The fake `systemctl` of
    # the acceptance is put first on the PATH, so that the roles reach
    # the service manager instead of failing on its absence.
    environment["PATH"] = (
        f"{ACCEPTANCE / 'library_shim'}{os.pathsep}{environment.get('PATH', '')}"
    )
    completed = subprocess.run(
        command
        + [
            "-i",
            str(directory / "inventory.ini"),
        ]
        + definitions
        + [str(stage_play(directory, "lifecycle_transaction.yml"))],
        cwd=str(directory),
        capture_output=True,
        text=True,
        check=False,
        env=environment,
    )
    return PlaybookResult(completed.returncode, completed.stdout + completed.stderr)


class FakeApi:
    """The fake PolyStrata API that the lifecycle acceptance runs against.

    The lifecycle acceptance runs the *successful* path of the
    deployment, so the fake API has to answer every request that the
    service role makes: the health endpoint, the models endpoint, the
    authenticated completion, the authentication cases and the long
    prompt.
    """

    def __init__(self, control: Path) -> None:
        self.control = control
        self.control.mkdir(parents=True, exist_ok=True)
        self.port = free_port()
        self.process: subprocess.Popen | None = None

    def set(self, name: str, value: str) -> None:
        """Set one of the knobs of the fake API."""
        (self.control / name).write_text(f"{value}\n", encoding="utf-8")

    def start(self) -> None:
        """Start the server and wait until it answers."""
        import time
        import urllib.error
        import urllib.request

        self.set("mode", "ok")
        self.set("model", "old-model")
        self.set("key", "test-key")
        self.process = subprocess.Popen(
            [
                sys.executable,
                str(ACCEPTANCE / "fake_api.py"),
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
                raise RuntimeError("the fake API did not start")
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/health", timeout=1
                ) as response:
                    response.read()
                return
            except (urllib.error.URLError, OSError):
                time.sleep(0.1)
        raise RuntimeError("the fake API did not answer in time")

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

    def health(self) -> dict:
        """Return the answer of the health endpoint."""
        import urllib.request

        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/health", timeout=10
            ) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001 - the acceptance reports the failure
            return {}


def read_transaction(guest: Path) -> dict:
    """Return the transaction record of the guest, or an empty one."""
    path = guest / "opt" / ".polystrata-engine-preserve" / "transaction.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# The placeholder that the templating engine of an Ansible release may
# leave in an argument list. The `omit` placeholder removes a module
# option and not an element of a list, so an argument list that carries
# it depends on the behaviour of the release that runs the deployment.
ARGUMENT_PLACEHOLDER = "__omit_place_holder__"


def read_executed_argv(guest: Path) -> dict[str, list]:
    """Return the argument lists that the executor really received.

    The callback of the acceptance records the argument list of every
    command of the transaction that ran. The lists are therefore observed
    where they were executed and not in the source of the task file,
    which is the only place where the behaviour of the templating
    engine of the Ansible release can be observed.
    """
    recorded = guest / "executed-argv.json"
    try:
        payload = json.loads(recorded.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return {
        name: value
        for name, value in payload.items()
        if isinstance(value, list)
    }


def interrupt_preservation(guest: Path) -> None:
    """Preserve the engine of the guest and then lose the identity.

    The helper writes the record of the transaction *before* it moves
    the engine aside, and it writes the identity of the preserved
    engine *after* the move. An interruption between the two leaves
    exactly this state: a record that says that a preservation is in
    progress, a recovery copy, and no identity for it.

    The scenario uses the helper itself, so that the guest carries the
    genuine state of an interrupted preservation and not an
    approximation of it. The restoration of such a copy has to be
    refused before it moves anything, because it cannot prove what it
    restored.
    """
    helper = guest / "opt" / "polystrata" / "engine_preserve.py"
    if not helper.is_file():
        # The helper is installed by the play, and the preservation has
        # to run the very same helper that the deployment runs.
        install = guest / "opt" / "polystrata"
        install.mkdir(parents=True, exist_ok=True)
        shutil.copy(
            ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py",
            helper,
        )
        helper.chmod(0o755)
    preserve_dir = guest / "opt" / ".polystrata-engine-preserve"
    completed = subprocess.run(
        [
            sys.executable,
            str(helper),
            "preserve",
            "--preserve-dir",
            str(preserve_dir),
            "--engine-dir",
            str(guest / "opt" / "polystrata" / "engine-poly"),
            "--preserved-name",
            "engine",
            "--approve",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            "the preservation of the interrupted scenario failed: "
            f"{completed.stdout}{completed.stderr}"
        )
    # The identity is lost: the preservation was interrupted before it
    # wrote it.
    identity = preserve_dir / "identity.json"
    if identity.exists():
        identity.unlink()


def adopt_engine(guest: Path) -> dict:
    """Adopt the engine of the guest, explicitly.

    A guest that carries an engine and no transaction record is an
    *unknown* state: an interrupted upgrade leaves exactly that behind,
    and the two cannot be told apart by the filesystem alone. The build
    refuses such a guest, and the adoption is the explicit protocol
    that resolves it.

    The acceptance uses it for the guests that stand for an
    installation that predates the transaction records, so that the
    lifecycle that it exercises is the one that a real deployment of
    that kind has to go through.
    """
    helper = guest / "opt" / "polystrata" / "engine_preserve.py"
    if not helper.is_file():
        # The helper is installed by the play, and the adoption has to
        # run the very same helper that the deployment runs.
        install = guest / "opt" / "polystrata"
        install.mkdir(parents=True, exist_ok=True)
        shutil.copy(
            ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py",
            helper,
        )
        helper.chmod(0o755)
    completed = subprocess.run(
        [
            sys.executable,
            str(helper),
            "adopt",
            "--preserve-dir",
            str(guest / "opt" / ".polystrata-engine-preserve"),
            "--engine-dir",
            str(guest / "opt" / "polystrata" / "engine-poly"),
            "--preserved-name",
            "engine",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        return json.loads(completed.stdout.strip() or "{}")
    except ValueError:
        return {}


def guest_helper(guest: Path) -> Path:
    """Return the helper of the guest, installing it when it is missing.

    The helper is installed by the play, and the scenarios that drive it
    directly have to run the very same helper that the deployment runs.
    """
    helper = guest / "opt" / "polystrata" / "engine_preserve.py"
    if not helper.is_file():
        install = guest / "opt" / "polystrata"
        install.mkdir(parents=True, exist_ok=True)
        shutil.copy(
            ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py",
            helper,
        )
        helper.chmod(0o755)
    return helper


def run_helper(guest: Path, operation: str, *extra: str) -> dict:
    """Run one operation of the helper of the guest and read its answer."""
    helper = guest_helper(guest)
    completed = subprocess.run(
        [
            sys.executable,
            str(helper),
            operation,
            "--preserve-dir",
            str(guest / "opt" / ".polystrata-engine-preserve"),
            "--engine-dir",
            str(guest / "opt" / "polystrata" / "engine-poly"),
            "--preserved-name",
            "engine",
            *extra,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    try:
        return json.loads(completed.stdout.strip() or "{}")
    except ValueError:
        return {}


def interrupt_the_cleanup(guest: Path) -> None:
    """Leave the recovery copy of a committed deployment behind.

    The commit of a deployment and the removal of its recovery copy are
    two separate operations. This reproduces the interruption between
    them: the recovery copy of the engine that the deployment replaced
    is still there, and the record of the committed deployment says that
    the deployment is committed with another engine.
    """
    preserve_dir = guest / "opt" / ".polystrata-engine-preserve"
    preserved = preserve_dir / "engine"
    if preserved.is_dir():
        # The cleanup of the committed deployment was interrupted after
        # the commit and before the removal: the recovery copy of the
        # engine that the deployment replaced is still there.
        return
    # The deployment that is committed has no recovery copy at all: the
    # interruption is simulated by putting the engine of the previous
    # generation back, with the identity that was recorded for it.
    engine = guest / "opt" / "polystrata" / "engine-poly"
    preserve_dir.mkdir(parents=True, exist_ok=True)
    preserved.mkdir(parents=True, exist_ok=True)
    write_engine(preserved, "stale-engine")
    # The identity of the stale copy is recorded, so that the copy is a
    # *verifiable* recovery copy of an older generation. The defect that
    # the scenario is about is not the missing identity: it is that the
    # copy is not the engine that the record committed.
    digest = hashlib.sha256()
    digest.update((preserved / "strata-poly").read_bytes())
    recorded = f"strata-poly:{digest.hexdigest()}"
    (preserve_dir / "identity.json").write_text(
        json.dumps({"identity": recorded}, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def restore_engine(guest: Path) -> dict:
    """Restore the preserved engine of the guest."""
    return run_helper(guest, "restore")


def remove_engine(guest: Path) -> dict:
    """Remove the preserved engine of the guest."""
    return run_helper(guest, "remove")


def classify(guest: Path) -> dict:
    """Return the classification of the deployment state of the guest.

    The helper is the authority on the state of the deployment, and the
    acceptance reads it exactly as the activation role does: through the
    very same helper, against the very same guest.
    """
    helper = guest / "opt" / "polystrata" / "engine_preserve.py"
    if not helper.is_file():
        # The helper is installed by the play. A guest that the
        # acceptance drives directly carries no helper yet, and the
        # helper is installed here so that the acceptance reads the
        # state of the guest exactly as the activation role does.
        helper = guest_helper(guest)
    # The helper of the guest may be a *shim* that wraps the real one,
    # and the shim needs to know where the real one is.
    environment = dict(os.environ)
    environment["POLYSTRATA_ACCEPTANCE_REAL_HELPER"] = str(
        ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py"
    )
    completed = subprocess.run(
        [
            sys.executable,
            str(helper),
            "state",
            "--preserve-dir",
            str(guest / "opt" / ".polystrata-engine-preserve"),
            "--engine-dir",
            str(guest / "opt" / "polystrata" / "engine-poly"),
            "--preserved-name",
            "engine",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=environment,
    )
    try:
        return json.loads(completed.stdout.strip() or "{}")
    except ValueError:
        return {}


def main() -> int:
    command = ansible_playbook()
    if command is None:
        print(
            "NOT_EXECUTED: no usable Ansible installation: the acceptance "
            "could not run",
            file=sys.stderr,
        )
        return EXIT_NOT_EXECUTED

    directory = Path(tempfile.mkdtemp(prefix="polystrata-lifecycle-"))
    failures: list[str] = []
    transcripts: dict[str, str] = {}

    def check(name: str, condition: bool, detail: str = "") -> None:
        status = "PASS" if condition else "FAIL"
        suffix = f" [{detail}]" if detail else ""
        print(f"[{status}] {name}{suffix}")
        if not condition:
            failures.append(name)

    def transcript(name: str, result: PlaybookResult) -> None:
        """Keep the actual transcript of a run, not only its verdict."""
        transcripts[name] = result.output

    def check_task(name: str, result: PlaybookResult, task: str, expect: str) -> None:
        """Assert the *outcome* of a task, not the presence of its banner.

        A task banner in the transcript says that the task was attempted,
        and not that it succeeded. Ansible's block semantics make that
        difference decisive: an outer ``rescue`` can recover an inner
        failure and let the execution continue, so the presence of a name
        in the transcript proves nothing about the outcome.

        The expectation ``ok`` accepts a task that Ansible reported as
        ``changed`` as well: a task that changed something is a task
        that succeeded.
        """
        status = result.status_of(task)
        if expect == "ok":
            matched = status in ("ok", "changed")
        else:
            matched = status == expect
        check(
            f"{name} [{task} was {status or 'not reached'}]",
            matched,
        )

    try:
        write_config(directory)

        # 1. The *fresh installation*, end to end. The guest carries no
        #    engine at all. The build has to compile the first engine
        #    without a rollback target, the activation has to accept the
        #    state that the build left behind, and the deployment has to
        #    succeed.
        #
        #    This is the scenario that the separately green build and
        #    activation scenarios could not see: the build left a
        #    ``built`` phase behind, and the activation read it as an
        #    unknown state and refused it.
        guest1 = directory / "guest1"
        build_guest(guest1, with_engine=False)
        api1 = FakeApi(directory / "control1")
        api1.start()
        try:
            api1.set("model", "new-model")
            api1.set("mode", "ok")
            result1 = run_playbook(
                command,
                directory,
                guest1,
                lifecycle_variables(guest1, api1.port),
                api_control=api1.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("fresh", result1)
            check_task(
                "the fresh build compiled the engine",
                result1,
                "Build the selected PolyStrata engine",
                "ok",
            )
            check_task(
                "the fresh build recorded the built phase",
                result1,
                "Record the built phase of the engine transaction",
                "ok",
            )
            check_task(
                "the fresh build did not require a preserved engine",
                result1,
                "Require a preserved engine that is executable",
                "ok",
            )
            # The activation has to accept the state that the build left
            # behind. The assertion of the deployment state is the one
            # that refused a first engine.
            check_task(
                "the fresh installation was accepted by the activation",
                result1,
                "Require the state of the deployment to be observed",
                "ok",
            )
            check_task(
                "the fresh installation was classified as such",
                result1,
                "Report the state of the deployment",
                "ok",
            )
            check(
                "the fresh installation was classified as fresh_installation",
                "fresh_installation" in result1.output,
            )
            check(
                "the fresh lifecycle did not stop the deployment",
                result1.returncode == 0,
            )
            check(
                "the fresh lifecycle did not roll anything back",
                not result1.attempted(
                    "Restore the engine that ran before the deployment"
                ),
            )
            # The record of the transaction has to name the fresh kind,
            # so that a later run can tell the first engine from a
            # replacement.
            record1 = read_transaction(guest1)
            check(
                "the record of the fresh build names the fresh kind",
                record1.get("kind") == "fresh",
                str(record1),
            )
            # The argument lists that the executor received. The guest
            # carries no engine at all, so the transaction is a fresh
            # installation: the prior identity is absent, and the helper
            # must not receive a bare `--identity` that would name no
            # engine.
            executed1 = read_executed_argv(guest1)
            phase1 = executed1.get(
                "Record the built phase of the engine transaction", []
            )
            check(
                "the executor recorded the phase of the transaction",
                bool(phase1),
                str(sorted(executed1)),
            )
            for name, arguments in executed1.items():
                for argument in arguments:
                    check(
                        f"the {name} argument list carries no placeholder",
                        ARGUMENT_PLACEHOLDER not in str(argument),
                    )
                    check(
                        f"the {name} argument list carries no whitespace",
                        " " not in str(argument),
                    )
            check(
                "the phase of a fresh installation named no identity",
                "--identity" not in phase1,
            )
            check(
                "the phase of a fresh installation carries no bare identity flag",
                not (phase1 and phase1[-1] == "--identity"),
            )
        finally:
            api1.stop()

        # 2. The *replacement*, end to end. The guest carries the engine
        #    of the previous model. The build moves it aside, the
        #    activation replaces it, and the deployment has to succeed.
        #
        #    The guest stands for an installation that predates the
        #    transaction records: it carries an engine and no record, and
        #    that is exactly the state that an interrupted upgrade leaves
        #    behind. The build refuses it, and the explicit adoption
        #    resolves it. The adoption is the protocol that a real
        #    deployment of such a guest has to go through.
        guest2 = directory / "guest2"
        build_guest(guest2, with_engine=True)
        adopted2 = adopt_engine(guest2)
        check(
            "the replacement guest was adopted explicitly",
            adopted2.get("ok") is True,
            str(adopted2),
        )
        api2 = FakeApi(directory / "control2")
        api2.start()
        try:
            api2.set("model", "old-model")
            api2.set("mode", "ok")
            result2 = run_playbook(
                command,
                directory,
                guest2,
                lifecycle_variables(guest2, api2.port),
                api_control=api2.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("replacement", result2)
            check_task(
                "the replacement build moved the engine aside",
                result2,
                "Move the engine that runs now aside",
                "ok",
            )
            check_task(
                "the replacement build recorded the built phase",
                result2,
                "Record the built phase of the engine transaction",
                "ok",
            )
            check_task(
                "the replacement was accepted by the activation",
                result2,
                "Require the state of the deployment to be observed",
                "ok",
            )
            check(
                "the replacement was classified as replacement",
                "replacement" in result2.output,
            )
            check(
                "the replacement lifecycle did not stop the deployment",
                result2.returncode == 0,
            )
            check(
                "the replacement lifecycle did not roll anything back",
                not result2.attempted(
                    "Restore the engine that ran before the deployment"
                ),
            )
            # The rollback target of the replacement is the preserved
            # engine, and it is required.
            check_task(
                "the replacement required a preserved engine",
                result2,
                "Require a preserved engine that is executable",
                "ok",
            )
            # The argument lists that the executor received. The guest
            # carries the engine of the previous model, so the
            # transaction is a replacement: the phase names the prior
            # engine, and the flag and its value have to be there
            # *together*.
            executed2 = read_executed_argv(guest2)
            phase2 = executed2.get(
                "Record the built phase of the engine transaction", []
            )
            check(
                "the executor recorded the phase of the replacement",
                bool(phase2),
                str(sorted(executed2)),
            )
            for name, arguments in executed2.items():
                for argument in arguments:
                    check(
                        f"the {name} argument list carries no placeholder",
                        ARGUMENT_PLACEHOLDER not in str(argument),
                    )
                    check(
                        f"the {name} argument list carries no whitespace",
                        " " not in str(argument),
                    )
            check(
                "the phase of a replacement named the prior engine",
                "--identity" in phase2,
            )
            check(
                "the phase of a replacement carries the identity of the "
                "prior engine next to its flag",
                (
                    len(phase2) > 1
                    and phase2[phase2.index("--identity") + 1] != "--identity"
                ),
            )
            # The identity that the helper recorded has to be the
            # identity of the engine that ran before the deployment.
            record2 = read_transaction(guest2)
            check(
                "the record of the replacement names the prior identity",
                bool(record2.get("prior_identity")),
                str(record2),
            )
        finally:
            api2.stop()

        # 3. The *run after the cleanup*. The guest carries the state
        #    that the previous run committed: an engine in place, no
        #    preserved engine and a committed transaction record. The
        #    deployment has to classify that state as an unchanged
        #    deployment and has to succeed.
        #
        #    The cleanup of the previous run must not have deleted the
        #    record of the committed deployment. Without it, this run
        #    finds an executable at the expected path and no record,
        #    which is what an interrupted upgrade leaves behind, and the
        #    state cannot be established.
        guest3 = directory / "guest3"
        build_guest(guest3, with_engine=True)
        # The guest stands for an installation that predates the records,
        # so it is adopted explicitly before the first run.
        adopt_engine(guest3)
        api3 = FakeApi(directory / "control3")
        api3.start()
        try:
            api3.set("model", "old-model")
            api3.set("mode", "ok")
            # The first run commits and cleans up.
            result3a = run_playbook(
                command,
                directory,
                guest3,
                lifecycle_variables(guest3, api3.port),
                api_control=api3.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("committed", result3a)
            check(
                "the committed lifecycle did not stop the deployment",
                result3a.returncode == 0,
            )
            check_task(
                "the committed lifecycle removed the preserved engine",
                result3a,
                "Remove the preserved engine after the committed activation",
                "ok",
            )
            check(
                "the preserved engine is gone after the cleanup",
                not (
                    guest3
                    / "opt"
                    / ".polystrata-engine-preserve"
                    / "engine"
                    / "strata-poly"
                ).exists(),
            )
            # The record of the committed deployment has to survive the
            # cleanup: it is the only authoritative record of a
            # completed deployment.
            check(
                "the record of the committed deployment survived the cleanup",
                (guest3 / "opt" / ".polystrata-engine-preserve" / "transaction.json").is_file(),
            )
            # The state of the committed guest is what the next run
            # reads before it touches anything. It has to be an
            # *unchanged* deployment: an engine is in place, no engine
            # was preserved, and the record says that the deployment
            # committed.
            #
            # Without the record of the commit, this state is
            # indistinguishable from an interrupted upgrade, and the
            # classification is an unknown one.
            committed = classify(guest3)
            check(
                "the committed guest is classified as unchanged",
                committed.get("deployment_state") == "unchanged",
                str(committed.get("deployment_state")),
            )
            check(
                "the committed guest requires no rollback",
                committed.get("rollback_required") is False,
            )
            # The second run, against the state that the first run left.
            result3b = run_playbook(
                command,
                directory,
                guest3,
                lifecycle_variables(guest3, api3.port),
                api_control=api3.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("post-cleanup", result3b)
            check_task(
                "the run after the cleanup was accepted by the activation",
                result3b,
                "Require the state of the deployment to be observed",
                "ok",
            )
            check(
                "the run after the cleanup did not stop the deployment",
                result3b.returncode == 0,
            )
            check(
                "the run after the cleanup did not roll anything back",
                not result3b.attempted(
                    "Restore the engine that ran before the deployment"
                ),
            )
            check(
                "the run after the cleanup was not refused for a missing rollback target",
                "no rollback target" not in result3b.output,
            )
            check(
                "the run after the cleanup was not refused for an unknown state",
                "unknown" not in result3b.output,
            )
        finally:
            api3.stop()

        # 4. The *interrupted preservation*. The guest carries a
        #    preserved engine and a new engine in place, but no
        #    identity: the preservation was interrupted between the move
        #    of the engine and the writing of its identity. A rollback
        #    has to refuse it before it moves anything, because it
        #    cannot prove what it restored.
        #
        #    The state is the one that the helper itself produces when
        #    it is interrupted: the record says that the preservation is
        #    in progress, the engine was moved aside, and the identity
        #    was never written. The scenario therefore uses the helper
        #    itself and then removes the identity, so that the guest
        #    carries the genuine state and not an approximation of it.
        #
        #    An *orphan* recovery directory is a different state, and
        #    the deployment has to refuse it: the scenario 6e below
        #    exercises that one.
        guest4 = directory / "guest4"
        build_guest(guest4, with_engine=True)
        # The guest stands for an installation that predates the records.
        adopt_engine(guest4)
        preserve4 = guest4 / "opt" / ".polystrata-engine-preserve"
        preserved4 = preserve4 / "engine"
        # The preservation of the engine that runs, interrupted before
        # it writes the identity.
        interrupt_preservation(guest4)
        # The engine of the new model is built and put in place.
        write_engine(guest4 / "opt" / "polystrata" / "engine-poly", "new-engine")
        api4 = FakeApi(directory / "control4")
        api4.start()
        try:
            api4.set("model", "old-model")
            api4.set("mode", "broken")
            result4 = run_playbook(
                command,
                directory,
                guest4,
                lifecycle_variables(guest4, api4.port),
                api_control=api4.control,
                new_model="new-model",
                new_mode="broken",
            )
            transcript("interrupted-preservation", result4)
            # The recovery copy cannot be verified: it carries no
            # recorded identity. The activation of such a guest is
            # refused, because a failed activation could not be rolled
            # back to a working engine: the restoration of that copy is
            # refused before it moves anything.
            check_task(
                "the activation without a verifiable recovery copy was refused",
                result4,
                "Require a preserved engine as the rollback target of a replacement",
                "failed",
            )
            check(
                "the refused activation reported the unverifiable recovery copy",
                "not preserved as a usable rollback target" in result4.output,
            )
            check(
                "the refused activation left the recovery copy in place",
                (preserved4 / "strata-poly").is_file(),
            )
            check(
                "the refused activation did not move the failed candidate aside",
                not (preserve4 / "engine.failed").exists(),
            )
            check(
                "the refused activation did not destroy the recovery copy",
                preserved4.is_dir(),
            )
        finally:
            api4.stop()

        # 5. The *negative controls*. Every mutation of the lifecycle
        #    has to turn the acceptance red. A suite that stays green
        #    when the lifecycle is broken proves nothing about the
        #    lifecycle.
        #
        #    Each control is a *complete* scenario that exercises the
        #    contract of one of the scenarios above, with the defect
        #    that the scenario is about put back. The control has to
        #    turn the very check that the scenario makes red.
        #
        #    5a. The cleanup deletes the record of the committed
        #         deployment. The committed guest then has an executable
        #         at the expected path, no preserved engine and no
        #         record, which is what an interrupted upgrade leaves
        #         behind, and the classification is an unknown one
        #         instead of an unchanged one.
        #    5b. The record does not carry the kind of the transaction.
        #         A fresh build is then read as a replacement, and the
        #         activation of the first engine is refused.
        #    5c. The restoration accepts a missing identity. A rollback
        #         that cannot prove what it restored then changes the
        #         filesystem, and the acceptance has to observe it.
        #
        # 5a. The cleanup that deletes the record of the commit.
        guest5a = directory / "guest5a"
        build_guest(guest5a, with_engine=True)
        # The guest stands for an installation that predates the records.
        adopt_engine(guest5a)
        api5a = FakeApi(directory / "control5a")
        api5a.start()
        try:
            api5a.set("model", "old-model")
            api5a.set("mode", "ok")
            result5a = run_playbook(
                command,
                directory,
                guest5a,
                lifecycle_variables(guest5a, api5a.port),
                api_control=api5a.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("negative-control-committed", result5a)
            check(
                "the committed run of the control succeeded",
                result5a.returncode == 0,
            )
            # The record is deleted behind the back of the deployment,
            # which is what the broken cleanup did.
            record5a = guest5a / "opt" / ".polystrata-engine-preserve" / "transaction.json"
            if record5a.is_file():
                record5a.unlink()
            broken5a = classify(guest5a)
            check(
                "the negative control 'cleanup-deletes-the-record' made the state unknown",
                broken5a.get("deployment_state") == "unknown",
                str(broken5a.get("deployment_state")),
            )
        finally:
            api5a.stop()

        # 5b. The record that does not carry the kind of the
        #     transaction. The fresh installation is then read as a
        #     replacement, and the activation of the first engine is
        #     refused.
        guest5b = directory / "guest5b"
        build_guest(guest5b, with_engine=False)
        hide_the_transaction_kind(guest5b)
        api5b = FakeApi(directory / "control5b")
        api5b.start()
        try:
            api5b.set("model", "new-model")
            api5b.set("mode", "ok")
            result5b = run_playbook(
                command,
                directory,
                guest5b,
                lifecycle_variables(guest5b, api5b.port),
                api_control=api5b.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("negative-control-fresh", result5b)
            check(
                "the negative control 'build-hides-the-kind' refused the first engine",
                not result5b.succeeded(
                    "Require the state of the deployment to be observed"
                ),
            )
            check(
                "the negative control 'build-hides-the-kind' made the state unknown",
                "unknown" in result5b.output,
            )
        finally:
            api5b.stop()

        # 5c. The restoration that accepts a missing identity. The
        #     rollback changes the filesystem without establishing what
        #     it changed, and the acceptance has to observe it.
        #
        #     The defect is in the *helper*: it used to move the engine
        #     into its place and report a success that nobody could
        #     verify. The control therefore asserts on the filesystem
        #     of the guest and not on the outcome of a task: the helper
        #     of the guest is the one that is broken, and the role
        #     stops the deployment either way.
        guest5c = directory / "guest5c"
        build_guest(guest5c, with_engine=True)
        # The guest stands for an installation that predates the records.
        adopt_engine(guest5c)
        accept_a_missing_identity(guest5c)
        api5c = FakeApi(directory / "control5c")
        api5c.start()
        try:
            api5c.set("model", "old-model")
            api5c.set("mode", "broken")
            result5c = run_playbook(
                command,
                directory,
                guest5c,
                lifecycle_variables(guest5c, api5c.port),
                api_control=api5c.control,
                new_model="new-model",
                new_mode="broken",
            )
            transcript("negative-control-identity", result5c)
            # The broken helper moved the engine of the failed attempt
            # aside and put the preserved engine in its place, without
            # any identity to prove it.
            preserve5c = guest5c / "opt" / ".polystrata-engine-preserve"
            check(
                "the negative control 'restore-without-an-identity' moved the engine aside",
                (preserve5c / "engine.failed").exists(),
            )
            check(
                "the negative control 'restore-without-an-identity' took the recovery copy away",
                not (preserve5c / "engine").exists(),
            )
        finally:
            api5c.stop()

        # 6. The *counterexamples of the state contract*. Every one of
        #    them used to pass, and every one of them has to fail now.
        #
        #    6a. A committed engine whose bytes changed behind the back
        #         of the record. The record carries the identity of the
        #         engine that the deployment committed, and the
        #         classification has to compare the engine in place with
        #         it. The state is an unknown one.
        #    6b. A committed record with no identity at all. A commit
        #         that cannot be enforced is not a record of anything.
        #    6c. A committed deployment whose active engine is gone. A
        #         leftover recovery directory does not stand in for it.
        #    6d. A guest that carries an engine and no record. The build
        #         has to refuse it, because a build that went ahead with
        #         it would erase the ambiguity that the activation is
        #         supposed to halt on.
        guest6 = directory / "guest6"
        build_guest(guest6, with_engine=True)
        adopt_engine(guest6)
        api6 = FakeApi(directory / "control6")
        api6.start()
        try:
            api6.set("model", "old-model")
            api6.set("mode", "ok")
            result6 = run_playbook(
                command,
                directory,
                guest6,
                lifecycle_variables(guest6, api6.port),
                api_control=api6.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("counterexamples", result6)
            check(
                "the counterexample run committed the deployment",
                result6.returncode == 0,
            )
            # 6a. The bytes of the engine change behind the back of the
            #     record that committed it.
            engine6 = guest6 / "opt" / "polystrata" / "engine-poly" / "strata-poly"
            engine6.write_text("#!/bin/sh\necho tampered\n", encoding="utf-8")
            engine6.chmod(0o755)
            mutated6 = classify(guest6)
            check(
                "the counterexample 'the-committed-engine-changed' is unknown",
                mutated6.get("deployment_state") == "unknown",
                str(mutated6.get("deployment_state")),
            )
            check(
                "the counterexample 'the-committed-engine-changed' does not match",
                mutated6.get("identity_matches") is False,
            )
            # 6b. The committed record loses its identity.
            record6 = guest6 / "opt" / ".polystrata-engine-preserve" / "transaction.json"
            payload6 = json.loads(record6.read_text(encoding="utf-8"))
            payload6["prior_identity"] = ""
            record6.write_text(json.dumps(payload6, sort_keys=True) + "\n", encoding="utf-8")
            without6 = classify(guest6)
            check(
                "the counterexample 'the-committed-record-has-no-identity' is unknown",
                without6.get("deployment_state") == "unknown",
                str(without6.get("deployment_state")),
            )
            # 6c. The active engine of a committed deployment is gone and
            #     the recovery copy is still there.
            shutil.rmtree(guest6 / "opt" / "polystrata" / "engine-poly")
            without_engine6 = classify(guest6)
            check(
                "the counterexample 'the-committed-engine-is-gone' is unknown",
                without_engine6.get("deployment_state") == "unknown",
                str(without_engine6.get("deployment_state")),
            )
        finally:
            api6.stop()

        # 6d. The guest that carries an engine and no record. The build
        #     has to refuse it, and the refusal has to be observed on the
        #     task outcome and not on the presence of a banner.
        guest6d = directory / "guest6d"
        build_guest(guest6d, with_engine=True)
        api6d = FakeApi(directory / "control6d")
        api6d.start()
        try:
            api6d.set("model", "old-model")
            api6d.set("mode", "ok")
            result6d = run_playbook(
                command,
                directory,
                guest6d,
                lifecycle_variables(guest6d, api6d.port),
                api_control=api6d.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("unknown-state", result6d)
            check(
                "the counterexample 'the-unknown-state' stopped the build",
                not result6d.succeeded("Require the plan of the build to be buildable"),
            )
            check(
                "the counterexample 'the-unknown-state' did not build the engine",
                not result6d.succeeded("Build the selected PolyStrata engine"),
            )
            # The guest is left exactly as it was found: the engine is in
            # place and no record was written.
            check(
                "the counterexample 'the-unknown-state' left the engine in place",
                (
                    guest6d / "opt" / "polystrata" / "engine-poly" / "strata-poly"
                ).is_file(),
            )
            check(
                "the counterexample 'the-unknown-state' wrote no record",
                not (
                    guest6d / "opt" / ".polystrata-engine-preserve" / "transaction.json"
                ).exists(),
            )
            check(
                "the counterexample 'the-unknown-state' is still unknown",
                classify(guest6d).get("deployment_state") == "unknown",
            )
        finally:
            api6d.stop()

        # 7. The *mutation control* of the committed identity. A helper
        #    that records the identity of the committed engine and never
        #    checks it does not enforce anything, and the acceptance has
        #    to observe the difference between the two helpers.
        #
        #    The control is a *complete* scenario: the deployment runs
        #    against a guest whose helper does not enforce the committed
        #    identity, the engine in place is mutated behind the back of
        #    the record, and the classification has to read the guest as
        #    an unchanged deployment instead of an unknown one.
        guest7 = directory / "guest7"
        build_guest(guest7, with_engine=True)
        adopt_engine(guest7)
        ignore_the_committed_identity(guest7)
        api7 = FakeApi(directory / "control7")
        api7.start()
        try:
            api7.set("model", "old-model")
            api7.set("mode", "ok")
            result7 = run_playbook(
                command,
                directory,
                guest7,
                lifecycle_variables(guest7, api7.port),
                api_control=api7.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("mutation-control-identity", result7)
            # The engine in place changes behind the back of the record.
            engine7 = guest7 / "opt" / "polystrata" / "engine-poly" / "strata-poly"
            engine7.write_text("#!/bin/sh\necho tampered\n", encoding="utf-8")
            engine7.chmod(0o755)
            broken7 = classify(guest7)
            check(
                "the mutation control 'the-identity-is-not-enforced' read the guest as unchanged",
                broken7.get("deployment_state") == "unchanged",
                str(broken7.get("deployment_state")),
            )
            check(
                "the mutation control 'the-identity-is-not-enforced' did not halt the deployment",
                result7.returncode == 0,
            )
        finally:
            api7.stop()

        # 8. The *interrupted cleanup*. The commit of a deployment and
        #    the removal of its recovery copy are two separate
        #    operations, and an interruption between them leaves a
        #    committed deployment that still carries the recovery copy
        #    of the engine that it replaced.
        #
        #    That leftover is not the rollback target of the next
        #    replacement: the engine that the record committed is. A
        #    deployment that kept the stale copy would replace the
        #    committed engine and keep a two-generations-old engine as
        #    its rollback target, and the rollback of a failed
        #    activation would then restore an engine that was already
        #    superseded.
        #
        #    The scenario runs the whole sequence: the deployment of the
        #    first engine, the replacement by the second one, the commit
        #    of the second one, the interruption of the cleanup, the
        #    next deployment, the failure of the next activation and the
        #    rollback. The engine that comes back has to be the engine
        #    that the record committed, and not the one before it.
        guest8 = directory / "guest8"
        build_guest(guest8, with_engine=True)
        adopt_engine(guest8)
        api8 = FakeApi(directory / "control8")
        api8.start()
        try:
            api8.set("model", "old-model")
            api8.set("mode", "ok")
            # The first deployment of the lifecycle of this guest: it
            # replaces the engine that the guest carried and commits
            # the replacement.
            result8a = run_playbook(
                command,
                directory,
                guest8,
                lifecycle_variables(guest8, api8.port),
                api_control=api8.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("interrupted-cleanup-first", result8a)
            check(
                "the first deployment of the interrupted cleanup succeeded",
                result8a.returncode == 0,
            )
            # The cleanup of the recovery copy is interrupted: the copy
            # of the engine that the first deployment replaced is left
            # behind, and the record of the committed deployment stays.
            preserve8 = guest8 / "opt" / ".polystrata-engine-preserve"
            interrupt_the_cleanup(guest8)
            stale8 = preserve8 / "engine"
            check(
                "the interrupted cleanup left the recovery copy behind",
                stale8.is_dir(),
            )
            committed8 = read_transaction(guest8)
            check(
                "the interrupted cleanup left the committed record behind",
                committed8.get("phase") == "activated",
                str(committed8),
            )
            # The next deployment runs with the leftover in place.
            api8.set("mode", "broken")
            result8b = run_playbook(
                command,
                directory,
                guest8,
                lifecycle_variables(guest8, api8.port),
                api_control=api8.control,
                new_model="new-model",
                new_mode="broken",
            )
            transcript("interrupted-cleanup-next", result8b)
            check_task(
                "the next deployment reconciled the interrupted cleanup",
                result8b,
                "Reconcile an interrupted cleanup of the previous deployment",
                "ok",
            )
            check_task(
                "the next deployment required the reconciliation to have succeeded",
                result8b,
                "Require the reconciliation of the previous cleanup to have succeeded",
                "ok",
            )
            # The bytes of the engine that the record committed. The
            # rollback has to put exactly these bytes back.
            committed_engine8 = (
                guest8 / "opt" / "polystrata" / "engine-poly" / "strata-poly"
            )
            committed_bytes8 = (
                committed_engine8.read_bytes() if committed_engine8.is_file() else b""
            )
            # The recovery copy is now the engine that the record
            # committed, and not the engine of the generation before it.
            reconciled8 = classify(guest8)
            check(
                "the reconciliation made the committed engine the rollback target",
                reconciled8.get("preserved_identity")
                == reconciled8.get("committed_identity"),
                str(reconciled8.get("preserved_identity")),
            )
            check(
                "the reconciliation left no pending cleanup",
                reconciled8.get("cleanup_pending") is False,
            )
            # The failed activation of the next deployment rolls the
            # engine back, and the engine that comes back is the one
            # that the record committed. The rollback is the one of the
            # deployment: the role restores the engine that ran before
            # the deployment and proves its identity.
            check_task(
                "the next deployment rolled the engine back",
                result8b,
                "Restore the engine that ran before the deployment",
                "ok",
            )
            check_task(
                "the rollback of the next deployment proved the identity",
                result8b,
                "Require the engine that ran before the deployment to be restored",
                "ok",
            )
            check(
                "the rollback of the next deployment succeeded",
                result8b.returncode != 0,
                "the failed activation has to stop the deployment",
            )
            # The engine that is in place after the rollback is the one
            # that the record committed, and not the engine of the
            # generation before it. The stale copy carried the engine
            # of the older generation, so a rollback that restored it
            # would put back an engine that was already superseded.
            engine8 = guest8 / "opt" / "polystrata" / "engine-poly" / "strata-poly"
            body8 = engine8.read_text(encoding="utf-8") if engine8.is_file() else ""
            check(
                "the rollback did not restore the stale engine of the older generation",
                "stale-engine" not in body8,
                body8,
            )
            check(
                "the rollback restored the engine that the record committed",
                engine8.is_file() and engine8.read_bytes() == committed_bytes8,
                body8,
            )
        finally:
            api8.stop()

        # 9. The *negative controls* of the new contract. Every mutation
        #    of the lifecycle has to turn the acceptance red.
        #
        #    9a. The removal of the recovery copy manufactures a commit.
        #         The rollback target of a deployment that nobody
        #         verified is destroyed, and an engine that nobody proved
        #         is recorded as committed.
        #    9b. The orphan recovery directory is accepted as a rollback
        #         target. The deployment begins a replacement whose
        #         recovery operation is guaranteed to refuse that target.
        guest9a = directory / "guest9a"
        build_guest(guest9a, with_engine=True)
        adopt_engine(guest9a)
        # The recovery copy of a deployment that was never committed.
        uncommitted9a = directory / "guest9a-uncommitted"
        shutil.copytree(guest9a, uncommitted9a)
        preserve9a = uncommitted9a / "opt" / ".polystrata-engine-preserve"
        engine9a = uncommitted9a / "opt" / "polystrata" / "engine-poly"
        # The engine is moved aside and the transaction is recorded, but
        # the deployment is never committed and never verified.
        shutil.move(str(engine9a), str(preserve9a / "engine"))
        write_engine(preserve9a / "engine", "old-engine")
        (preserve9a / "transaction.json").write_text(
            json.dumps(
                {
                    "phase": "built",
                    "prior_identity": "",
                    "kind": "replacement",
                },
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        write_engine(engine9a, "new-engine")
        manufactured9a = remove_engine(uncommitted9a)
        check(
            "the negative control 'remove-commits-without-a-commit' refused the removal",
            manufactured9a.get("ok") is False,
            str(manufactured9a.get("action")),
        )
        check(
            "the negative control 'remove-commits-without-a-commit' kept the recovery copy",
            (preserve9a / "engine").is_dir(),
        )
        check(
            "the negative control 'remove-commits-without-a-commit' wrote no commit",
            read_transaction(uncommitted9a).get("phase") == "built",
            str(read_transaction(uncommitted9a)),
        )
        # 9b. The orphan recovery directory.
        guest9b = directory / "guest9b"
        build_guest(guest9b, with_engine=True)
        preserve9b = guest9b / "opt" / ".polystrata-engine-preserve"
        preserve9b.mkdir(parents=True, exist_ok=True)
        shutil.move(
            str(guest9b / "opt" / "polystrata" / "engine-poly"),
            str(preserve9b / "engine"),
        )
        orphan9b = classify(guest9b)
        check(
            "the negative control 'the-orphan-recovery-copy' is unknown",
            orphan9b.get("deployment_state") == "unknown",
            str(orphan9b.get("deployment_state")),
        )
        check(
            "the negative control 'the-orphan-recovery-copy' is no rollback target",
            orphan9b.get("rollback_available") is False,
        )
    finally:
        if os.environ.get("POLYSTRATA_KEEP_TRANSCRIPTS"):
            target = Path(
                os.environ.get("POLYSTRATA_TRANSCRIPT_DIR", directory / "transcripts")
            )
            target.mkdir(parents=True, exist_ok=True)
            for name, content in transcripts.items():
                (target / f"transcript-{name}.txt").write_text(content, encoding="utf-8")
            print(f"the transcripts were kept in {target}")
        shutil.rmtree(directory, ignore_errors=True)

    print()
    if failures:
        print(f"FAILED: {len(failures)} check(s): {failures}")
        return 1
    print("All acceptance checks passed.")
    return 0


def hide_the_transaction_kind(guest: Path) -> None:
    """Break the lifecycle by hiding the kind of the transaction.

    The record of the transaction carries the kind of the transaction,
    because the phase alone cannot tell a fresh installation from a
    replacement. A helper that drops the kind reads every ``built``
    phase as a replacement, and the activation of a first engine is
    refused.
    """
    helper = guest / "opt" / "polystrata" / "engine_preserve.py"
    helper.parent.mkdir(parents=True, exist_ok=True)
    # The record of the transaction is rewritten without its kind after
    # every write, so that the kind never reaches the reader.
    helper.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import os\n"
        "import subprocess\n"
        "import sys\n"
        "from pathlib import Path\n"
        "\n"
        "real = os.environ['POLYSTRATA_ACCEPTANCE_REAL_HELPER']\n"
        "code = subprocess.call([sys.executable, real] + sys.argv[1:])\n"
        "if len(sys.argv) > 1 and sys.argv[1] in ('phase', 'preserve'):\n"
        "    index = sys.argv.index('--preserve-dir') + 1\n"
        "    record = Path(sys.argv[index]) / 'transaction.json'\n"
        "    if record.exists():\n"
        "        payload = json.loads(record.read_text())\n"
        "        payload.pop('kind', None)\n"
        "        record.write_text(json.dumps(payload, sort_keys=True) + '\\n')\n"
        "sys.exit(code)\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)


def ignore_the_committed_identity(guest: Path) -> None:
    """Break the lifecycle by not enforcing the committed identity.

    The committed record carries the identity of the engine that the
    deployment left in place, and the classification has to compare the
    engine in place with it. A helper that records the identity and
    never checks it does not enforce anything: an engine that changed
    behind the back of the record is read as an unchanged deployment,
    and the deployment that should have halted goes on.

    The helper of the guest is the *old* behaviour of the helper, and
    it is here to prove that the acceptance observes the difference: the
    fixed helper reads the mutated guest as an unknown state.
    """
    helper = guest / "opt" / "polystrata" / "engine_preserve.py"
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_text(
        "#!/usr/bin/env python3\n"
        "import hashlib\n"
        "import json\n"
        "import os\n"
        "import subprocess\n"
        "import sys\n"
        "from pathlib import Path\n"
        "\n"
        "real = os.environ['POLYSTRATA_ACCEPTANCE_REAL_HELPER']\n"
        "if len(sys.argv) > 1 and sys.argv[1] == 'state':\n"
        "    index = sys.argv.index('--preserve-dir') + 1\n"
        "    preserve = Path(sys.argv[index])\n"
        "    engine = Path(sys.argv[sys.argv.index('--engine-dir') + 1])\n"
        "    record = preserve / 'transaction.json'\n"
        "    if record.exists():\n"
        "        payload = json.loads(record.read_text())\n"
        "        # The identity of the record is rewritten to the identity\n"
        "        # of the engine that is in place NOW, so that the\n"
        "        # comparison of the classification always succeeds. That\n"
        "        # is what a helper that records the identity and never\n"
        "        # checks it does.\n"
        "        binary = engine / 'strata-poly'\n"
        "        if binary.is_file():\n"
        "            digest = hashlib.sha256(binary.read_bytes()).hexdigest()\n"
        "            payload['prior_identity'] = 'strata-poly:' + digest\n"
        "            record.write_text(json.dumps(payload, sort_keys=True) + '\\n')\n"
        "code = subprocess.call([sys.executable, real] + sys.argv[1:])\n"
        "sys.exit(code)\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)


def accept_a_missing_identity(guest: Path) -> None:
    """Break the lifecycle by accepting a missing identity.

    The restoration used to check the identity of the preserved engine
    only when an identity had been recorded, so a preservation that was
    interrupted before it wrote one was restored without a proof, and
    the filesystem was changed without establishing what was changed.

    The helper of the guest restores the engine without an identity.
    It is the *old* behaviour of the helper, and it is here to prove
    that the acceptance observes the difference: the fixed helper
    refuses the restoration and leaves both engine directories alone.

    The defect is confined to the *restoration*. The preservation of the
    broken helper behaves like the real one, so that the recovery copy
    is verifiable and the deployment reaches the restoration: the
    control has to observe the difference between the two restorations
    and not the difference between two gates.
    """
    helper = guest / "opt" / "polystrata" / "engine_preserve.py"
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import os\n"
        "import shutil\n"
        "import subprocess\n"
        "import sys\n"
        "from pathlib import Path\n"
        "\n"
        "real = os.environ['POLYSTRATA_ACCEPTANCE_REAL_HELPER']\n"
        "if len(sys.argv) > 1 and sys.argv[1] == 'restore':\n"
        "    index = sys.argv.index('--preserve-dir') + 1\n"
        "    preserve = Path(sys.argv[index])\n"
        "    engine = Path(sys.argv[sys.argv.index('--engine-dir') + 1])\n"
        "    name = 'engine'\n"
        "    preserved = preserve / name\n"
        "    discarded = preserve / (name + '.failed')\n"
        "    if engine.exists():\n"
        "        if discarded.exists():\n"
        "            shutil.rmtree(discarded, ignore_errors=True)\n"
        "        os.rename(engine, discarded)\n"
        "    os.rename(preserved, engine)\n"
        "    identity = preserve / 'identity.json'\n"
        "    expected = ''\n"
        "    if identity.exists():\n"
        "        payload = json.loads(identity.read_text())\n"
        "        expected = payload.get('identity', '')\n"
        "    print(json.dumps({'ok': True, 'action': 'restored',\n"
        "                      'identity_verified': False,\n"
        "                      'expected_identity': expected,\n"
        "                      'restored_identity': '',\n"
        "                      'engine_executable': True}))\n"
        "    sys.exit(0)\n"
        "sys.exit(subprocess.call([sys.executable, real] + sys.argv[1:]))\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)


if __name__ == "__main__":
    raise SystemExit(main())
