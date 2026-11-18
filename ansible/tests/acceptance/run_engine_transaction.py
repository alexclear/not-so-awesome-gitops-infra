#!/usr/bin/env python3
"""Acceptance of the PolyStrata deployment's rollback transactions.

The runner builds a simulated guest, runs the *real* task files of the
`polystrata` and `polystrata_service` roles against it with injected
failures, and then checks the state of the guest.

The faults that are injected are the ones that the rollback has to
survive, and every one of them is a fault of a *different* transaction:

1. A failure of the *build* after the new engine has been installed. The
   stub of the upstream procedure installs an engine whose metadata does
   not carry the toolkit of the card, so the proof of the build fails
   after the installation. The previous engine has to be restored.

2. A failure of the *restoration* itself. The preserved engine is made
   unusable before the restoration, so that the restoration fails. The
   preserved engine must never be deleted: it is the only copy of the
   working engine, and the deployment has to fail loudly.

2b. A failure of the *identity check* of the restoration. The preserved
   engine is an impostor of the engine that ran. The identity has to be
   checked before anything is moved, so that the failed check leaves the
   filesystem exactly as it was.

3. A failure of the *activation* after a successful compilation. The fake
   API answers the health endpoint and the models endpoint, and then it
   answers the completion with an empty content. The rescue of the
   service role has to restore the previous engine, put the previous unit
   back and prove the previous model on the authenticated endpoint. The
   proof is made on the *live* answer of the simulated service: the
   systemd shim switches the fake API back to the previous model only
   when the rollback really put the previous unit and the previous engine
   in place.

4. A failure of the *cleanup* of the preserved engine. The healthy new
   service has to survive it, and the incomplete cleanup has to be
   reported instead of starting a rollback against an artifact that the
   cleanup was removing.

5. A *fresh installation*, both for the build transaction and for the
   activation. There is no earlier engine, so there is nothing to roll
   back to, and neither transaction may refuse to proceed for the lack
   of a rollback target.

6. An *interrupted upgrade*. The guest carries an executable at the
   expected path, no preserved engine and no transaction record. The
   state cannot be established, and the deployment has to halt instead
   of guessing that there is nothing to roll back to.

7. The *negative controls*. Every mutation of the rollback has to turn
   the acceptance red, because a suite that stays green when the
   rollback is broken proves nothing about the rollback.

The assertions are made on the *task outcomes* and not on the presence
of a task banner in the transcript. Ansible's block semantics make that
difference decisive: an outer ``rescue`` can recover an inner failure
and let the execution continue, so the presence of a name in the
transcript proves nothing about the outcome of the task. The exit status
of every play is preserved and asserted as well.

The runner needs the Ansible CLI and a writable temporary directory. When
there is no usable Ansible installation the acceptance is NOT EXECUTED,
which is reported with its own exit status and never as a pass.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
ACCEPTANCE = Path(__file__).resolve().parent

# The exit status of a run that could not be executed at all. It is
# distinct from a failure of a check, so that a skipped acceptance is
# never read as a green gate.
EXIT_NOT_EXECUTED = 3


def ansible_playbook() -> list[str] | None:
    """Return the command that runs a playbook, or None.

    A nix or venv installation wraps the Ansible entry point in a
    script that adds its dependencies to ``sys.path``. The wrapper is
    parsed here, so that the acceptance runs with exactly the Ansible
    installation the operator runs. The wrapped script is invoked
    through a small runner that calls the module entry point, because
    the wrapper overwrites ``sys.argv[0]`` with the name of the
    installed console script.
    """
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
            return [match.group(1), str(Path(__file__).resolve().parent / "_ansible_runner.py")]
    return [str(wrapper)]


def python_path() -> str:
    """Return the site-packages of the Ansible installation, if any.

    The wrapped script adds its dependencies to ``sys.path`` itself, so
    the runner needs the same paths to import Ansible.
    """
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
            # The banner of a task is `TASK [name] ***...***`. The name
            # is what is between the first bracket and the decoration.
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


# The placeholder that the templating engine of an Ansible release may
# leave in an argument list. The `omit` placeholder removes a module
# option and not an element of a list, so an argument list that carries
# it depends on the behaviour of the release that runs the deployment.
ARGUMENT_PLACEHOLDER = "__omit_place_holder__"


def read_executed_argv(guest_root: Path) -> dict[str, list]:
    """Return the argument lists that the executor really received.

    The callback of the acceptance records the argument list of every
    command of the transaction that ran. The lists are therefore observed
    where they were executed and not in the source of the task file,
    which is the only place where the behaviour of the templating
    engine of the Ansible release can be observed.
    """
    recorded = guest_root / "executed-argv.json"
    if not recorded.is_file():
        return {}
    try:
        payload = json.loads(recorded.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    if not isinstance(payload, dict):
        return {}
    return {
        name: value
        for name, value in payload.items()
        if isinstance(value, list)
    }


def build_guest(root: Path) -> None:
    """Build the simulated guest with a working engine and a unit."""
    install = root / "opt" / "polystrata"
    (install / ".venv" / "bin").mkdir(parents=True)
    (install / "engine-poly").mkdir(parents=True)
    (root / "etc" / "systemd" / "system").mkdir(parents=True)
    (root / "var" / "lib" / "polystrata").mkdir(parents=True)

    python = install / ".venv" / "bin" / "python"
    python.write_text('#!/bin/sh\nexec /usr/bin/env python3 "$@"\n', encoding="utf-8")
    python.chmod(0o755)

    engine = install / "engine-poly" / "strata-poly"
    engine.write_text("#!/bin/sh\necho old-engine\n", encoding="utf-8")
    engine.chmod(0o755)

    (install / "strata-old.json").write_text(
        json.dumps({"exe": str(engine), "model_name": "old-model"}), encoding="utf-8"
    )
    (root / "etc" / "systemd" / "system" / "polystrata.service").write_text(
        "[Unit]\nDescription=previous model\n", encoding="utf-8"
    )

    # The stub of the upstream procedure. It installs an engine whose
    # metadata does not carry the toolkit of the card, so that the proof
    # of the build fails *after* the engine has been installed.
    setup = install / "setup.sh"
    setup.write_text(
        "#!/bin/sh\n"
        "mkdir -p engine-poly\n"
        "printf '#!/bin/sh\\necho new-broken-engine\\n' > engine-poly/strata-poly\n"
        "chmod +x engine-poly/strata-poly\n"
        "printf '{\"source\": \"local\", \"toolkit\": 11, \"archs\": [61], "
        "\"src\": \"other\"}\\n' > engine-poly/BUILD.json\n"
        "exit 0\n",
        encoding="utf-8",
    )
    setup.chmod(0o755)


def build_fresh_guest(root: Path) -> None:
    """Build the simulated guest of a *fresh installation*.

    The guest has no engine at all and no preserved engine, so the
    deployment has nothing to roll back to. A fresh installation must
    not pretend that an earlier working engine exists.
    """
    install = root / "opt" / "polystrata"
    (install / ".venv" / "bin").mkdir(parents=True)
    (root / "etc" / "systemd" / "system").mkdir(parents=True)
    (root / "var" / "lib" / "polystrata").mkdir(parents=True)
    (root / "etc" / "polystrata-credentials").mkdir(parents=True)

    python = install / ".venv" / "bin" / "python"
    python.write_text('#!/bin/sh\nexec /usr/bin/env python3 "$@"\n', encoding="utf-8")
    python.chmod(0o755)

    # The run configuration of the selected model, but no engine and no
    # preserved engine: this is a fresh installation.
    (install / "strata-new.json").write_text(
        json.dumps({"exe": str(install / "engine-poly" / "strata-poly"), "model_name": "new-model"}),
        encoding="utf-8",
    )
    (install / "strata-newpack.log").write_text(
        "strata serve: decode expert cache hit rate: 100.0%\n", encoding="utf-8"
    )


def build_activation_guest(root: Path, model_config: str = "strata-new.json") -> None:
    """Build the simulated guest for the acceptance of the activation.

    The guest carries a working engine, a preserved copy of that engine
    (the rollback target of the activation), the unit of the previous
    model and the run configuration of the selected model.
    """
    install = root / "opt" / "polystrata"
    (install / ".venv" / "bin").mkdir(parents=True)
    (root / "etc" / "systemd" / "system").mkdir(parents=True)
    (root / "var" / "lib" / "polystrata").mkdir(parents=True)
    (root / "etc" / "polystrata-credentials").mkdir(parents=True)

    python = install / ".venv" / "bin" / "python"
    python.write_text('#!/bin/sh\nexec /usr/bin/env python3 "$@"\n', encoding="utf-8")
    python.chmod(0o755)

    # The engine that runs now. The activation replaces it, and the
    # preserved copy is the rollback target of the activation.
    engine = install / "engine-poly" / "strata-poly"
    engine.parent.mkdir(parents=True)
    engine.write_text("#!/bin/sh\necho new-engine\n", encoding="utf-8")
    engine.chmod(0o755)

    # The engine that ran before the deployment is preserved with the
    # *real* helper, so that the identity of the rollback target is
    # recorded exactly as the deployment records it, and so that the
    # transaction record of the replacement is written exactly as the
    # deployment writes it.
    #
    # The record matters: a recovery directory that carries no
    # transaction record is an *orphan*, and an orphan is not a
    # verifiable rollback target. The deployment refuses it, and the
    # acceptance has to exercise the state that the deployment really
    # produces.
    preserve = root / "opt" / ".polystrata-engine-preserve"
    previous = preserve / "engine"
    previous.mkdir(parents=True)
    rollback = previous / "strata-poly"
    rollback.write_text("#!/bin/sh\necho old-engine\n", encoding="utf-8")
    rollback.chmod(0o755)
    helper = install / "engine_preserve.py"
    shutil.copy(ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py", helper)
    identity = subprocess.run(
        [
            sys.executable,
            str(helper),
            "identity",
            "--preserve-dir",
            str(preserve),
            "--engine-dir",
            str(previous),
            "--preserved-name",
            "engine",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    recorded = json.loads(identity.stdout.strip() or "{}").get("identity", "")
    (preserve / "identity.json").write_text(
        json.dumps({"identity": recorded}, sort_keys=True) + "\n", encoding="utf-8"
    )
    # The record of the replacement: the engine that ran was moved
    # aside, and the preserved engine is the rollback target of the
    # activation.
    (preserve / "transaction.json").write_text(
        json.dumps(
            {
                "phase": "built",
                "prior_identity": recorded,
                "kind": "replacement",
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    # A copy of the engine of the previous model is kept outside of the
    # preservation directory. A successful rollback *moves* the preserved
    # engine into the engine directory, so the preservation directory is
    # empty afterwards and cannot be compared against anything.
    previous_engine = root / "previous-engine"
    previous_engine.mkdir(parents=True)
    shutil.copy(rollback, previous_engine / "strata-poly")
    (previous_engine / "strata-poly").chmod(0o755)

    (install / model_config).write_text(
        json.dumps({"exe": str(engine), "model_name": "new-model"}), encoding="utf-8"
    )
    (root / "etc" / "systemd" / "system" / "polystrata.service").write_text(
        "[Unit]\nDescription=previous model\n", encoding="utf-8"
    )

    # The engine log of the simulated guest. It carries no tail-skip
    # line, so the observation of the optimisation is "not active".
    (install / "strata-newpack.log").write_text(
        "strata serve: decode expert cache hit rate: 100.0%\n", encoding="utf-8"
    )


def activation_variables(guest_root: Path, port: int) -> dict[str, str]:
    """Return the variables that the acceptance play of the activation needs.

    The values are passed as extra variables, because they have to win
    over the defaults of the role that the play loads with `vars_files`.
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
        "polystrata_service_engine_preserve_dir": f"{guest_root}/opt/.polystrata-engine-preserve",
        "polystrata_service_engine_preserved_name": "engine",
        "polystrata_service_engine_preserve_helper": f"{install}/engine_preserve.py",
        "polystrata_service_api_key_credential_dir": f"{guest_root}/etc/polystrata-credentials",
        "polystrata_service_api_key_credential_file": f"{guest_root}/etc/polystrata-credentials/api-key",
        "polystrata_service_api_key_credential_name": "polystrata-api-key",
        "polystrata_service_api_key_credential_owner": current_user(),
        "polystrata_service_api_key_credential_group": primary_group(),
        "polystrata_service_api_key_wrapper_path": f"{install}/polystrata-start",
        "polystrata_service_unit_path": f"{guest_root}/etc/systemd/system/polystrata.service",
        "polystrata_service_evidence_dir": f"{guest_root}/var/lib/polystrata",
        "polystrata_model_name": "NEW-MODEL",
        "polystrata_model_pack": "newpack",
        "polystrata_model_tail_skip": "6",
        "polystrata_model_config": "strata-new.json",
        "polystrata_cuda_home": "/usr/local/cuda-12.9",
        "polystrata_service_memory_lock": "infinity",
    }


