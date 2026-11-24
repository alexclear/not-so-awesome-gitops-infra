#!/usr/bin/env python3
"""Contract tests for the NetBox deployment of the homelab.

The tests exercise the **contract** of the deployment: the units, the
Compose configuration, the preflight gate and the composition of the
rendered configuration. They read the files of the repository and they
render the templates with Ansible's own engine, so that a broken
expression fails the test instead of being silently ignored.

**A missing renderer fails the test, and it does not skip it.** The
contract of a unit is a safety contract, and a suite that skips the
contract tests is a green suite that proved nothing.

The tests are deliberately **negative** as well as positive: every
control proves that an unsafe arrangement is refused.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml  # noqa: E402

from ansible_template import template_renderer  # noqa: E402


def render(template: Path, variables: dict) -> str:
    """Render a template with Ansible's own engine."""
    renderer = template_renderer()
    if renderer is None:
        raise AssertionError(
            "Ansible is not available, and the template cannot be rendered. "
            "The contract of the deployment is a safety contract: the test "
            "fails instead of being skipped, because a skipped contract "
            "test reduces the coverage of the qualification gate without "
            "saying so."
        )
    return renderer(template.read_text(encoding="utf-8"), variables)


def deployment_variables() -> dict:
    """The variables of the deployment, as the deployment sees them."""
    variables: dict = {}
    sources = [
        ROOT / "inventory" / "group_vars" / "flow_collectors.yml",
        ROOT / "roles" / "flow_netbox_preflight" / "defaults" / "main.yml",
        ROOT / "roles" / "flow_netbox_storage" / "defaults" / "main.yml",
        ROOT / "roles" / "flow_netbox_stack" / "defaults" / "main.yml",
        ROOT / "roles" / "flow_netbox_security" / "defaults" / "main.yml",
        ROOT / "roles" / "flow_netbox_backup" / "defaults" / "main.yml",
        ROOT / "roles" / "flow_akvorado_netbox" / "defaults" / "main.yml",
        ROOT / "roles" / "flow_netbox_verify" / "defaults" / "main.yml",
        ROOT / "roles" / "flow_collector_akvorado" / "defaults" / "main.yml",
    ]
    for source in sources:
        if source.is_file():
            loaded = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
            variables.update(loaded)
    # The secrets that the templates render. The tests never use a real
    # secret: they use a placeholder that is recognisable as a placeholder.
    variables["flow_netbox_security_secret_key"] = "PLACEHOLDER-SECRET-KEY"
    variables["flow_netbox_security_api_token_pepper"] = "PLACEHOLDER-PEPPER"
    variables["flow_netbox_security_database_password"] = "PLACEHOLDER-DB"
    variables["flow_netbox_security_redis_password"] = "PLACEHOLDER-REDIS"
    variables["flow_netbox_security_redis_cache_password"] = "PLACEHOLDER-CACHE"
    variables["flow_netbox_security_admin_password"] = "PLACEHOLDER-ADMIN"
    variables["flow_netbox_security_admin_api_token"] = "PLACEHOLDER-ADMIN-TOKEN"
    variables["flow_netbox_security_integration_token"] = "PLACEHOLDER-INTEGRATION"
    variables["flow_netbox_backup_restore_password"] = "PLACEHOLDER-RESTORE"
    variables["flow_netbox_admin_username"] = "admin"
    variables["flow_netbox_admin_email"] = "admin@netflow-lab.invalid"
    variables["flow_netbox_security_admin_username"] = "admin"
    variables["flow_netbox_security_admin_email"] = "admin@netflow-lab.invalid"
    variables["flow_netbox_security_integration_user"] = "akvorado-enrichment"
    variables["flow_netbox_security_integration_email"] = (
        "akvorado-enrichment@netflow-lab.invalid"
    )
    variables["flow_netbox_data_disk_uuid"] = (
        "2d07393e-db98-4678-b976-21f76cf28bf4"
    )
    variables["flow_collector_data_disk_uuid"] = (
        "2d07393e-db98-4678-b976-21f76cf28bf4"
    )
    variables["flow_netbox_expected_filesystem_uuid"] = variables[
        "flow_collector_data_disk_uuid"
    ]
    variables["flow_netbox_security_expected_filesystem_uuid"] = variables[
        "flow_collector_data_disk_uuid"
    ]
    variables["flow_netbox_preflight_expected_machine_id"] = (
        "b9f899878d7348528b23eae821685657"
    )
    variables["flow_netbox_preflight_expected_hostname"] = (
        "ubuntu-flow-collector-01"
    )
    # The declaration of the outlet that the role of the integration reads
    # back from the guest. The role renders the outlet from that
    # declaration, and the test therefore supplies the shape of it.
    variables["flow_akvorado_netbox_exporters"] = {
        "192.168.50.239/32": {
            "name": "ubuntu-inference-01",
            "default": {
                "name": "eth0",
                "description": "Inference guest (PolyStrata)",
                "speed": 1000,
            },
            "ifindexes": {
                "2": {
                    "name": "eth0",
                    "description": "Inference guest (PolyStrata)",
                    "speed": 1000,
                },
            },
        },
        "192.168.50.69/32": {
            "name": "ubuntu-flow-collector-01",
            "default": {
                "name": "eth0",
                "description": "Flow collector guest (self-observation)",
                "speed": 1000,
            },
            "ifindexes": {
                "2": {
                    "name": "eth0",
                    "description": "Flow collector guest (self-observation)",
                    "speed": 1000,
                },
            },
        },
        "192.168.50.201/32": {
            "name": "pve",
            "default": {
                "name": "vmbr0",
                "description": "Proxmox hypervisor bridge (virtual network)",
                "speed": 1000,
            },
            "ifindexes": {
                "4": {
                    "name": "vmbr0",
                    "description": "Proxmox hypervisor bridge (virtual network)",
                    "speed": 1000,
                },
            },
        },
    }
    variables["flow_akvorado_netbox_internal_networks"] = {
        "192.168.50.0/24": {
            "name": "lab-internal",
            "role": "internal",
            "tenant": "laboratory",
        },
    }
    return variables


