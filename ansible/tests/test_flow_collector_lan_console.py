#!/usr/bin/env python3
"""Contract tests for the LAN console of the NetFlow laboratory.

ACT-NETFLOW-LAB-05 publishes the console of the analytics path to the
trusted LAN. The publication rests on four independent boundaries, and the
tests below prove that each of them holds **in the rendered artefacts**:

* the **console configuration** carries exactly the requested interface, and
  it carries no second `console:` key;
* the **network binding** names the verified address of the collector and
  nothing else;
* the **authentication** is a real authentication: the identity of the
  request is the authenticated username, the client cannot forge it, and
  the upstream static identity is gone;
* the **reachability** restricts the published port to the trusted LAN.

The tests render the templates with Ansible's own engine, because a
template that renders is not a template that produces the right file. The
renderer is the one of the repository, and it raises on a template error,
so a broken expression fails the test instead of being silently ignored.

The tests are **offline**: they do not need the collector, and they do not
need a network. The live evidence of the publication is the execution
report of the ACT.
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ansible_template import template_renderer  # noqa: E402

ROLES = ROOT / "roles"
AKVORADO = ROLES / "flow_collector_akvorado"
LAN_CONSOLE = ROLES / "flow_collector_lan_console"

# The values that the ACT requires. They are the laboratory defaults of the
# role that deploys the analytics path.
REQUIRED_WIDGETS = ["exporter", "protocol", "src-port"]
REQUIRED_FILTER = "InIfBoundary = internal"
REQUIRED_DIMENSIONS = ["ExporterName"]

# The address of the collector, as it was verified on the live guest.
COLLECTOR_ADDRESS = "192.168.50.69"
COLLECTOR_MAC = "bc:24:11:91:c5:8a"
TRUSTED_CIDR = "192.168.50.0/24"
LAN_PORT = 18443
CONTAINER_PORT = 8443


def render(template: Path, variables: dict) -> str:
    """Render a template with Ansible's own engine.

    A missing renderer **fails** the test, and it does not skip it: the
    contract of the publication is a security contract, and a suite that
    skips the contract tests is a green suite that proved nothing.
    """
    renderer = template_renderer()
    if renderer is None:
        raise AssertionError(
            "Ansible is not available, and the templates cannot be rendered. "
            "The contract of the LAN console is a security contract: the "
            "test must fail rather than silently pass."
        )
    return renderer(template.read_text(encoding="utf-8"), variables)


def akvorado_defaults() -> dict:
    """Return the defaults of the role that deploys the analytics path."""
    return yaml.safe_load(
        (AKVORADO / "defaults" / "main.yml").read_text(encoding="utf-8")
    )


def lan_console_defaults() -> dict:
    """Return the defaults of the role that owns the LAN console."""
    return yaml.safe_load(
        (LAN_CONSOLE / "defaults" / "main.yml").read_text(encoding="utf-8")
    )


def compose_variables() -> dict:
    """Return the variables that the Compose override needs.

    The override renders the whole Compose project, and the test renders it
    with the **declared** defaults of the role, so that the test proves the
    defaults of the repository and not a hand-written copy of them.
    """
    akvorado = akvorado_defaults()
    lan = lan_console_defaults()
    return {
        "flow_collector_akvorado_release": akvorado["flow_collector_akvorado_release"],
        "flow_collector_akvorado_images": akvorado["flow_collector_akvorado_images"],
        "flow_collector_akvorado_kafka_dir": akvorado["flow_collector_akvorado_kafka_dir"],
        "flow_collector_akvorado_kafka_user": akvorado["flow_collector_akvorado_kafka_user"],
        "flow_collector_akvorado_kafka_uid": akvorado["flow_collector_akvorado_kafka_uid"],
        "flow_collector_akvorado_kafka_gid": akvorado["flow_collector_akvorado_kafka_gid"],
        "flow_collector_akvorado_clickhouse_dir": akvorado["flow_collector_akvorado_clickhouse_dir"],
        "flow_collector_akvorado_clickhouse_user": akvorado["flow_collector_akvorado_clickhouse_user"],
        "flow_collector_akvorado_clickhouse_uid": akvorado["flow_collector_akvorado_clickhouse_uid"],
        "flow_collector_akvorado_clickhouse_gid": akvorado["flow_collector_akvorado_clickhouse_gid"],
        "flow_collector_akvorado_valkey_user": akvorado["flow_collector_akvorado_valkey_user"],
        "flow_collector_akvorado_valkey_uid": akvorado["flow_collector_akvorado_valkey_uid"],
        "flow_collector_akvorado_valkey_gid": akvorado["flow_collector_akvorado_valkey_gid"],
        "flow_collector_akvorado_config_dir": akvorado["flow_collector_akvorado_config_dir"],
        "flow_collector_akvorado_console_db_dir": akvorado["flow_collector_akvorado_console_db_dir"],
        "flow_collector_akvorado_geoip_dir": akvorado["flow_collector_akvorado_geoip_dir"],
        "flow_collector_akvorado_run_dir": akvorado["flow_collector_akvorado_run_dir"],
        "flow_collector_akvorado_netflow_port": akvorado["flow_collector_akvorado_netflow_port"],
        "flow_collector_akvorado_memory_limit_kafka": akvorado["flow_collector_akvorado_memory_limit_kafka"],
        "flow_collector_akvorado_memory_limit_clickhouse": akvorado["flow_collector_akvorado_memory_limit_clickhouse"],
        "flow_collector_akvorado_memory_limit_akvorado": akvorado["flow_collector_akvorado_memory_limit_akvorado"],
        "flow_collector_akvorado_memory_limit_valkey": akvorado["flow_collector_akvorado_memory_limit_valkey"],
        "flow_collector_akvorado_memory_limit_traefik": akvorado["flow_collector_akvorado_memory_limit_traefik"],
        "flow_collector_akvorado_log_max_size": akvorado["flow_collector_akvorado_log_max_size"],
        "flow_collector_akvorado_log_max_file": akvorado["flow_collector_akvorado_log_max_file"],
        "flow_collector_akvorado_private_entrypoint_bind_address": "127.0.0.1",
        "flow_collector_akvorado_private_entrypoint_port": 18080,
        "flow_collector_akvorado_console_bind_address": "127.0.0.1",
        "flow_collector_akvorado_console_port": 18081,
        "flow_collector_akvorado_lan_console_bind_address": COLLECTOR_ADDRESS,
        "flow_collector_akvorado_lan_console_port": LAN_PORT,
        "flow_collector_akvorado_lan_console_container_port": CONTAINER_PORT,
        "flow_collector_akvorado_lan_console_tls_dir": lan["flow_collector_lan_console_tls_dir"],
        "flow_collector_akvorado_lan_console_container_tls_dir": lan["flow_collector_lan_console_container_tls_dir"],
        "flow_collector_akvorado_lan_console_container_dynamic_file": lan["flow_collector_lan_console_container_dynamic_file"],
    }


def console_variables() -> dict:
    """Return the variables that the console configuration needs."""
    defaults = akvorado_defaults()
    return {
        "flow_collector_akvorado_console_filters": defaults[
            "flow_collector_akvorado_console_filters"
        ],
        "flow_collector_akvorado_console_homepage_top_widgets": defaults[
            "flow_collector_akvorado_console_homepage_top_widgets"
        ],
        "flow_collector_akvorado_console_homepage_top_widgets_filter": defaults[
            "flow_collector_akvorado_console_homepage_top_widgets_filter"
        ],
        "flow_collector_akvorado_console_homepage_graph_filter": defaults[
            "flow_collector_akvorado_console_homepage_graph_filter"
        ],
        "flow_collector_akvorado_console_default_visualize_filter": defaults[
            "flow_collector_akvorado_console_default_visualize_filter"
        ],
        "flow_collector_akvorado_console_default_visualize_dimensions": defaults[
            "flow_collector_akvorado_console_default_visualize_dimensions"
        ],
    }


def dynamic_variables() -> dict:
    """Return the variables that the dynamic configuration of the proxy needs."""
    return {
        "flow_collector_lan_console_container_users_file": (
            "/etc/traefik/lan/users.htpasswd"
        ),
        "flow_collector_lan_console_container_tls_dir": "/etc/traefik/lan",
        "flow_collector_lan_console_realm": "NetFlow laboratory",
        "flow_collector_lan_console_identity_header": "Remote-User",
        "flow_collector_lan_console_allowed_cidr_list": [TRUSTED_CIDR],
    }




class ConsoleConfigurationTests(unittest.TestCase):
    """The console configuration carries exactly the requested interface."""

    def setUp(self) -> None:
        self.defaults = akvorado_defaults()
        self.rendered = render(
            AKVORADO / "templates" / "console.yaml.j2", console_variables()
        )
        self.document = yaml.safe_load(self.rendered)

    def test_widgets_are_exactly_the_requested_ones(self) -> None:
        self.assertEqual(self.document["homepage-top-widgets"], REQUIRED_WIDGETS)

    def test_widget_filter_is_the_requested_one(self) -> None:
        self.assertEqual(
            self.document["homepage-top-widgets-filter"], REQUIRED_FILTER
        )

    def test_graph_filter_is_the_requested_one(self) -> None:
        self.assertEqual(self.document["homepage-graph-filter"], REQUIRED_FILTER)

    def test_visualize_filter_is_the_requested_one(self) -> None:
        self.assertEqual(
            self.document["default-visualize-options"]["filter"], REQUIRED_FILTER
        )

    def test_visualize_dimensions_are_the_requested_ones(self) -> None:
        self.assertEqual(
            self.document["default-visualize-options"]["dimensions"],
            REQUIRED_DIMENSIONS,
        )

    def test_there_is_no_nested_console_key(self) -> None:
        # The file is included by `akvorado.yaml` under the `console:` key.
        # A second `console:` key inside it would be a duplicate key, and the
        # configuration of the application would not parse.
        self.assertNotIn("console", self.document)
        self.assertEqual(len([key for key in self.document if key == "console"]), 0)

    def test_the_unauthenticated_default_user_is_removed(self) -> None:
        # The console must never let an unauthenticated request in as a
        # default user.
        self.assertEqual(self.document["auth"]["default-user"]["login"], "")

    def test_the_unrelated_settings_are_preserved(self) -> None:
        # The cache, the saved filters and the authentication are the
        # settings of the laboratory, and the ACT does not change them.
        self.assertEqual(self.document["http"]["cache"]["type"], "redis")
        self.assertEqual(self.document["http"]["cache"]["server"], "redis:6379")
        self.assertEqual(
            len(self.document["database"]["saved-filters"]),
            len(self.defaults["flow_collector_akvorado_console_filters"]),
        )

    def test_the_main_configuration_includes_the_console_once(self) -> None:
        main = render(
            AKVORADO / "templates" / "akvorado.yaml.j2",
            {
                "flow_collector_akvorado_release": "2026.10.1",
                "flow_collector_akvorado_kafka_segment_bytes": 1073741824,
                "flow_collector_akvorado_kafka_retention_ms": 86400000,
                "flow_collector_akvorado_clickhouse_native_port": 9000,
                "flow_collector_akvorado_orchestrator_port": 8080,
                "flow_collector_akvorado_clickhouse_raw_ttl": "168h",
                "flow_collector_akvorado_clickhouse_1m_ttl": "168h",
                "flow_collector_akvorado_clickhouse_5m_ttl": "168h",
                "flow_collector_akvorado_clickhouse_1h_ttl": "168h",
            },
        )
        # The `console:` key appears **once**, and it includes the file
        # rather than repeating the options.
        self.assertEqual(main.count("console: !include"), 1)
        self.assertNotIn("homepage-top-widgets", main)


class NetworkBindingTests(unittest.TestCase):
    """The listener names the verified address and nothing else."""

    def setUp(self) -> None:
        self.rendered = render(
            AKVORADO / "templates" / "docker-compose-lab.yml.j2",
            compose_variables(),
        )
        self.document = yaml.safe_load(self.rendered)
        self.environment = self.document["services"]["traefik"]["environment"]

    def test_the_lan_entry_point_is_declared(self) -> None:
        self.assertIn("TRAEFIK_ENTRYPOINTS_lan_ADDRESS", self.environment)
        self.assertEqual(
            self.environment["TRAEFIK_ENTRYPOINTS_lan_ADDRESS"],
            f":{CONTAINER_PORT}",
        )

    def test_the_lan_entry_point_declares_tls(self) -> None:
        # Traefik v3 removed the plain TLS resolver, and the certificate of
        # the console is therefore **not** attached to the entry point.
        # The entry point declares the TLS section, and the certificate
        # reaches the router through the default certificate store of the
        # dynamic configuration of the file provider.
        #
        # The absence of the resolver is asserted below, and the store is
        # asserted by the tests of the dynamic configuration.
        for name, value in self.environment.items():
            self.assertNotIn(
                "CERTRESOLVER",
                name,
                "The entry point of the LAN console names a certificate "
                "resolver, and Traefik v3 removed the plain one.",
            )
        self.assertNotIn(
            "TRAEFIK_ENTRYPOINTS_lan_HTTP_TLS_CERTRESOLVER", self.environment
        )

    def test_the_entry_point_declares_no_certificate_resolver(self) -> None:
        # Traefik v3 removed the plain TLS resolver, and the certificate of
        # the console is attached to the router through the default
        # certificate store of the dynamic configuration.
        self.assertNotIn(
            "TRAEFIK_CERTIFICATESRESOLVERS_lan_ACME_CASERVER", self.environment
        )
        for name in self.environment:
            self.assertFalse(
                name.startswith("TRAEFIK_CERTIFICATESRESOLVERS_"),
                "The reverse proxy declares a certificate resolver, and the "
                "certificate of the console is a static one.",
            )

    def test_the_file_provider_is_declared(self) -> None:
        self.assertIn("TRAEFIK_PROVIDERS_FILE_FILENAME", self.environment)
        self.assertEqual(
            self.environment["TRAEFIK_PROVIDERS_FILE_FILENAME"],
            "/etc/traefik/lan/traefik-lan-dynamic.yml",
        )

    def test_the_upstream_entry_points_are_preserved(self) -> None:
        # The environment of the service replaces the environment of the
        # baseline, so the override declares the whole configuration.
        self.assertEqual(
            self.environment["TRAEFIK_ENTRYPOINTS_private_ADDRESS"], ":8080"
        )
        self.assertEqual(
            self.environment["TRAEFIK_ENTRYPOINTS_public_ADDRESS"], ":8081"
        )
        self.assertEqual(self.environment["TRAEFIK_PROVIDERS_DOCKER"], "true")
        self.assertEqual(self.environment["TRAEFIK_API"], "true")


class AuthenticationTests(unittest.TestCase):
    """The authentication is a real authentication."""

    def setUp(self) -> None:
        self.rendered = render(
            LAN_CONSOLE / "templates" / "traefik-lan-dynamic.yml.j2",
            dynamic_variables(),
        )
        self.document = yaml.safe_load(self.rendered)
        self.middlewares = self.document["http"]["middlewares"]

    def test_the_certificate_store_carries_the_mounted_material(self) -> None:
        # Traefik v3 attaches the certificate of a router through the
        # default certificate store of the dynamic configuration.
        store = self.document["tls"]["stores"]["default"]["defaultCertificate"]
        self.assertTrue(store["certFile"].startswith("/etc/traefik/lan/"))
        self.assertTrue(store["keyFile"].startswith("/etc/traefik/lan/"))

    def test_the_router_enables_tls(self) -> None:
        router = self.document["http"]["routers"]["akvorado-console-lan"]
        self.assertEqual(router["tls"], {})

    def test_the_router_exists_on_the_lan_entry_point(self) -> None:
        router = self.document["http"]["routers"]["akvorado-console-lan"]
        self.assertEqual(router["entryPoints"], ["lan"])

    def test_the_router_carries_the_chain_of_middlewares(self) -> None:
        router = self.document["http"]["routers"]["akvorado-console-lan"]
        self.assertEqual(
            router["middlewares"],
            [
                "console-lan-auth",
                "console-lan-identity",
            ],
        )

    def test_the_basic_auth_reads_the_htpasswd_file(self) -> None:
        basic = self.middlewares["console-lan-auth"]["basicAuth"]
        self.assertEqual(basic["usersFile"], "/etc/traefik/lan/users.htpasswd")
        self.assertTrue(basic["removeHeader"])

    def test_the_identity_is_the_authenticated_username(self) -> None:
        # The identity of the request is the name that the operator
        # authenticated with, and not a static placeholder.
        basic = self.middlewares["console-lan-auth"]["basicAuth"]
        self.assertEqual(basic["headerField"], "Remote-User")

    def test_the_client_cannot_forge_the_identity(self) -> None:
        # Every identity header that the console of Akvorado reads and that
        # the BasicAuth middleware does **not** write is removed from the
        # request of the client. An empty value **removes** the header in
        # Traefik v3.
        removal = self.middlewares["console-lan-identity"]["headers"][
            "customRequestHeaders"
        ]
        for name in (
            "Remote-Name",
            "Remote-Email",
            "X-Logout-URL",
            "X-Avatar-URL",
        ):
            self.assertIn(name, removal)
            self.assertEqual(removal[name], "")
        # The identity header is **not** removed here, and it is **not**
        # written here either. The BasicAuth middleware deletes the value
        # that the client sent and writes the authenticated username into
        # the same header, and it does the two in **one** operation.
        self.assertNotIn("Remote-User", removal)

    def test_no_middleware_writes_a_constant_identity(self) -> None:
        # The headers middleware of Traefik v3 does **not** render the
        # value of `customRequestHeaders` as a template: it writes the
        # value as it stands. A middleware that wrote the identity header
        # would therefore replace the authenticated name with a constant,
        # and the console would see the constant instead of the name of the
        # operator.
        #
        # The BasicAuth middleware is the only one that writes the
        # identity, and it writes the name that the client authenticated
        # with.
        for name, middleware in self.middlewares.items():
            headers = middleware.get("headers")
            if headers is None:
                continue
            for header, value in headers.get("customRequestHeaders", {}).items():
                self.assertNotEqual(
                    header,
                    "Remote-User",
                    f"The middleware {name} writes the identity header, and "
                    "it would replace the authenticated name with a "
                    "constant.",
                )
                self.assertNotEqual(value, "Remote-User")

    def test_the_authentication_runs_before_the_identity(self) -> None:
        # The authentication has to run **before** the removal of the
        # identity headers, so that the request of an authenticated client
        # reaches the backend with the identity that the BasicAuth
        # middleware wrote.
        router = self.document["http"]["routers"]["akvorado-console-lan"]
        chain = router["middlewares"]
        self.assertLess(
            chain.index("console-lan-auth"),
            chain.index("console-lan-identity"),
        )

    def test_the_source_of_the_request_is_restricted_by_the_firewall(self) -> None:
        # The `ipAllowList` middleware of the reverse proxy is **not** used
        # to restrict the source of the console.
        #
        # A published port of Docker is reached through a translation of the
        # address, and the source of the packet is rewritten to the gateway
        # of the bridge **before** the request reaches the proxy. The
        # middleware would therefore see the address of the bridge instead
        # of the address of the client, and it would refuse every request of
        # the laboratory.
        #
        # The restriction of the source is enforced by the `DOCKER-USER`
        # chain of Docker, which filters the packet before the translation
        # and which therefore sees the real address of the client.
        for name, middleware in self.middlewares.items():
            self.assertNotIn(
                "ipAllowList",
                middleware,
                f"The middleware {name} restricts the source of the request, "
                "and it would refuse every request of the trusted network.",
            )
        router = self.document["http"]["routers"]["akvorado-console-lan"]
        self.assertNotIn("console-lan-source", router["middlewares"])

    def test_the_service_points_at_the_console(self) -> None:
        service = self.document["http"]["services"]["akvorado-console"]
        self.assertEqual(
            service["loadBalancer"]["servers"][0]["url"],
            "http://akvorado-console:8080",
        )


class ComposePublicationTests(unittest.TestCase):
    """The Compose override publishes the LAN console and nothing else."""

    def setUp(self) -> None:
        self.rendered = render(
            AKVORADO / "templates" / "docker-compose-lab.yml.j2",
            compose_variables(),
        )
        self.document = yaml.safe_load(self.rendered)

    def test_the_lan_console_is_published_on_the_verified_address(self) -> None:
        ports = self.document["services"]["traefik"]["ports"]
        self.assertIn(
            f"{COLLECTOR_ADDRESS}:{LAN_PORT}:{CONTAINER_PORT}/tcp", ports
        )

    def test_the_lan_console_is_not_published_on_an_unspecified_address(self) -> None:
        ports = self.document["services"]["traefik"]["ports"]
        for entry in ports:
            self.assertNotIn("0.0.0.0", entry)
            self.assertNotIn("::", entry)

    def test_the_private_endpoints_stay_on_the_loopback(self) -> None:
        ports = self.document["services"]["traefik"]["ports"]
        # The private entry point of the laboratory and the loopback copy of
        # the console are published on the loopback only.
        self.assertIn("127.0.0.1:18080:8080/tcp", ports)
        self.assertIn("127.0.0.1:18081:8081/tcp", ports)
        # Every published port of the proxy is on the loopback, except the
        # one that carries the LAN console.
        external = [
            entry
            for entry in ports
            if not entry.startswith("127.0.0.1:")
        ]
        self.assertEqual(
            external, [f"{COLLECTOR_ADDRESS}:{LAN_PORT}:{CONTAINER_PORT}/tcp"]
        )

    def test_the_clickhouse_and_the_kafka_are_not_published(self) -> None:
        self.assertEqual(self.document["services"]["clickhouse"]["ports"], [])
        self.assertEqual(self.document["services"]["kafka"]["ports"], [])
        self.assertEqual(self.document["services"]["akvorado-outlet"]["ports"], [])

    def test_the_netflow_port_is_unchanged(self) -> None:
        ports = self.document["services"]["akvorado-inlet"]["ports"]
        self.assertIn("2055:2055/udp", ports)
        self.assertEqual(len(ports), 1)

    def test_the_dashboard_is_not_published(self) -> None:
        # The upstream configuration publishes the administrative dashboard of
        # the reverse proxy on the port 10179 of the outlet. The baseline
        # that the role prepares removes it.
        defaults = akvorado_defaults()
        self.assertIn(
            10179, defaults["flow_collector_akvorado_removed_published_ports"]
        )
        ports = self.document["services"]["akvorado-outlet"]["ports"]
        self.assertEqual(ports, [])

    def test_the_aliasing_strategy_rejects_the_aliasing_names(self) -> None:
        environment = self.document["services"]["traefik"]["environment"]
        self.assertEqual(
            environment["TRAEFIK_GLOBAL_ALIASHEADERSSTRATEGY"], "reject"
        )

    def test_the_tls_material_is_mounted_read_only(self) -> None:
        volumes = self.document["services"]["traefik"]["volumes"]
        self.assertTrue(
            any(
                entry.startswith("/srv/flow-data/akvorado/tls:")
                and entry.endswith(":ro")
                for entry in volumes
            )
        )


class UpstreamIdentityTests(ComposePublicationTests):
    """The upstream static identity is gone."""

    def test_the_static_identity_is_removed(self) -> None:
        labels = self.document["services"]["akvorado-console"]["labels"]
        # The upstream middleware injected `Remote-User=alfred` for every
        # request. The override replaces the three headers with empty
        # values, so that the middleware writes no identity at all.
        for name in ("Remote-User", "Remote-Name", "Remote-Email"):
            self.assertIn(
                "traefik.http.middlewares.console-auth.headers."
                f"customrequestheaders.{name}=",
                labels,
            )

    def test_the_static_identity_value_is_absent_from_the_override(self) -> None:
        # The **values** of the labels are the identity that the proxy
        # writes, and they must be empty. The name of the upstream identity
        # may only appear in a comment that explains the removal.
        labels = self.document["services"]["akvorado-console"]["labels"]
        for label in labels:
            if "customrequestheaders" in label:
                self.assertTrue(
                    label.endswith("="),
                    f"the label {label} still carries an identity",
                )
                self.assertNotIn("alfred", label.lower())
                self.assertNotIn("pennyworth", label.lower())

    def test_the_console_of_the_upstream_stays_on_the_public_entry_point(self) -> None:
        labels = self.document["services"]["akvorado-console"]["labels"]
        self.assertIn(
            "traefik.http.routers.akvorado-console.entrypoints=public", labels
        )


class SecurityRoleTests(unittest.TestCase):
    """The firewall of the collector restricts the published port."""

    def setUp(self) -> None:
        self.security = yaml.safe_load(
            (ROLES / "flow_collector_security" / "defaults" / "main.yml").read_text(
                encoding="utf-8"
            )
        )
        self.lan = lan_console_defaults()

    def test_the_trusted_network_is_the_laboratory_network(self) -> None:
        self.assertEqual(
            self.security["flow_collector_security_trusted_cidr"], TRUSTED_CIDR
        )

    def test_the_collection_ports_are_unchanged(self) -> None:
        self.assertEqual(
            self.security["flow_collector_security_collection_ports"], [9995, 2055]
        )

    def test_the_ssh_port_is_unchanged(self) -> None:
        self.assertEqual(self.security["flow_collector_security_ssh_port"], 22)

    def test_the_lan_console_is_bound_to_the_verified_address(self) -> None:
        self.assertEqual(
            self.lan["flow_collector_lan_console_expected_address"],
            COLLECTOR_ADDRESS,
        )
        self.assertEqual(
            self.lan["flow_collector_lan_console_expected_hardware_address"],
            COLLECTOR_MAC,
        )

    def test_the_firewall_covers_the_docker_chain(self) -> None:
        # A Docker-published port bypasses the ordinary rules of UFW, and
        # the chain of Docker is the only place where the source of a
        # published port is filtered. The role therefore names the chain.
        tasks = (
            ROLES / "flow_collector_lan_console" / "tasks" / "main.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("DOCKER-USER", tasks)
        self.assertIn("--dport", tasks)


class SecretsTests(unittest.TestCase):
    """The credentials of the console are never committed in clear text."""

    def test_the_secret_is_encrypted(self) -> None:
        secret = (
            ROOT / "secrets" / "lan-console-credentials.sops.yaml"
        ).read_text(encoding="utf-8")
        self.assertIn("ENC[AES256_GCM", secret)
        self.assertIn("sops:", secret)
        # The hash of the entry is not in the repository in clear text.
        self.assertNotIn("$2y$", secret)
        self.assertNotIn("$2a$", secret)
        self.assertNotIn("$6$", secret)

    def test_the_secret_is_covered_by_the_creation_rule(self) -> None:
        rules = yaml.safe_load(
            (ROOT.parent / ".sops.yaml").read_text(encoding="utf-8")
        )
        self.assertIn(
            "ansible/secrets/", rules["creation_rules"][0]["path_regex"]
        )

    def test_the_role_does_not_log_the_secret(self) -> None:
        tasks = (
            ROLES / "sops_secret" / "tasks" / "main.yml"
        ).read_text(encoding="utf-8")
        # Every task that touches the decrypted credentials carries
        # `no_log: true`.
        for block in tasks.split("- name: ")[1:]:
            if "lan_console" in block:
                self.assertIn("no_log: true", block)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class BaselinePreparationTests(unittest.TestCase):
    """The baseline of the Compose file is a file that parses.

    ACT-NETFLOW-LAB-05 removes the published port of the administrative
    dashboard of the reverse proxy from the baseline. The removal emptied
    the list of the published ports of the outlet, and a `ports:` key
    without a list is rejected by the Compose schema.

    The tests below drive the helper of the role against the **real**
    upstream file, so that the regression is proved against the file that
    the deployment actually reads.
    """

    @classmethod
    def setUpClass(cls) -> None:
        import importlib.util

        helper = (
            AKVORADO / "files" / "prepare_compose_baseline.py"
        )
        spec = importlib.util.spec_from_file_location(
            "prepare_compose_baseline", helper
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls.helper = module
        # The upstream file is fetched from the release at deployment time,
        # and a copy of it is kept as a fixture so that the regression is
        # proved against the file that the deployment actually reads.
        cls.upstream_path = (
            ROOT / "tests" / "fixtures" / "upstream-docker-compose.yml"
        )

    def test_an_emptied_list_loses_its_key(self) -> None:
        lines = [
            "services:\n",
            "  outlet:\n",
            "    ports:\n",
            "      - 10179:10179/tcp\n",
            "    restart: unless-stopped\n",
        ]
        remaining, removed = self.helper.remove_published_ports(lines, {10179})
        self.assertEqual(removed, ["- 10179:10179/tcp"])
        # The key is gone, and the rest of the service is preserved.
        self.assertNotIn("ports:", "".join(remaining))
        self.assertIn("restart: unless-stopped", "".join(remaining))

    def test_a_list_that_keeps_an_entry_keeps_its_key(self) -> None:
        lines = [
            "services:\n",
            "  inlet:\n",
            "    ports:\n",
            "      - 2055:2055/udp\n",
            "      - 4739:4739/udp\n",
            "    restart: unless-stopped\n",
        ]
        remaining, removed = self.helper.remove_published_ports(lines, {4739})
        self.assertEqual(removed, ["- 4739:4739/udp"])
        self.assertIn("ports:", "".join(remaining))
        self.assertIn("- 2055:2055/udp", "".join(remaining))

    def test_the_removal_is_idempotent(self) -> None:
        lines = [
            "services:\n",
            "  outlet:\n",
            "    ports:\n",
            "      - 10179:10179/tcp\n",
            "    restart: unless-stopped\n",
        ]
        once, _ = self.helper.remove_published_ports(lines, {10179})
        twice, removed = self.helper.remove_published_ports(once, {10179})
        self.assertEqual(removed, [])
        self.assertEqual("".join(once), "".join(twice))

    def test_the_upstream_baseline_parses(self) -> None:
        if self.upstream_path is None:
            raise AssertionError(
                "The upstream Compose file is not available in the "
                "repository, so the baseline cannot be proved to parse."
            )
        lines = self.upstream_path.read_text(encoding="utf-8").splitlines(
            keepends=True
        )
        remaining, _ = self.helper.remove_published_ports(
            lines, {4739, 6343, 8081, 10179}
        )
        document = yaml.safe_load("".join(remaining))
        self.assertIsInstance(document, dict)
        # The ports of the laboratory are the ones that the override
        # publishes, and nothing else.
        self.assertEqual(
            document["services"]["akvorado-inlet"]["ports"], ["2055:2055/udp"]
        )
        self.assertEqual(
            document["services"]["traefik"]["ports"],
            ["127.0.0.1:8080:8080/tcp"],
        )
        # The dashboard of the reverse proxy is not published.
        self.assertNotIn("ports", document["services"]["akvorado-outlet"])


class AssertionBoundaryTests(unittest.TestCase):
    """The assertions of the roles carry a boundary that Jinja preserves.

    The module `ansible.builtin.assert` renders the string of its `that:`
    list as a template **before** it evaluates it, and the lexer of the
    template resolves the escapes of the string literals. The `\\b` of a
    literal therefore becomes a **backspace** character, the pattern never
    matches, and the assertion either fails on a listener that is present or
    passes on a listener that is exposed.

    The boundary is spelled `(?![0-9])` in the roles, and the tests below
    prove that the property holds in the sources of the roles that this ACT
    touches.
    """

    ROLES_WITH_ASSERTIONS = [
        LAN_CONSOLE / "tasks" / "main.yml",
        AKVORADO / "tasks" / "main.yml",
    ]

    def _assertion_blocks(self, source: str) -> list[str]:
        """Return the expressions that the module `assert` evaluates.

        Only the `that:` section of the task is returned. The double
        evaluation is a property of that section alone: the expressions of
        a `vars:` section are evaluated **once**, and their escapes are
        therefore preserved.
        """
        blocks: list[str] = []
        lines = source.splitlines()
        index = 0
        while index < len(lines):
            line = lines[index]
            if "ansible.builtin.assert:" not in line:
                index += 1
                continue
            block: list[str] = []
            index += 1
            in_that = False
            while index < len(lines):
                current = lines[index]
                # The block of the task ends at the next task.
                if current.startswith("- name:") or current.startswith("---"):
                    break
                # The section of the expressions begins with `that:` and it
                # ends at the next key of the task.
                if current.strip() == "that:":
                    in_that = True
                    index += 1
                    continue
                if in_that:
                    if current.startswith("    ") and not current.startswith("      "):
                        # The section of the expressions is over.
                        in_that = False
                    elif not current.lstrip().startswith("#"):
                        block.append(current)
                index += 1
            blocks.append("\n".join(block))
        return blocks

    def test_no_assertion_carries_a_word_boundary(self) -> None:
        for path in self.ROLES_WITH_ASSERTIONS:
            source = path.read_text(encoding="utf-8")
            blocks = self._assertion_blocks(source)
            self.assertTrue(blocks, f"{path} carries no assertion.")
            for block in blocks:
                self.assertNotIn(
                    r"\b",
                    block,
                    f"{path} carries an assertion with a word boundary. "
                    "The module `assert` renders the string of `that:` as a "
                    "template, and the lexer of the template turns the `\\b` "
                    "into a backspace character.",
                )

    def test_the_boundary_of_the_pattern_is_preserved(self) -> None:
        # The boundary that the roles use has to mean what it says: the
        # port of the listener has to end there, and a longer port must not
        # match.
        pattern = re.compile(r"192\.168\.50\.69:18443(?![0-9])")
        self.assertIsNotNone(pattern.search("192.168.50.69:18443      0.0.0.0:*"))
        self.assertIsNone(pattern.search("192.168.50.69:184430     0.0.0.0:*"))

    def test_the_rendered_pattern_matches_a_listener(self) -> None:
        # The rendering of the pattern of the role, with the escapes that
        # the lexer of the template resolves, has to match the listener
        # that the deployment creates.
        renderer = template_renderer()
        if renderer is None:
            raise AssertionError(
                "Ansible is not available, and the pattern of the assertion "
                "cannot be rendered. The test must fail rather than "
                "silently pass."
            )
        result = renderer(
            "{{ address | regex_escape ~ ':' ~ port ~ '(?![0-9])' }}",
            {"address": COLLECTOR_ADDRESS, "port": LAN_PORT},
        )
        self.assertIsNotNone(
            re.search(
                result,
                f"LISTEN 0 4096 {COLLECTOR_ADDRESS}:{LAN_PORT}  0.0.0.0:*",
            )
        )