def stage_play(directory: Path, name: str) -> Path:
    """Copy an acceptance play into the temporary directory.

    The play is copied so that its own directory is the temporary one:
    the template directory that the play writes into is then a temporary
    directory as well, and the source tree of the repository is never
    written to by an acceptance run.
    """
    target = directory / name
    shutil.copy(ACCEPTANCE / name, target)
    return target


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


class FakeApi:
    """The fake PolyStrata API that the activation acceptance runs against."""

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
        import urllib.error
        import urllib.request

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
        """Return the answer of the health endpoint, or an empty dict."""
        return self._get("/health")

    def completion(self, model: str = "old-model") -> dict:
        """Return the answer of an authenticated completion.

        The answer is the *live* answer of the simulated service, so that
        the acceptance observes what the service really answers after the
        rollback and not what the transcript says about it.
        """
        import urllib.request

        body = json.dumps(
            {
                "model": model,
                "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
                "temperature": 0,
                "max_tokens": 64,
                "stream": False,
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/chat/completions",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer test-key",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001 - the acceptance reports the failure
            return {}

    def _get(self, path: str) -> dict:
        """Return the answer of a GET endpoint, or an empty dict."""
        import urllib.request

        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}{path}", timeout=10
            ) as response:
                return json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001 - the acceptance reports the failure
            return {}

    def requests(self) -> int:
        """Return the number of requests that the server answered."""
        try:
            return int((self.control / "requests").read_text(encoding="utf-8").strip() or "0")
        except (OSError, ValueError):
            return 0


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