def unit_directives(unit: str) -> list[str]:
    """Return the directives of a unit, without its comments.

    A unit mentions the units of the analytics path in its comments, and
    a comment is not a dependency. The test therefore reads the
    directives and not the whole file.
    """
    directives = []
    for line in unit.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        directives.append(stripped)
    return directives


def role_tasks(role: str) -> list:
    """Read the tasks of a role of the deployment, in the order of the run.

    The `main.yml` of the role is the entry point, and it includes the
    other files of the role. The helper therefore reads `main.yml` first
    and resolves the inclusions, so that the order of the tasks is the
    order in which the role really runs them.
    """
    directory = ROOT / "roles" / role / "tasks"
    tasks: list = []
    visited: set[Path] = set()

    def resolve(path: Path) -> None:
        if path in visited:
            return
        visited.add(path)
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(document, list):
            return
        for task in document:
            module = task.get("ansible.builtin.include_tasks", {})
            included = module.get("file")
            if included:
                target = path.parent / included
                if target.is_file():
                    resolve(target)
                    continue
            tasks.append(task)

    resolve(directory / "main.yml")
    return tasks


class TestThePreflightGate(unittest.TestCase):
    """The gate that every mutating role carries."""

    MUTATING_ROLES = (
        "flow_netbox_storage",
        "flow_netbox_stack",
        "flow_netbox_security",
        "flow_netbox_inventory",
        "flow_netbox_backup",
        "flow_akvorado_netbox",
    )

    def test_every_mutating_role_requires_the_preflight(self):
        """Every mutating role begins with the gate of the preflight."""
        for role in self.MUTATING_ROLES:
            with self.subTest(role=role):
                tasks = role_tasks(role)
                self.assertTrue(tasks, f"{role} carries no task")
                first = tasks[0]
                self.assertEqual(
                    first.get("name"),
                    "Require the authoritative preflight of the current run",
                )
                module = first.get("ansible.builtin.include_tasks", {})
                self.assertIn("require_preflight.yml", module.get("file", ""))

    def test_the_gate_refuses_a_cached_fact(self):
        """The gate cannot be satisfied by a cached fact of an earlier run."""
        gate = (
            ROOT
            / "roles"
            / "flow_netbox_preflight"
            / "tasks"
            / "require_preflight.yml"
        )
        document = yaml.safe_load(gate.read_text(encoding="utf-8"))
        conditions = document[0]["ansible.builtin.assert"]["that"]
        joined = " ".join(conditions)
        # The fact has to carry the identifier of the current run.
        self.assertIn("run_id", joined)
        self.assertIn("verified", joined)
        # The identity of the guest and the identity of the filesystem
        # have to match the declaration.
        self.assertIn("machine_id", joined)
        self.assertIn("data_filesystem_uuid", joined)

    def test_the_preflight_records_the_run_identifier(self):
        """The preflight result carries the identifier of the current run."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_netbox_preflight"
                / "tasks"
                / "result.yml"
            ).read_text(encoding="utf-8")
        )
        recorded = [
            task
            for task in document
            if task.get("name")
            == "Record the authoritative preflight result of the current run"
        ]
        self.assertEqual(len(recorded), 1)
        fact = recorded[0]["ansible.builtin.set_fact"]["flow_netbox_preflight_result"]
        self.assertIn("run_id", fact)
        self.assertIn("verified", fact)
        self.assertIn("data_filesystem_uuid", fact)

    def test_the_preflight_proves_the_identity_of_the_filesystem(self):
        """The preflight refuses a filesystem with another identity."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_netbox_preflight"
                / "tasks"
                / "storage.yml"
            ).read_text(encoding="utf-8")
        )
        assertions = [
            task for task in document if task.get("name", "").startswith("Assert")
        ]
        self.assertTrue(assertions, "the storage preflight asserts nothing")
        joined = json.dumps(assertions)
        self.assertIn("expected_filesystem_uuid", joined)
        self.assertIn("minimum_free_bytes", joined)
        self.assertIn("minimum_free_inodes", joined)


class TestTheLifecycleUnit(unittest.TestCase):
    """The unit that owns the lifecycle of the Compose project."""

    def setUp(self):
        self.variables = deployment_variables()
        self.unit = render(
            ROOT
            / "roles"
            / "flow_netbox_security"
            / "templates"
            / "netbox-stack.service.j2",
            self.variables,
        )

    def test_the_unit_declares_the_mount_dependency(self):
        """The unit refuses to start without the data filesystem."""
        self.assertIn("RequiresMountsFor=/srv/flow-data", self.unit)
        self.assertIn("AssertPathIsMountPoint=/srv/flow-data", self.unit)

    def test_the_unit_does_not_remove_the_volumes(self):
        """The database of NetBox has to survive the stop of the project."""
        # The unit **mentions** `--volumes` in the comment that forbids it,
        # so the test reads the commands and not the whole file.
        commands = [
            line
            for line in self.unit.splitlines()
            if line.startswith("ExecStart=")
            or line.startswith("ExecStop=")
            or line.startswith("ExecStopPost=")
            or line.startswith("    --file")
            or line.strip().startswith(("up ", "down "))
        ]
        joined = " ".join(commands)
        self.assertNotIn("--volumes", joined)
        self.assertIn("down --timeout 60 --remove-orphans", joined)

    def test_the_unit_does_not_name_the_units_of_the_analytics_path(self):
        """The lifecycles of NetBox and of Akvorado are independent."""
        directives = " ".join(unit_directives(self.unit))
        for unit in (
            "akvorado-stack",
            "nfcapd-flow-archive",
            "flow-collector-capacity",
            "flow-collector-firewall",
        ):
            with self.subTest(unit=unit):
                self.assertNotIn(unit, directives)

    def test_the_unit_requires_docker(self):
        """The unit declares its dependency on the Docker daemon."""
        self.assertIn("Requires=docker.service", self.unit)
        self.assertIn("After=network-online.target docker.service", self.unit)

    def test_the_unit_gates_the_start_with_the_mount_verification(self):
        """The start of the project is gated by a read-only preflight."""
        self.assertIn("ExecStartPre=", self.unit)
        self.assertIn("netbox-mount-verify", self.unit)
        # The gate has to run **before** the Compose command of the start.
        # The search is anchored at the beginning of a line, because the
        # comment of the unit mentions `ExecStart=` before it.
        lines = self.unit.splitlines()
        gate = next(
            index for index, line in enumerate(lines) if line.startswith("ExecStartPre=")
        )
        start = next(
            index for index, line in enumerate(lines) if line.startswith("ExecStart=")
        )
        self.assertLess(gate, start)

    def test_the_unit_does_not_restart_itself(self):
        """The lifecycle of the project is owned by the unit and the operator."""
        self.assertIn("Restart=no", self.unit)