def run_playbook(
    command: list[str],
    directory: Path,
    extra: list[str],
    guest_root: Path,
    variables: dict[str, str] | None = None,
    api_control: Path | None = None,
    previous_unit: Path | None = None,
    previous_engine: Path | None = None,
    new_model: str = "",
    new_mode: str = "",
) -> PlaybookResult:
    """Run the acceptance play and return its result.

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
    for name, value in (variables or {}).items():
        definitions.extend(["-e", f"{name}={value}"])
    # The play of the activation is copied into the temporary directory,
    # so that the template directory of the play is a temporary one and
    # the source tree of the repository is never written to.
    definitions.extend(["-e", f"acceptance_template_dir={directory / 'templates'}"])
    definitions.extend(["-e", f"acceptance_file_dir={directory / 'files'}"])
    # The shims of the acceptance need to know where the simulated guest
    # is, so that an absolute path of the role lands inside it and not on
    # the control host.
    environment["POLYSTRATA_ACCEPTANCE_ROOT"] = str(guest_root)
    # The real helper, so that a guest whose helper is replaced can fall
    # back to it for the operations that it does not replace.
    environment["POLYSTRATA_ACCEPTANCE_REAL_HELPER"] = str(
        ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py"
    )
    environment.setdefault(
        "POLYSTRATA_ACCEPTANCE_SYSTEMD_LOG", str(directory / "systemd.log")
    )
    # The systemd shim switches the fake API back to the previous model
    # when, and only when, the rollback really put the previous unit and
    # the previous engine in place. The paths of the guest tell it where
    # to look.
    if api_control is not None:
        environment["POLYSTRATA_ACCEPTANCE_API_CONTROL"] = str(api_control)
    if previous_unit is not None:
        environment["POLYSTRATA_ACCEPTANCE_PREVIOUS_UNIT"] = str(previous_unit)
    if previous_engine is not None:
        # The copy of the engine of the previous model. It is a file and
        # not a directory: the shim compares it with the engine that is
        # in place, byte for byte.
        environment["POLYSTRATA_ACCEPTANCE_PREVIOUS_ENGINE"] = str(previous_engine)
    if new_model:
        # The model that the deployment installs. The shim switches the
        # simulated service to it when the deployment restarts the
        # service with the new unit.
        environment["POLYSTRATA_ACCEPTANCE_NEW_MODEL"] = new_model
    if new_mode:
        environment["POLYSTRATA_ACCEPTANCE_NEW_MODE"] = new_mode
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
    # The control host has no service manager. The fake `systemctl` of
    # the acceptance is put first on the PATH, so that the roles reach
    # the service manager instead of failing on its absence. A guest
    # that carries its own shim directory comes first, so that a
    # negative control can replace the service manager of the play.
    shim_path = str(guest_root / "shim") if (guest_root / "shim").is_dir() else ""
    prefix = f"{shim_path}{os.pathsep}" if shim_path else ""
    environment["PATH"] = f"{prefix}{ACCEPTANCE / 'library_shim'}{os.pathsep}{environment.get('PATH', '')}"
    completed = subprocess.run(
        command
        + [
            "-i",
            str(directory / "inventory.ini"),
        ]
        + definitions
        + extra,
        cwd=str(directory),
        capture_output=True,
        text=True,
        check=False,
        env=environment,
    )
    return PlaybookResult(
        completed.returncode, completed.stdout + completed.stderr
    )


def disable_service_restart(
    guest: Path, api: "FakeApi", previous_unit: Path
) -> None:
    """Break the rollback by disabling the restart of the service.

    The rollback restores the unit and the engine, but the service is
    never restarted, so the previous model never comes up. The simulated
    service keeps answering with the new model, and the acceptance has
    to observe that the rollback was not complete.

    The shim of the guest is replaced by one that never switches the
    model, which is what a service manager that does not restart the
    service does. The replacement is put first on the PATH of the play.
    """
    shim_dir = guest / "shim"
    shim_dir.mkdir(parents=True, exist_ok=True)
    (shim_dir / "systemctl").write_text(
        "#!/bin/sh\n"
        "# A service manager that does not restart the service.\n"
        'log="${POLYSTRATA_ACCEPTANCE_SYSTEMD_LOG:-/dev/null}"\n'
        'if [ -n "$log" ] && [ "$log" != "/dev/null" ]; then\n'
        '    printf "%s\\n" "$*" >> "$log" 2>/dev/null || true\n'
        "fi\n"
        'case "$1" in\n'
        "    show)\n"
        '        for argument in "$@"; do\n'
        '            if [ "$argument" = "ExecStart" ]; then\n'
        '                echo "ExecStart="\n'
        "                exit 0\n"
        "            fi\n"
        "        done\n"
        '        echo "LoadState=loaded"\n'
        '        echo "ActiveState=active"\n'
        '        echo "SubState=running"\n'
        '        echo "UnitFileState=static"\n'
        '        echo "CanStart=yes"\n'
        '        echo "CanStop=yes"\n'
        "        exit 0\n"
        "        ;;\n"
        '    is-system-running)\n'
        '        echo "running"\n'
        "        exit 0\n"
        "        ;;\n"
        '    list-units)\n'
        '        echo "polystrata.service loaded active running PolyStrata"\n'
        "        exit 0\n"
        "        ;;\n"
        "esac\n"
        "exit 0\n",
        encoding="utf-8",
    )
    (shim_dir / "systemctl").chmod(0o755)
    api.set("model", "old-model")
    api.set("mode", "ok")


def restore_the_wrong_unit(
    guest: Path, api: "FakeApi", previous_unit: Path
) -> None:
    """Break the rollback by giving the previous model the wrong unit.

    The copy of the unit of the previous model is not the unit that is
    in place, so the shim refuses to switch the simulated service back
    to the previous model. The rollback is incomplete, and the
    acceptance has to observe that.
    """
    previous_unit.write_text(
        "[Unit]\nDescription=the wrong model\n", encoding="utf-8"
    )
    api.set("model", "old-model")
    api.set("mode", "ok")


def answer_an_invalid_completion(
    guest: Path, api: "FakeApi", previous_unit: Path
) -> None:
    """Break the activation by answering with an invalid completion.

    The completion carries no content at all, so the activation fails
    for a reason that is not the one under test. The acceptance has to
    observe the failure instead of reading a success out of the
    transcript.
    """
    api.set("model", "old-model")
    api.set("mode", "invalid")


# The negative controls of the acceptance. Every one of them has to turn
# the acceptance red: a suite that stays green when the rollback is
# broken proves nothing about the rollback.
NEGATIVE_CONTROLS = (
    ("no-service-restart", disable_service_restart),
    ("wrong-unit", restore_the_wrong_unit),
    ("invalid-completion", answer_an_invalid_completion),
)


def main() -> int:
    command = ansible_playbook()
    if command is None:
        print(
            "NOT_EXECUTED: no usable Ansible installation: the acceptance "
            "could not run",
            file=sys.stderr,
        )
        return EXIT_NOT_EXECUTED

    directory = Path(tempfile.mkdtemp(prefix="polystrata-acceptance-"))
    failures: list[str] = []
    transcripts: dict[str, str] = {}

    def check(name: str, condition: bool) -> None:
        status = "PASS" if condition else "FAIL"
        print(f"[{status}] {name}")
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
        guest = directory / "guest"
        build_guest(guest)
        write_config(directory)

        result = run_playbook(
            command,
            directory,
            [str(ACCEPTANCE / "engine_transaction.yml")],
            guest,
        )
        transcript("build", result)

        # 1. The failure of the build after the install. The rescue of
        #    the transaction has to have run, and every task of it has to
        #    have *succeeded*. The transcript of a task that failed inside
        #    a block that has a rescue carries the failure, and the
        #    presence of the banner proves nothing.
        check_task(
            "the restoration of the engine ran",
            result,
            "Restore the engine that runs now",
            "ok",
        )
        check_task(
            "the restoration of the engine was proved",
            result,
            "Require the engine that runs now to be restored",
            "ok",
        )
        check_task(
            "the deployment stopped after the failed build",
            result,
            "Stop the deployment after a failed engine build",
            "failed",
        )
        engine = guest / "opt" / "polystrata" / "engine-poly" / "strata-poly"
        check("the previous engine is back in its place", engine.is_file())
        check(
            "the restored engine is the previous one",
            engine.is_file() and "old-engine" in engine.read_text(encoding="utf-8"),
        )
        # The build rescue removes the engine of the failed attempt, so
        # the acceptance expects it to be GONE. The earlier version of
        # this check expected it to be present, which contradicted the
        # implementation: both cannot hold in the same recovery path.
        check(
            "the engine of the failed build was cleaned up",
            not (guest / "opt" / ".polystrata-engine-preserve" / "engine.failed").exists(),
        )

        # 1b. The argument lists that the executor received. The optional
        #     arguments of the helper are built by the task file and they
        #     are the ones that a release of the templating engine can
        #     carry into the list as a literal placeholder. The lists
        #     are observed where they were executed.
        #
        #     The guest of this scenario carries an engine and no
        #     transaction record, so the build was approved explicitly.
        #     The approval is therefore expected in the plan and in the
        #     preservation, and the prior identity is absent, because
        #     the guest has no prior engine to name.
        # 1b. The argument lists that the executor received. The optional
        #     arguments of the helper are built by the task file and they
        #     are the ones that a release of the templating engine can
        #     carry into the list as a literal placeholder. The lists
        #     are observed where they were executed.
        #
        #     The guest of this scenario carries an engine and no
        #     transaction record, so the build was approved explicitly.
        #     The approval is therefore expected in the plan and in the
        #     preservation.
        #
        #     The phase of the transaction is *not* part of this
        #     scenario: the proof of the build fails before the phase is
        #     recorded, and the acceptance of the lifecycle covers it.
        executed = read_executed_argv(guest)
        check(
            "the executor received the argument lists of the transaction",
            set(executed) == {
                "Plan the build of the selected PolyStrata engine",
                "Move the engine that runs now aside",
            },
        )
        for name, arguments in executed.items():
            for argument in arguments:
                check(
                    f"the {name} argument list carries no placeholder",
                    ARGUMENT_PLACEHOLDER not in str(argument),
                )
                check(
                    f"the {name} argument list carries no whitespace",
                    " " not in str(argument),
                )
        plan = executed.get("Plan the build of the selected PolyStrata engine", [])
        preservation = executed.get("Move the engine that runs now aside", [])
        check(
            "the plan carried the approval that the guest required",
            "--approve" in plan,
        )
        check(
            "the preservation carried the approval that the guest required",
            "--approve" in preservation,
        )

        # 2. The failure during the restoration.
        #    2a. The preserved engine is not executable. The recovery copy
        #         has to survive, because it is the only copy of the
        #         working engine.
        #    2b. The preserved engine is an *impostor*: it is executable,
        #         but its identity is not the identity that was recorded
        #         when it was preserved. The identity has to be checked
        #         *before* anything is moved, so that the failed check
        #         leaves the filesystem exactly as it was. The earlier
        #         version of this acceptance only checked that the helper
        #         reported a failure, and the helper moved the impostor
        #         into the engine directory before it noticed the
        #         mismatch: the recovery directory no longer held the
        #         engine, and the failed candidate had already been moved
        #         aside.
        guest2 = directory / "guest2"
        build_guest(guest2)
        preserved = guest2 / "opt" / ".polystrata-engine-preserve" / "engine"
        preserved.mkdir(parents=True)
        broken = preserved / "strata-poly"
        broken.write_text("not executable\n", encoding="utf-8")
        broken.chmod(0o644)

        helper = guest2 / "opt" / "polystrata" / "engine_preserve.py"
        shutil.copy(
            ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py", helper
        )
        completed = subprocess.run(
            [
                sys.executable,
                str(helper),
                "restore",
                "--preserve-dir",
                str(guest2 / "opt" / ".polystrata-engine-preserve"),
                "--engine-dir",
                str(guest2 / "opt" / "polystrata" / "engine-poly"),
                "--preserved-name",
                "engine",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        check("the failed restoration reports a failure", completed.returncode != 0)
        check(
            "the preserved engine is NOT deleted by the failed restoration",
            broken.is_file(),
        )

        # 2b. The impostor. The preserved engine is executable, but it is
        #      not the engine that was preserved. The helper has to
        #      refuse the restoration and to leave *both* directories
        #      exactly as they were.
        guest2b = directory / "guest2b"
        build_guest(guest2b)
        preserve2b = guest2b / "opt" / ".polystrata-engine-preserve"
        preserved2b = preserve2b / "engine"
        preserved2b.mkdir(parents=True)
        impostor = preserved2b / "strata-poly"
        impostor.write_text("#!/bin/sh\necho impostor\n", encoding="utf-8")
        impostor.chmod(0o755)
        # The identity that was recorded names another engine, so the
        # preserved engine is an impostor of the engine that ran.
        (preserve2b / "identity.json").write_text(
            json.dumps({"identity": "strata-poly:0000000000000000"}) + "\n",
            encoding="utf-8",
        )
        engine2b = guest2b / "opt" / "polystrata" / "engine-poly" / "strata-poly"
        engine2b.write_text("#!/bin/sh\necho failed-candidate\n", encoding="utf-8")
        engine2b.chmod(0o755)
        helper2b = guest2b / "opt" / "polystrata" / "engine_preserve.py"
        shutil.copy(
            ROOT / "roles" / "polystrata" / "files" / "engine_preserve.py", helper2b
        )
        # The layout is observed *after* the helper has been installed,
        # so that the copy of the helper itself is not mistaken for a
        # change of the layout.
        before_layout = sorted(
            str(path.relative_to(guest2b))
            for path in guest2b.rglob("*")
            if path.is_file()
        )
        completed2b = subprocess.run(
            [
                sys.executable,
                str(helper2b),
                "restore",
                "--preserve-dir",
                str(preserve2b),
                "--engine-dir",
                str(guest2b / "opt" / "polystrata" / "engine-poly"),
                "--preserved-name",
                "engine",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        payload2b = json.loads(completed2b.stdout.strip() or "{}")
        check(
            "the restoration of an impostor engine reports a failure",
            completed2b.returncode != 0,
        )
        check(
            "the restoration of an impostor engine did not verify the identity",
            payload2b.get("identity_verified") is False,
        )
        after_layout = sorted(
            str(path.relative_to(guest2b))
            for path in guest2b.rglob("*")
            if path.is_file()
        )
        check(
            "the failed identity check left the filesystem layout untouched",
            before_layout == after_layout,
        )
        check(
            "the failed identity check left the recovery copy in place",
            impostor.is_file(),
        )
        check(
            "the failed identity check left the failed candidate in place",
            engine2b.is_file()
            and "failed-candidate" in engine2b.read_text(encoding="utf-8"),
        )
        check(
            "the failed identity check did not move anything aside",
            not (preserve2b / "engine.failed").exists(),
        )

        # 3. The failure of the activation after a successful compilation.
        #    The rescue of the service role has to restore the previous
        #    engine and prove the previous model again.
        #
        #    The proof is made on the *live* answer of the simulated
        #    service and not on the transcript. The systemd shim switches
        #    the fake API back to the previous model when, and only when,
        #    the rollback really put the previous unit and the previous
        #    engine in place. A rollback that restored nothing therefore
        #    leaves the service answering with the new model, and the
        #    acceptance observes that.
        api = FakeApi(directory / "control")
        api.start()
        try:
            guest3 = directory / "guest3"
            build_activation_guest(guest3)
            # The engine of the previous deployment is the preserved
            # copy. The activation replaces the engine in place.
            engine3 = guest3 / "opt" / "polystrata" / "engine-poly" / "strata-poly"
            engine3.write_text("#!/bin/sh\necho new-engine\n", encoding="utf-8")
            engine3.chmod(0o755)
            # The unit of the previous model is kept aside, so that the
            # systemd shim can compare the unit in place with it after
            # the rollback.
            previous_unit3 = guest3 / "previous-unit.service"
            shutil.copy(
                guest3 / "etc" / "systemd" / "system" / "polystrata.service",
                previous_unit3,
            )
            # The simulated service runs the *previous* model when the
            # deployment starts: the role reads the health endpoint to
            # learn which model runs now, and that model is the rollback
            # target. The systemd shim switches the simulated service to
            # the new model when the deployment restarts it with the new
            # unit, and back to the previous model when the rollback
            # restores the previous unit and the previous engine.
            api.set("model", "old-model")
            api.set("mode", "ok")
            result3 = run_playbook(
                command,
                directory,
                [str(stage_play(directory, "activation_transaction.yml"))],
                guest3,
                activation_variables(guest3, api.port),
                api_control=api.control,
                previous_unit=previous_unit3,
                previous_engine=guest3 / "previous-engine" / "strata-poly",
                new_model="new-model",
                new_mode="broken",
            )
            transcript("activation", result3)

            # The intended activation failure has to have happened.
            check_task(
                "the activation failed as the acceptance requires",
                result3,
                "Validate the chat completion response structure and content",
                "failed",
            )
            # The rollback tasks have to have *succeeded*. The presence
            # of their banners proves nothing.
            check_task(
                "the rollback restored the engine",
                result3,
                "Restore the engine that ran before the deployment",
                "ok",
            )
            check_task(
                "the rollback proved the identity of the restored engine",
                result3,
                "Require the engine that ran before the deployment to be restored",
                "ok",
            )
            check_task(
                "the rollback restored the unit of the previous model",
                result3,
                "Restore the unit of the previous model",
                "ok",
            )
            check_task(
                "the rollback restarted the service on the previous model",
                result3,
                "Restart the PolyStrata service on the previous model",
                "ok",
            )
            check_task(
                "the deployment stopped after the failed activation",
                result3,
                "Stop the deployment after a failed activation",
                "failed",
            )
            # The identity of the restored engine has to be *verified*,
            # and not merely mentioned in the transcript. The evidence
            # of the failed activation carries the boolean, and the
            # report of the rollback carries the same fact in words.
            #
            # The evidence is rendered by Ansible, and the rendering of
            # a boolean is not the same in every context: it is `true` in
            # JSON and `True` in the representation of a Python
            # dictionary. The check accepts both, and it requires that
            # the value is *true* and not merely present.
            identity_lines = [
                line
                for line in result3.output.splitlines()
                if "identity_verified" in line
            ]
            check(
                "the identity of the restored engine was verified",
                any(
                    "identity_verified" in line
                    and (
                        "true" in line.lower().split("identity_verified", 1)[1][:20]
                    )
                    for line in identity_lines
                ),
            )
            check(
                "the report of the rollback says that the identity was verified",
                "restored and its identity was verified" in result3.output,
            )
            restored = guest3 / "opt" / "polystrata" / "engine-poly" / "strata-poly"
            check("the previous engine is back in its place", restored.is_file())
            check(
                "the restored engine is the previous one",
                restored.is_file()
                and "old-engine" in restored.read_text(encoding="utf-8"),
            )
            # The rollback must be proven on the *live* answer of the
            # restored service: the model identity and a nonempty
            # completion.
            health3 = api.health()
            check(
                "the restored service answers with the previous model",
                health3.get("model") == "old-model",
            )
            check(
                "the restored service is healthy",
                health3.get("status") == "ok" and health3.get("loaded") is True,
            )
            completion3 = api.completion("old-model")
            choices3 = completion3.get("choices") or []
            content3 = ""
            if choices3:
                content3 = (choices3[0].get("message") or {}).get("content") or ""
            check(
                "the restored service answers an authenticated completion",
                bool(content3.strip()),
            )
            check(
                "the restored service requires the API key",
                health3.get("api_key") is True,
            )
            # The rollback is complete only when the guest really serves
            # the previous model again. The report of the rollback says
            # so in words, and the evidence of the failed activation
            # carries the boolean.
            check(
                "the rollback was reported as complete",
                "The rollback is" in result3.output
                and "complete" in result3.output
                and "INCOMPLETE" not in result3.output,
            )
        finally:
            api.stop()

        # 4. The committed activation and its cleanup. The healthy new
        #    service has to survive the cleanup, and the cleanup must not
        #    start a rollback against the artifact that it removes.
        guest4 = directory / "guest4"
        build_activation_guest(guest4)
        api4 = FakeApi(directory / "control4")
        api4.start()
        try:
            # The simulated service runs the previous model until the
            # deployment restarts it with the new unit.
            api4.set("model", "old-model")
            api4.set("mode", "ok")
            result4 = run_playbook(
                command,
                directory,
                [str(stage_play(directory, "activation_transaction.yml"))],
                guest4,
                activation_variables(guest4, api4.port),
                api_control=api4.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("cleanup", result4)
            check_task(
                "the committed activation removed the preserved engine",
                result4,
                "Remove the preserved engine after the committed activation",
                "ok",
            )
            check(
                "the cleanup is outside the reversible transaction",
                not result4.attempted("Restore the engine that ran before the deployment"),
            )
            check(
                "the activation was not rolled back",
                not result4.attempted("Stop the deployment after a failed activation"),
            )
            check(
                "the committed activation did not stop the deployment",
                result4.returncode == 0,
            )
            check(
                "the preserved engine is gone after the committed activation",
                not (
                    guest4
                    / "opt"
                    / ".polystrata-engine-preserve"
                    / "engine"
                    / "strata-poly"
                ).exists(),
            )
        finally:
            api4.stop()

        # 5. The fresh installation. The guest has no engine and no
        #    preserved engine, so the deployment must not refuse the
        #    activation for the lack of a rollback target.
        guest5 = directory / "guest5"
        build_fresh_guest(guest5)
        api5 = FakeApi(directory / "control5")
        api5.start()
        try:
            # A fresh installation has no previous model, so the
            # simulated service comes up on the new model at once.
            api5.set("model", "new-model")
            api5.set("mode", "ok")
            result5 = run_playbook(
                command,
                directory,
                [str(stage_play(directory, "activation_transaction.yml"))],
                guest5,
                activation_variables(guest5, api5.port),
                api_control=api5.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("fresh", result5)
            check(
                "the fresh installation was not refused for a missing rollback target",
                "no rollback target" not in result5.output,
            )
            check(
                "the fresh installation was classified as such",
                "fresh_installation" in result5.output,
            )
            check(
                "the fresh installation was not rolled back",
                not result5.attempted("Restore the engine that ran before the deployment"),
            )
            check(
                "the fresh installation did not stop the deployment",
                result5.returncode == 0,
            )
        finally:
            api5.stop()

        # 6. The unchanged deployment. The engine is in place and no
        #    engine was preserved, so the second run of a successful
        #    deployment must not fail for the lack of a rollback target.
        guest6 = directory / "guest6"
        build_activation_guest(guest6)
        # The preserved engine of the previous successful run was
        # removed by its cleanup, so the guest is in the unchanged state.
        shutil.rmtree(guest6 / "opt" / ".polystrata-engine-preserve", ignore_errors=True)
        api6 = FakeApi(directory / "control6")
        api6.start()
        try:
            api6.set("model", "old-model")
            api6.set("mode", "ok")
            result6 = run_playbook(
                command,
                directory,
                [str(stage_play(directory, "activation_transaction.yml"))],
                guest6,
                activation_variables(guest6, api6.port),
                api_control=api6.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("unchanged", result6)
            check(
                "the unchanged deployment was classified as such",
                "unchanged" in result6.output,
            )
            check(
                "the unchanged deployment was not refused for a missing rollback target",
                "no rollback target" not in result6.output,
            )
            check(
                "the unchanged deployment was not rolled back",
                not result6.attempted("Restore the engine that ran before the deployment"),
            )
            check(
                "the unchanged deployment did not stop the deployment",
                result6.returncode == 0,
            )
        finally:
            api6.stop()
        # 7. The failure of the restoration of the activation. The
        #    preserved engine is made unusable before the restoration, so
        #    that the restoration fails. The deployment has to fail loudly
        #    and the recovery copy has to survive on the guest.
        guest7 = directory / "guest7"
        build_activation_guest(guest7)
        # The preserved engine is not executable, so the restoration of
        # it cannot succeed.
        broken = guest7 / "opt" / ".polystrata-engine-preserve" / "engine" / "strata-poly"
        broken.chmod(0o644)
        api7 = FakeApi(directory / "control7")
        api7.start()
        try:
            api7.set("model", "old-model")
            api7.set("mode", "ok")
            result7 = run_playbook(
                command,
                directory,
                [str(stage_play(directory, "activation_transaction.yml"))],
                guest7,
                activation_variables(guest7, api7.port),
                api_control=api7.control,
                new_model="new-model",
                new_mode="broken",
            )
            transcript("restore-failure", result7)
            # A preserved engine that is not executable is still a
            # preserved engine, so the deployment is a replacement and it
            # needs a rollback target. The unusable target is refused
            # *before* the activation starts, so the deployment fails
            # loudly instead of activating an engine that could not be
            # rolled back.
            check_task(
                "the unusable rollback target stopped the deployment",
                result7,
                "Require a preserved engine as the rollback target of a replacement",
                "failed",
            )
            check(
                "the unusable rollback target was reported as a failure",
                "could not be rolled back to a working engine" in result7.output,
            )
            check(
                "the activation did not start without a rollback target",
                not result7.attempted("Activate the selected model and prove that it serves"),
            )
            check(
                "the recovery copy survived the failed restoration",
                broken.is_file(),
            )
        finally:
            api7.stop()

        # 8. The failure of the cleanup of the preserved engine. The
        #    healthy new service has to survive it, and the incomplete
        #    cleanup has to be reported instead of starting a rollback
        #    against the artifact that the cleanup was removing.
        guest8 = directory / "guest8"
        build_activation_guest(guest8)
        # The helper of the guest refuses the removal of the preserved
        # engine, and it does everything else with the real helper, so
        # that the state of the deployment is still classified correctly.
        helper8 = guest8 / "opt" / "polystrata" / "engine_preserve.py"
        helper8.write_text(
            "#!/usr/bin/env python3\n"
            "import json\n"
            "import os\n"
            "import subprocess\n"
            "import sys\n"
            "\n"
            "if len(sys.argv) > 1 and sys.argv[1] == 'remove':\n"
            "    print(json.dumps({'ok': False, 'action': 'failed',\n"
            "                      'error': 'the removal was refused by the test'}))\n"
            "    sys.exit(1)\n"
            "\n"
            "real = os.environ['POLYSTRATA_ACCEPTANCE_REAL_HELPER']\n"
            "sys.exit(subprocess.call([sys.executable, real] + sys.argv[1:]))\n",
            encoding="utf-8",
        )
        api8 = FakeApi(directory / "control8")
        api8.start()
        try:
            api8.set("model", "old-model")
            api8.set("mode", "ok")
            result8 = run_playbook(
                command,
                directory,
                [str(stage_play(directory, "activation_transaction.yml"))],
                guest8,
                activation_variables(guest8, api8.port),
                api_control=api8.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("cleanup-failure", result8)
            check_task(
                "the failed cleanup was reported as an incomplete cleanup",
                result8,
                "Report an incomplete cleanup of the preserved engine",
                "ok",
            )
            check(
                "the failed cleanup did not roll the activation back",
                not result8.attempted("Restore the engine that ran before the deployment"),
            )
            check(
                "the failed cleanup did not stop the deployment",
                not result8.attempted("Stop the deployment after a failed activation"),
            )
            check(
                "the recovery copy survived the failed cleanup",
                (
                    guest8
                    / "opt"
                    / ".polystrata-engine-preserve"
                    / "engine"
                    / "strata-poly"
                ).is_file(),
            )
        finally:
            api8.stop()

        # 9. The fresh *build*. The guest has no engine at all, so the
        #    build has to proceed without a rollback target. The earlier
        #    version of this acceptance only exercised the service role
        #    for a fresh installation, and it therefore missed that the
        #    build transaction itself refused to compile the first engine
        #    without a preserved engine.
        guest9 = directory / "guest9"
        build_fresh_guest(guest9)
        # The guest of a fresh installation has no engine, but the build
        # transaction needs the directory of the engine to exist as the
        # destination of the build.
        (guest9 / "opt" / "polystrata" / "engine-poly").mkdir(parents=True)
        # The stub of the upstream procedure installs an engine whose
        # metadata does not carry the toolkit of the card, so that the
        # proof of the build fails *after* the installation. The fresh
        # build has to reach that failure and not stop before it.
        setup9 = guest9 / "opt" / "polystrata" / "setup.sh"
        setup9.write_text(
            "#!/bin/sh\n"
            "mkdir -p engine-poly\n"
            "printf '#!/bin/sh\\necho new-broken-engine\\n' > engine-poly/strata-poly\n"
            "chmod +x engine-poly/strata-poly\n"
            "printf '{\"source\": \"local\", \"toolkit\": 11, \"archs\": [61], "
            "\"src\": \"other\"}\\n' > engine-poly/BUILD.json\n"
            "exit 0\n",
            encoding="utf-8",
        )
        setup9.chmod(0o755)
        result9 = run_playbook(
            command,
            directory,
            [str(ACCEPTANCE / "engine_transaction.yml")],
            guest9,
        )
        transcript("fresh-build", result9)
        # The build has to have started: the fresh installation must not
        # be refused for the lack of a rollback target.
        check_task(
            "the fresh build moved the engine aside",
            result9,
            "Move the engine that runs now aside",
            "ok",
        )
        check_task(
            "the fresh build did not require a preserved engine",
            result9,
            "Require a preserved engine that is executable",
            "ok",
        )
        check_task(
            "the fresh build compiled the engine",
            result9,
            "Build the selected PolyStrata engine",
            "ok",
        )
        # The proof of the build fails, so the deployment stops, and the
        # rescue does not pretend to have restored an engine that never
        # existed.
        check_task(
            "the failed fresh build stopped the deployment",
            result9,
            "Stop the deployment after a failed engine build",
            "failed",
        )
        check(
            "the failed fresh build did not pretend to restore an engine",
            "There was no engine to restore" in result9.output,
        )
        check(
            "the failed fresh build did not run a restoration",
            result9.status_of("Restore the engine that runs now")
            in ("skipped", ""),
        )

        # 10. The interrupted upgrade. The guest carries an executable at
        #     the expected path and no preserved engine, and no
        #     transaction record. That is exactly what an interrupted
        #     upgrade leaves behind, and it is indistinguishable from an
        #     unchanged deployment by the filesystem alone. The
        #     deployment has to halt on it instead of bypassing the
        #     rollback requirement on a guess.
        guest10 = directory / "guest10"
        build_activation_guest(guest10)
        # The preserved engine of the previous run is gone and no
        # transaction record was ever written: the state of an
        # interrupted upgrade.
        shutil.rmtree(
            guest10 / "opt" / ".polystrata-engine-preserve", ignore_errors=True
        )
        api10 = FakeApi(directory / "control10")
        api10.start()
        try:
            api10.set("model", "old-model")
            api10.set("mode", "ok")
            result10 = run_playbook(
                command,
                directory,
                [str(stage_play(directory, "activation_transaction.yml"))],
                guest10,
                activation_variables(guest10, api10.port),
                api_control=api10.control,
                new_model="new-model",
                new_mode="ok",
            )
            transcript("interrupted-upgrade", result10)
            check_task(
                "the interrupted upgrade halted the deployment",
                result10,
                "Require the state of the deployment to be observed",
                "failed",
            )
            check(
                "the interrupted upgrade was reported as an unknown state",
                "unknown" in result10.output,
            )
            check(
                "the interrupted upgrade did not activate the model",
                not result10.attempted(
                    "Activate the selected model and prove that it serves"
                ),
            )
            check(
                "the interrupted upgrade did not stop the deployment silently",
                not result10.succeeded(
                    "Require the state of the deployment to be observed"
                ),
            )
        finally:
            api10.stop()

        # 11. The negative controls. Every mutation of the rollback has
        #     to turn the acceptance red. A suite that stays green when
        #     the rollback is broken proves nothing about the rollback.
        #
        #     The controls are:
        #
        #     11a. The service restart is disabled. The rollback then does
        #          not bring the previous model up, and the restored
        #          service keeps answering with the new model.
        #     11b. The unit of the previous model is the wrong one. The
        #          rollback then restores a unit that is not the unit of
        #          the previous model, and the shim refuses to switch the
        #          simulated service back to the previous model.
        #     11c. The completion answers with an invalid reply. The
        #          activation then fails for a reason that is not the one
        #          under test, and the acceptance has to observe the
        #          failure instead of passing it.
        #
        #     The mutation happens *before* the play, so that the
        #     deployment really runs against the broken environment.
        for name, mutate in NEGATIVE_CONTROLS:
            guest11 = directory / f"guest11-{name}"
            build_activation_guest(guest11)
            engine11 = guest11 / "opt" / "polystrata" / "engine-poly" / "strata-poly"
            engine11.write_text("#!/bin/sh\necho new-engine\n", encoding="utf-8")
            engine11.chmod(0o755)
            previous_unit11 = guest11 / "previous-unit.service"
            shutil.copy(
                guest11 / "etc" / "systemd" / "system" / "polystrata.service",
                previous_unit11,
            )
            api11 = FakeApi(directory / f"control11-{name}")
            api11.start()
            try:
                # The simulated service runs the previous model until the
                # deployment restarts it with the new unit.
                api11.set("model", "old-model")
                api11.set("mode", "ok")
                mutate(guest11, api11, previous_unit11)
                result11 = run_playbook(
                    command,
                    directory,
                    [str(stage_play(directory, "activation_transaction.yml"))],
                    guest11,
                    activation_variables(guest11, api11.port),
                    api_control=api11.control,
                    previous_unit=previous_unit11,
                    previous_engine=guest11 / "previous-engine" / "strata-poly",
                    new_model="new-model",
                    new_mode="broken",
                )
                transcript(f"negative-control-{name}", result11)
                # The mutation has to break the rollback proof. The
                # acceptance observes the *live* answer of the service,
                # so a rollback that did not really restore the previous
                # model is detected.
                health11 = api11.health()
                check(
                    f"the negative control '{name}' broke the rollback proof",
                    health11.get("model") != "old-model"
                    or not result11.succeeded(
                        "Require the engine that ran before the deployment to be restored"
                    )
                    or result11.returncode == 0,
                )
            finally:
                api11.stop()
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


if __name__ == "__main__":
    raise SystemExit(main())