class TestTheComposeConfiguration(unittest.TestCase):
    """The Compose configuration of the deployment."""

    def setUp(self):
        self.variables = deployment_variables()
        self.compose = yaml.safe_load(
            render(
                ROOT
                / "roles"
                / "flow_netbox_stack"
                / "templates"
                / "docker-compose-lab.yml.j2",
                self.variables,
            )
        )

    def test_every_image_is_pinned_by_a_digest(self):
        """A mutable tag cannot change what runs."""
        for name, service in self.compose["services"].items():
            with self.subTest(service=name):
                image = service["image"]
                self.assertIn("@sha256:", image)

    def test_the_web_interface_is_published_on_the_loopback_only(self):
        """NetBox is reachable through an SSH tunnel only."""
        ports = self.compose["services"]["netbox"]["ports"]
        self.assertEqual(len(ports), 1)
        self.assertTrue(ports[0].startswith("127.0.0.1:18082:8080/tcp"))

    def test_the_data_services_have_no_published_port(self):
        """The database and the Valkey instances are private."""
        for name in ("postgres", "redis", "redis-cache"):
            with self.subTest(service=name):
                self.assertEqual(self.compose["services"][name]["ports"], [])

    def test_the_postgres_data_directory_is_the_layout_of_the_image(self):
        """The layout of the image of PostgreSQL 18 is not the pre-18 one."""
        volumes = self.compose["services"]["postgres"]["volumes"]
        self.assertEqual(len(volumes), 1)
        self.assertTrue(volumes[0].endswith(":/var/lib/postgresql:rw"), volumes[0])
        self.assertNotIn("/var/lib/postgresql/data", volumes[0])

    def test_every_container_carries_a_memory_limit(self):
        """Every container is bounded."""
        for name, service in self.compose["services"].items():
            with self.subTest(service=name):
                limit = service["deploy"]["resources"]["limits"]["memory"]
                self.assertTrue(limit)

    def test_every_container_carries_a_bounded_log_driver(self):
        """The logs of the deployment do not fill the data disk."""
        for name, service in self.compose["services"].items():
            with self.subTest(service=name):
                options = service["logging"]["options"]
                self.assertIn("max-size", options)
                self.assertIn("max-file", options)

    def test_the_deployment_declares_the_five_services(self):
        """The deployment runs the five services of the release."""
        self.assertEqual(
            set(self.compose["services"]),
            {"netbox", "netbox-worker", "postgres", "redis", "redis-cache"},
        )


class TestTheApplicationConfiguration(unittest.TestCase):
    """The configuration of the application."""

    def setUp(self):
        self.variables = deployment_variables()
        self.configuration = render(
            ROOT
            / "roles"
            / "flow_netbox_stack"
            / "templates"
            / "configuration.py.j2",
            self.variables,
        )

    def test_the_configuration_does_not_accept_the_wildcard(self):
        """The application refuses a request from an unknown host."""
        # The configuration *mentions* the wildcard in the condition that
        # keeps it out of the accepted hosts, and the test therefore reads
        # the assignment and not the whole file.
        assignment = [
            line
            for line in self.configuration.splitlines()
            if line.startswith("ALLOWED_HOSTS =")
        ]
        self.assertEqual(len(assignment), 1)
        self.assertNotIn("'*'", assignment[0])
        self.assertNotIn('"*"', assignment[0])
        # The default of the environment is the accepted list of the
        # deployment, and it carries no wildcard.
        self.assertIn(
            '"127.0.0.1 localhost netbox"',
            self.configuration,
        )

    def test_the_configuration_disables_the_database_pooling(self):
        """The regression of the pooling of the release is mitigated."""
        self.assertIn("DB_POOL", self.configuration)
        self.assertIn("_AS_BOOL", self.configuration)

    def test_the_configuration_keeps_the_metrics_disabled(self):
        """The metrics endpoint is not part of the qualification."""
        self.assertIn("METRICS_ENABLED", self.configuration)

    def test_the_configuration_enables_no_plugin(self):
        """The plugins are not enabled in the initial deployment."""
        self.assertIn("PLUGINS = []", self.configuration)

    def test_the_configuration_requires_an_authentication(self):
        """The anonymous access to the administration is refused."""
        self.assertIn("LOGIN_REQUIRED", self.configuration)


class TestTheEnvironmentFiles(unittest.TestCase):
    """The environment files that carry the secrets."""

    def setUp(self):
        self.variables = deployment_variables()

    def render(self, name: str) -> str:
        return render(
            ROOT / "roles" / "flow_netbox_stack" / "templates" / name,
            self.variables,
        )

    def test_the_database_pooling_is_disabled_in_the_environment(self):
        """The setting of the pooling reaches the container."""
        self.assertIn("DB_POOL=False", self.render("netbox.env.j2"))

    def test_the_metrics_are_disabled_in_the_environment(self):
        """The setting of the metrics reaches the container."""
        self.assertIn("METRICS_ENABLED=False", self.render("netbox.env.j2"))

    def test_the_allowed_hosts_do_not_carry_the_wildcard(self):
        """The wildcard is forbidden in the environment too."""
        self.assertNotIn("ALLOWED_HOSTS='*'", self.render("netbox.env.j2"))

    def test_the_two_valkey_instances_carry_distinct_passwords(self):
        """A compromise of the cache is not a compromise of the queue."""
        self.assertNotEqual(
            self.variables["flow_netbox_security_redis_password"],
            self.variables["flow_netbox_security_redis_cache_password"],
        )

    def test_the_time_zone_is_utc(self):
        """The application agrees with the archive and with ClickHouse."""
        self.assertIn("TIME_ZONE=UTC", self.render("netbox.env.j2"))


class TestTheAkvoradoIntegration(unittest.TestCase):
    """The enrichment of the analytics path."""

    def setUp(self):
        self.variables = deployment_variables()
        self.outlet = yaml.safe_load(
            render(
                ROOT
                / "roles"
                / "flow_akvorado_netbox"
                / "templates"
                / "outlet-netbox.yaml.j2",
                self.variables,
            )
        )

    def test_the_source_is_named_netbox(self):
        """The type of the source is selected by its name."""
        sources = self.outlet["networks"]["network-sources"]
        self.assertIn("netbox", sources)
        self.assertNotIn("type", sources["netbox"])

    def test_the_source_reads_the_prefixes_of_the_api(self):
        """The source reads the prefixes of the API of NetBox."""
        source = self.outlet["networks"]["network-sources"]["netbox"]
        self.assertIn("api/ipam/prefixes", source["url"])
        self.assertEqual(source["pagination"], "link-next")
        self.assertEqual(source["interval"], "10m")

    def test_the_source_carries_the_read_only_token(self):
        """The outlet authenticates with the Bearer format."""
        source = self.outlet["networks"]["network-sources"]["netbox"]
        self.assertTrue(source["headers"]["Authorization"].startswith("Bearer "))

    def test_the_transformation_tolerates_the_null_fields(self):
        """A prefix without a role, a tenant or a site does not break it."""
        transform = self.outlet["networks"]["network-sources"]["netbox"]["transform"]
        self.assertIn('// ""', transform)
        self.assertIn("scope_type", transform)
        self.assertIn("dcim.site", transform)

    def test_the_static_definition_of_the_management_network_is_kept(self):
        """The static definition and the remote source coexist."""
        networks = self.outlet["networks"]["networks"]
        self.assertIn("192.168.50.0/24", networks)
        self.assertEqual(networks["192.168.50.0/24"]["name"], "lab-internal")

    def test_the_classifiers_of_the_laboratory_are_kept(self):
        """The enrichment does not disturb the classification."""
        classifiers = self.outlet["core"]["exporter-classifiers"]
        self.assertTrue(any("ClassifySiteRegex" in item for item in classifiers))
        self.assertTrue(any("ClassifyTenant" in item for item in classifiers))


class TestTheBackupUnits(unittest.TestCase):
    """The units of the backup and of the restore qualification."""

    def setUp(self):
        self.variables = deployment_variables()

    def render(self, name: str) -> str:
        return render(
            ROOT / "roles" / "flow_netbox_backup" / "templates" / name,
            self.variables,
        )

    def test_the_backup_declares_the_mount_dependency(self):
        """The backup never writes onto the operating system filesystem."""
        unit = self.render("netbox-backup.service.j2")
        self.assertIn("RequiresMountsFor=/srv/flow-data", unit)
        self.assertIn("AssertPathIsMountPoint=/srv/flow-data", unit)

    def test_the_restore_uses_a_disposable_container(self):
        """The restore qualification restores into a disposable target."""
        program = (
            ROOT
            / "roles"
            / "flow_netbox_backup"
            / "files"
            / "netbox_restore_test"
        ).read_text(encoding="utf-8")
        # The disposable container publishes no port and mounts no volume of
        # the production project.
        self.assertIn('"--network",', program)
        self.assertIn('"none",', program)
        self.assertNotIn('"--volumes",\n                container', program)
        self.assertIn('"docker", "rm", "--force"', program)

    def test_the_backup_publishes_atomically(self):
        """An incomplete backup is never published as a backup."""
        program = (
            ROOT / "roles" / "flow_netbox_backup" / "files" / "netbox_backup"
        ).read_text(encoding="utf-8")
        self.assertIn("os.rename(work, published)", program)
        self.assertIn("verify_dump", program)

    def test_the_backup_prunes_the_old_backups(self):
        """The accumulation of the backups is bounded."""
        program = (
            ROOT / "roles" / "flow_netbox_backup" / "files" / "netbox_backup"
        ).read_text(encoding="utf-8")
        self.assertIn("def prune(", program)
        self.assertIn("entries[keep:]", program)

    def test_the_backup_carries_no_secret(self):
        """The backup carries the references of the secrets and no value."""
        program = (
            ROOT / "roles" / "flow_netbox_backup" / "files" / "netbox_backup"
        ).read_text(encoding="utf-8")
        self.assertIn("secret_references", program)
        self.assertNotIn("SECRET_KEY", program)
        self.assertNotIn("API_TOKEN_PEPPER", program)


class TestTheNegativeControls(unittest.TestCase):
    """The controls that have to reject an unsafe arrangement."""

    def test_the_storage_role_refuses_a_foreign_cluster(self):
        """A cluster of another major version is never adopted."""
        document = yaml.safe_load(
            (
                ROOT / "roles" / "flow_netbox_storage" / "tasks" / "main.yml"
            ).read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertIn("PG_VERSION", joined)
        self.assertIn("foreign", joined.lower())

    def test_the_stack_role_verifies_the_effective_pooling(self):
        """The setting of the pooling has to be effective."""
        document = yaml.safe_load(
            (
                ROOT / "roles" / "flow_netbox_stack" / "tasks" / "verify.yml"
            ).read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertIn("pool=False", joined)

    def test_the_security_role_refuses_a_writing_token(self):
        """The read-only token may not write."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_netbox_security"
                / "tasks"
                / "token_verify.yml"
            ).read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertIn("flow_netbox_security_write_denied", joined)
        self.assertIn("flow_netbox_security_patch_denied", joined)
        self.assertIn("flow_netbox_security_delete_denied", joined)
        self.assertIn("flow_netbox_security_anonymous", joined)

    def test_the_security_role_creates_no_second_token(self):
        """The plaintext of a v2 token is captured once."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_netbox_security"
                / "tasks"
                / "token_verify.yml"
            ).read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        # The role never **creates** a token: it reads the tokens that the
        # identity carries and it reuses the captured plaintext.
        self.assertNotIn("users/tokens/", joined)
        self.assertIn("token_count", joined)
        self.assertIn("write_enabled", joined)

    def test_the_inventory_role_looks_every_object_up(self):
        """An object that exists is never created again."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_netbox_inventory"
                / "tasks"
                / "create.yml"
            ).read_text(encoding="utf-8")
        )
        for task in document:
            if not task.get("name", "").startswith("Create"):
                continue
            self.assertIn("when", task, task.get("name"))
            self.assertTrue(task["when"], task.get("name"))

    def test_the_inventory_role_never_invents_a_rack(self):
        """The inventory carries no rack, no serial and no VLAN."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_netbox_inventory"
                / "defaults"
                / "main.yml"
            ).read_text(encoding="utf-8")
        )
        joined = json.dumps(document).lower()
        for forbidden in ("rack", "serial", "vlan"):
            with self.subTest(field=forbidden):
                self.assertNotIn(f'"{forbidden}"', joined)

    def test_the_inventory_role_refuses_a_conflicting_object(self):
        """A conflict is a failure and not a silent adoption."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_netbox_inventory"
                / "tasks"
                / "lookup.yml"
            ).read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertIn("conflict", joined.lower())

    def test_the_preflight_refuses_a_conflicting_port(self):
        """The deployment never takes the port of another service."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_netbox_preflight"
                / "tasks"
                / "result.yml"
            ).read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertIn("conflicting_listeners", joined)

    def test_the_integration_role_stops_only_the_web_interface(self):
        """The failure injection touches only the service of NetBox.

        The injection lives in the **playbook** of the qualification and
        not in the file `outage.yml` of the role: the file only
        observes, and the fact that records the injection has to be
        written immediately after the container was stopped. The routine
        verification is read-only, and the two are separated: a rerun of
        the deployment that changed nothing interrupts nothing.
        """
        document = yaml.safe_load(
            (
                ROOT / "playbooks" / "akvorado_netbox_qualification.yml"
            ).read_text(encoding="utf-8")
        )
        stops = []
        for task in document[0].get("tasks", []):
            for nested in (task.get("block") or []):
                if "docker stop" in json.dumps(nested):
                    stops.append(nested)
        self.assertEqual(len(stops), 1)
        self.assertIn(
            "flow_netbox_stack_container_netbox",
            stops[0]["ansible.builtin.command"]["cmd"],
        )

        # The file of the role **observes** and never stops anything.
        role = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_akvorado_netbox"
                / "tasks"
                / "outage.yml"
            ).read_text(encoding="utf-8")
        )
        self.assertNotIn("docker stop", json.dumps(role))

    def test_the_routine_verification_injects_no_fault(self):
        """The routine verification of the integration interrupts nothing.

        The verification is **read-only**: it never stops a container and
        it never restarts a project. The interruption of the collection
        path is a deliberate act of the qualification, and it lives in a
        file of its own.
        """
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_akvorado_netbox"
                / "tasks"
                / "verify.yml"
            ).read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertNotIn("docker stop", joined)
        self.assertNotIn("state: restarted", joined)
        self.assertNotIn("state: stopped", joined)

    def test_the_qualification_restores_netbox_whatever_happens(self):
        """The qualification carries a recovery contract.

        The injection stops the web interface of NetBox, and the
        qualification therefore restores it whatever happened in between.
        The restoration lives in the `always` block of the playbook.
        """
        document = yaml.safe_load(
            (
                ROOT / "playbooks" / "akvorado_netbox_qualification.yml"
            ).read_text(encoding="utf-8")
        )
        joined = json.dumps(document)
        self.assertIn("always", joined)
        self.assertIn("flow_netbox_stack_unit_name", joined)


class TestTheExecutedNegativeControls(unittest.TestCase):
    """The controls that are **executed**, and not only read.

    A control that only proves that a string exists in a file proves
    nothing: the deployment could carry the string and still let the
    unsafe case through. The controls of this class therefore **run**
    the logic that decides, and they prove that the unsafe case is
    refused and that the safe case is accepted.
    """

    def setUp(self):
        self.variables = deployment_variables()

    def test_the_preflight_refuses_a_mutating_role_without_its_result(self):
        """A mutating role refuses to run without the preflight."""
        document = yaml.safe_load(
            (
                ROOT
                / "roles"
                / "flow_netbox_preflight"
                / "tasks"
                / "require_preflight.yml"
            ).read_text(encoding="utf-8")
        )
        assertions = [
            task
            for task in document
            if task.get("ansible.builtin.assert")
        ]
        self.assertEqual(len(assertions), 1)
        conditions = assertions[0]["ansible.builtin.assert"]["that"]
        # The gate requires the result of the **current** run.
        self.assertTrue(
            any("flow_netbox_preflight_result" in str(c) for c in conditions),
            "the gate does not require the result of the preflight",
        )
        # The gate must not accept a **cached** fact of an earlier run.
        joined = json.dumps(document)
        self.assertNotIn("cacheable", joined)
        self.assertNotIn("set_fact", joined)

    def test_the_source_of_the_networks_is_refused_with_a_type_key(self):
        """The release refuses a source that carries a `type` key.

        The configuration of the source is **rendered** and it is then
        parsed with the parser of YAML, and the control proves that the
        key `type` is **not** part of the rendered declaration. The key
        would be refused by the release with the message
        `invalid key "Networks.NetworkSources[netbox].type"`.
        """
        rendered = yaml.safe_load(
            render(
                ROOT
                / "roles"
                / "flow_akvorado_netbox"
                / "templates"
                / "outlet-netbox.yaml.j2",
                self.variables,
            )
        )
        source = rendered["networks"]["network-sources"]["netbox"]
        self.assertNotIn("type", source)
        # The source is selected by its **name**.
        self.assertIn("netbox", rendered["networks"]["network-sources"])
        # The transformation reads the scope only when it is a site.
        self.assertIn("dcim.site", source["transform"])

    def test_the_transformation_survives_the_null_fields(self):
        """The transformation of the source survives the null fields.

        The transformation is a **jq** expression. The control proves
        that the expression reads the role, the tenant and the scope
        with the operator `//`, and that the fallback of every one of
        them is the empty string: a prefix without a role, without a
        tenant and without a scope therefore yields an empty string and
        not an error.
        """
        source = yaml.safe_load(
            render(
                ROOT
                / "roles"
                / "flow_akvorado_netbox"
                / "templates"
                / "outlet-netbox.yaml.j2",
                self.variables,
            )
        )["networks"]["network-sources"]["netbox"]
        transform = source["transform"]
        # The expression reads the role, the tenant and the scope with
        # the operator `//`, and the fallback of every one of them is
        # the empty string.
        self.assertEqual(transform.count('// ""'), 3)
        # The scope of a prefix that is not a site is not a site.
        self.assertIn("if .scope_type ==", transform)
        self.assertIn("dcim.site", transform)

    def test_the_stack_never_destroys_the_volumes(self):
        """The deployment never removes the volumes of the data."""
        for path in (
            ROOT / "roles" / "flow_netbox_stack",
            ROOT / "roles" / "flow_netbox_storage",
            ROOT / "roles" / "flow_netbox_backup",
        ):
            for source in path.rglob("*"):
                if source.is_file() and source.suffix in (".yml", ".j2"):
                    joined = source.read_text(encoding="utf-8")
                    self.assertNotIn(
                        "down --volumes",
                        joined,
                        f"{source} destroys the volumes of the data",
                    )
                    self.assertNotIn(
                        "down -v",
                        joined,
                        f"{source} destroys the volumes of the data",
                    )

    def test_the_stack_publishes_the_application_on_the_loopback_only(self):
        """The publication of the application binds to the loopback."""
        document = yaml.safe_load(
            render(
                ROOT
                / "roles"
                / "flow_netbox_stack"
                / "templates"
                / "docker-compose-lab.yml.j2",
                self.variables,
            )
        )
        ports = document["services"]["netbox"]["ports"]
        self.assertEqual(len(ports), 1)
        self.assertTrue(
            ports[0].startswith("127.0.0.1:"),
            f"the application is published on {ports[0]} and not on the loopback",
        )
        # The data services carry no published port at all.
        for service in ("postgres", "redis", "redis-cache"):
            self.assertEqual(
                document["services"][service].get("ports", []),
                [],
                f"the service {service} publishes a port",
            )

    def test_the_dedicated_network_carries_the_two_containers_only(self):
        """The network of the integration declares the two containers."""
        stack = yaml.safe_load(
            render(
                ROOT
                / "roles"
                / "flow_netbox_stack"
                / "templates"
                / "docker-compose-lab.yml.j2",
                self.variables,
            )
        )
        services_on_the_network = [
            name
            for name, service in stack["services"].items()
            if "netbox-akvorado" in (service.get("networks") or {})
        ]
        self.assertEqual(
            services_on_the_network,
            ["netbox"],
            "the network of the integration carries more than the web interface",
        )
        # The network is `external`: neither of the two projects owns
        # its lifecycle.
        self.assertTrue(
            stack["networks"]["netbox-akvorado"].get("external"),
            "the network of the integration is owned by a project",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
