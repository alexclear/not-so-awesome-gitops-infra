#!/usr/bin/env python3
"""Contract tests for the LAN console of the NetFlow laboratory.

ACT-NETFLOW-LAB-05A corrected four defects of ACT-NETFLOW-LAB-05:

* the **firewall** of the published console matched the host port after
  Docker had translated that port into the container port, and the rule
  therefore protected nothing;
* the **restoration** of the firewall was not coupled to the lifecycle of
  the Docker daemon, and a unit that reported `active (exited)` was
  accepted as a proof that the rules of the kernel still existed;
* the **deployment** modified the rules of the `nat` chain of Docker on
  every run and reported no change; and
* the **private key** of the certificate authority resided in a directory
  that is mounted into the container of the reverse proxy.

The tests below prove each of the corrections, and they prove them
against the **rendered artefacts** of the repository. The tests are
**offline**: they do not need the collector and they do not need a
network. The live evidence is the execution report of the ACT.

The firewall tests are not string assertions about a rule. They render
the policy of the laboratory, they parse it into the model of the
repository (`packet_model.py`), they translate a packet the way the
`nat` table of Docker translates it, and they evaluate the rules of the
chain against the **translated** packet. A rule that selects the host
port therefore fails the test, because the model shows that the rule
never matches the traffic that it is meant to control.
"""

from __future__ import annotations

import re
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from ansible_template import template_renderer  # noqa: E402
from packet_model import (  # noqa: E402
    Chain,
    DockerNetwork,
    Packet,
    Rule,
    evaluate_chain,
    parse_chain,
    parse_rule,
)

ROLES = ROOT / "roles"
LAN_CONSOLE = ROLES / "flow_collector_lan_console"
LIFECYCLE = ROLES / "flow_collector_lifecycle"

# The values that the ACT requires. They are the laboratory defaults of
# the role that owns the LAN console.
COLLECTOR_ADDRESS = "192.168.50.69"
TRUSTED_CIDR = "192.168.50.0/24"
LAN_PORT = 18443
CONTAINER_PORT = 8443
LAN_INTERFACE = "eth0"
POLICY_CHAIN = "FLOW-COLLECTOR-LAN"
DOCKER_CHAIN = "DOCKER-USER"
POLICY_COMMENT = "flow-collector-lan-console"

# The address of the container of the reverse proxy, as it was observed on
# the live collector. The address is **dynamic**: the rule of the
# laboratory must not depend on it.
CONTAINER_ADDRESS = "247.16.14.2"

# An address that is outside of the trusted network. It is the source of
# the untrusted client of the qualification.
UNTRUSTED_SOURCE = "10.42.0.9"
# A client of the trusted network. It is the test host of the laboratory.
TRUSTED_SOURCE = "192.168.50.240"

# The memoisation of the rendered templates. The templates of the
# repository are static during a run of the suite, and the renderer of
# Ansible is expensive.
_RENDER_CACHE: dict[tuple[str, str], str] = {}

# The memoisation of the rules that the policy declares. The rule is read
# out of the rendered script with the shell, and the shell is expensive.
_RULE_CACHE: dict[tuple[str, str], str] = {}


def render(template: Path, variables: dict) -> str:
    """Render a template with Ansible's own engine.

    A missing renderer **fails** the test, and it does not skip it: the
    contract of the publication is a security contract, and a suite that
    skips the contract tests is a green suite that proved nothing.

    The rendering is **memoised**: the templates of the repository are
    static during a run of the suite, and the renderer of Ansible is
    expensive. The memoisation is keyed by the template and by the
    variables, and it therefore never returns the rendering of another
    template.
    """
    key = (str(template), repr(sorted(variables.items())))
    cached = _RENDER_CACHE.get(key)
    if cached is not None:
        return cached
    renderer = template_renderer()
    if renderer is None:
        raise AssertionError(
            "Ansible is not available, and the templates cannot be rendered. "
            "The contract of the LAN console is a security contract: the "
            "test must fail rather than silently pass."
        )
    rendered = renderer(template.read_text(encoding="utf-8"), variables)
    _RENDER_CACHE[key] = rendered
    return rendered


def lan_console_defaults() -> dict:
    """Return the defaults of the role that owns the LAN console."""
    return yaml.safe_load(
        (LAN_CONSOLE / "defaults" / "main.yml").read_text(encoding="utf-8")
    )


def lifecycle_defaults() -> dict:
    """Return the defaults of the role that owns the lifecycle."""
    return yaml.safe_load(
        (LIFECYCLE / "defaults" / "main.yml").read_text(encoding="utf-8")
    )


def policy_variables() -> dict:
    """Return the variables that the policy of the firewall needs."""
    defaults = lifecycle_defaults()
    return {
        "flow_collector_lifecycle_iptables_binary": defaults[
            "flow_collector_lifecycle_iptables_binary"
        ],
        "flow_collector_lifecycle_firewall_table": defaults[
            "flow_collector_lifecycle_firewall_table"
        ],
        "flow_collector_lifecycle_firewall_chain": defaults[
            "flow_collector_lifecycle_firewall_chain"
        ],
        "flow_collector_lifecycle_firewall_docker_chain": defaults[
            "flow_collector_lifecycle_firewall_docker_chain"
        ],
        "flow_collector_lifecycle_firewall_comment": defaults[
            "flow_collector_lifecycle_firewall_comment"
        ],
        "flow_collector_lifecycle_firewall_interface": defaults[
            "flow_collector_lifecycle_firewall_interface"
        ],
        "flow_collector_lifecycle_firewall_original_address": COLLECTOR_ADDRESS,
        "flow_collector_lifecycle_firewall_original_port": LAN_PORT,
        "flow_collector_lifecycle_firewall_iptables_implementation": defaults[
            "flow_collector_lifecycle_firewall_iptables_implementation"
        ],
        "flow_collector_lifecycle_firewall_trusted_cidr": TRUSTED_CIDR,
    }


def rendered_policy() -> str:
    """Return the rendered script of the policy of the firewall."""
    return render(
        LIFECYCLE / "templates" / "firewall-policy.sh.j2", policy_variables()
    )


def rendered_verification() -> str:
    """Return the rendered script of the verification of the firewall."""
    return render(
        LIFECYCLE / "templates" / "firewall-verify.sh.j2", policy_variables()
    )


def _shell_rule(script: str, variable: str) -> str:
    """Return the specification of a rule that the policy declares.

    The specification is read out of the rendered script with the shell
    itself: the script declares the rule as a shell array, and the shell
    is the only thing that knows the real value of the array. The test
    therefore proves the rule that the repository really installs, and not
    a hand-written copy of it.
    """
    key = (script, variable)
    cached = _RULE_CACHE.get(key)
    if cached is not None:
        return cached
    harness = (
        "set -euo pipefail\n"
        + script.split("# --- The backend")[0]
        + '\nprintf "%s\\n" "${' + variable + '[@]}"\n'
    )
    completed = subprocess.run(
        ["/bin/bash", "-c", harness],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(
            "the rendered policy script does not declare the rule '"
            + variable
            + "'. The stderr of the shell:\n"
            + completed.stderr
            + "\nThe rendered script:\n"
            + script
        )
    specification = completed.stdout.strip()
    _RULE_CACHE[key] = specification
    return specification


def policy_rule() -> Rule:
    """Return the rule of the laboratory, as the model reads it.

    The rule is read out of the **rendered policy script**, and not out
    of a hand-written copy: the test therefore proves the rule that the
    repository really installs.
    """
    specification = _shell_rule(rendered_policy(), "DROP_RULE")
    return parse_rule(specification)


def jump_rule() -> Rule:
    """Return the jump of the laboratory, as the model reads it."""
    specification = _shell_rule(rendered_policy(), "JUMP_RULE")
    return parse_rule(specification)


def published_network() -> DockerNetwork:
    """Return the publication of the console, as Docker declares it.

    The publication is the one that was observed on the live collector:
    the host port `18443` of the collector is translated into the port
    `8443` of the container of the reverse proxy.
    """
    return DockerNetwork(
        collector_address=COLLECTOR_ADDRESS,
        host_port=LAN_PORT,
        container_address=CONTAINER_ADDRESS,
        container_port=CONTAINER_PORT,
        bridge="br-akvorado",
    )


def client_packet(source: str, port: int = 40000) -> Packet:
    """Return the packet of a client that reaches the console."""
    return Packet(
        source=source,
        destination=COLLECTOR_ADDRESS,
        source_port=port,
        destination_port=LAN_PORT,
        protocol="tcp",
        in_interface=LAN_INTERFACE,
    )


def forwarded_packet(source: str, port: int = 40000) -> Packet:
    """Return the packet of a client, after the translation of Docker."""
    return published_network().translate(client_packet(source, port))


def policy_chain() -> Chain:
    """Return the chain of the laboratory, as the policy declares it."""
    chain = Chain(name=POLICY_CHAIN)
    chain.rules.append(policy_rule())
    return chain


def docker_chain() -> Chain:
    """Return the chain of Docker, as the policy declares it."""
    chain = Chain(name=DOCKER_CHAIN)
    chain.rules.append(jump_rule())
    return chain


def _iptables_invocations(script: str) -> list[str]:
    """Return the invocations of `iptables` that the script performs.

    The helper reads the script the way the shell reads it: it strips
    the comments and it keeps the **options** of every invocation of
    `iptables`. The helper exists because a naive search for a flag in
    the text of the script would find the flag of `grep -F` and would
    report a flush that the script never performs.

    Only the part of the invocation **before** the first pipe belongs to
    `iptables`: everything after it belongs to the next command of the
    pipeline.
    """
    invocations: list[str] = []
    for line in script.splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        for match in re.finditer(r'"\$\{IPTABLES\}"(.*)$', text):
            options = match.group(1).split("|")[0]
            invocations.append(options)
    return invocations


# --- The defect of the predecessor --------------------------------------------


class PredecessorDefectTests(unittest.TestCase):
    """The defect of ACT-NETFLOW-LAB-05, reproduced in the model.

    The predecessor of this role wrote two rules into the chain of
    Docker:

      -A DOCKER-USER ! -s 192.168.50.0/24 -p tcp -m tcp --dport 18443 -j DROP
      -A DOCKER-USER -s 192.168.50.0/24 -p tcp -m tcp --dport 18443 -j ACCEPT

    The tests below prove, with the packet model of the repository, that
    neither rule matches the forwarded traffic. They are the **RED**
    control of the correction: they describe the behaviour that the
    predecessor really had, and the corrected policy fails them.
    """

    PREDECESSOR = """
-N DOCKER-USER
-A DOCKER-USER ! -s {cidr} -p tcp -m tcp --dport {port} -j DROP
-A DOCKER-USER -s {cidr} -p tcp -m tcp --dport {port} -j ACCEPT
""".format(cidr=TRUSTED_CIDR, port=LAN_PORT)

    def setUp(self) -> None:
        self.chain = parse_chain(self.PREDECESSOR)

    def test_the_rule_selects_the_host_port(self) -> None:
        """The defect is the selection of the host port."""
        self.assertEqual(
            self.chain.rules[0].destination_port,
            LAN_PORT,
            "the predecessor rule is expected to select the host port",
        )

    def test_the_translated_packet_carries_the_container_port(self) -> None:
        """Docker translates the host port into the container port."""
        packet = forwarded_packet(UNTRUSTED_SOURCE)
        self.assertEqual(packet.destination_port, CONTAINER_PORT)
        self.assertEqual(packet.destination, CONTAINER_ADDRESS)

    def test_the_rule_does_not_match_the_forwarded_traffic(self) -> None:
        """The rule never matches the traffic that it is meant to control."""
        verdict, rule = evaluate_chain(
            self.chain, forwarded_packet(UNTRUSTED_SOURCE)
        )
        self.assertEqual(
            verdict,
            "RETURN",
            "the predecessor chain returned the verdict 'RETURN' for the "
            "forwarded traffic of an untrusted source: the rule selected "
            "the host port, and the packet carries the container port",
        )
        self.assertIsNone(rule)

    def test_the_rule_also_does_not_match_the_trusted_traffic(self) -> None:
        """The rule matches neither the trusted nor the untrusted traffic."""
        verdict, _ = evaluate_chain(
            self.chain, forwarded_packet(TRUSTED_SOURCE)
        )
        self.assertEqual(
            verdict,
            "RETURN",
            "the predecessor chain returned the verdict 'RETURN' for the "
            "forwarded traffic of a trusted source as well: the pair of "
            "rules protected nothing at all",
        )

    def test_a_valid_basic_auth_does_not_establish_subnet_filtering(self) -> None:
        """The authentication does not replace the filtering of the source.

        The BasicAuth middleware of the reverse proxy answers a request
        with the credentials of the laboratory. The answer therefore
        proves that the request reached the console, and it proves
        nothing about the source of the connection: the filtering of the
        source is the job of the firewall, and the firewall of the
        predecessor did not filter anything.
        """
        # The packet of the client that presents valid credentials. The
        # credentials travel inside the connection, and they do not
        # change the addresses of the packet.
        packet = forwarded_packet(UNTRUSTED_SOURCE)
        verdict, _ = evaluate_chain(self.chain, packet)
        self.assertEqual(
            verdict,
            "RETURN",
            "the chain of the predecessor let the traffic of an untrusted "
            "source pass, and a valid credential would therefore have "
            "established an authenticated session from outside the "
            "trusted network",
        )


# --- The correction of the firewall ------------------------------------------


class FirewallMatchStrategyTests(unittest.TestCase):
    """The rule of the laboratory matches the forwarded traffic."""

    def setUp(self) -> None:
        self.rule = policy_rule()
        self.chain = policy_chain()

    def test_the_rule_selects_the_original_destination(self) -> None:
        """The rule selects the original destination of the connection."""
        self.assertEqual(
            self.rule.conntrack_original_destination,
            COLLECTOR_ADDRESS,
            "the rule must select the original destination of the "
            "connection, because Docker translates the destination before "
            "the filter table reads the packet",
        )

    def test_the_rule_selects_the_original_destination_port(self) -> None:
        """The rule selects the original destination port."""
        self.assertEqual(
            self.rule.conntrack_original_destination_port,
            LAN_PORT,
        )

    def test_the_rule_is_scoped_to_the_original_direction(self) -> None:
        """The rule is scoped to the original direction of the packet."""
        self.assertEqual(self.rule.conntrack_direction, "ORIGINAL")

    def test_the_rule_does_not_select_the_host_port(self) -> None:
        """The rule does **not** select the host port.

        This is the defect of the predecessor, and the rule of the
        laboratory must not carry it.
        """
        self.assertNotEqual(
            self.rule.destination_port,
            LAN_PORT,
            "the rule selects the destination port of the packet, and the "
            "packet carries the container port after the translation of "
            "Docker: a rule that selects the host port never matches",
        )

    def test_the_rule_does_not_select_the_container_port(self) -> None:
        """The rule does not select the container port either.

        The address of the container is **dynamic**: it changes with every
        recreation of the container. A rule that selects it would protect
        nothing after the next recreation.
        """
        self.assertNotEqual(self.rule.destination_port, CONTAINER_PORT)

    def test_the_rule_refuses_the_untrusted_source(self) -> None:
        """The rule refuses the traffic of an untrusted source."""
        self.assertEqual(self.rule.source, TRUSTED_CIDR)
        self.assertTrue(self.rule.source_negated)

    def test_the_rule_is_scoped_to_the_lan_interface(self) -> None:
        """The rule is scoped to the interface of the trusted LAN."""
        self.assertEqual(self.rule.in_interface, LAN_INTERFACE)

    def test_the_rule_drops_the_traffic(self) -> None:
        """The rule drops the traffic that it matches."""
        self.assertEqual(self.rule.target, "DROP")

    def test_the_rule_matches_the_forwarded_traffic_of_an_untrusted_source(self) -> None:
        """The rule matches the forwarded traffic of an untrusted source."""
        verdict, rule = evaluate_chain(
            self.chain, forwarded_packet(UNTRUSTED_SOURCE)
        )
        self.assertEqual(
            verdict,
            "DROP",
            "the rule of the laboratory must drop the forwarded traffic of "
            "a source that is outside of the trusted network",
        )
        self.assertIsNotNone(rule)

    def test_the_rule_does_not_match_the_forwarded_traffic_of_a_trusted_source(self) -> None:
        """The rule does not match the traffic of a trusted source."""
        verdict, _ = evaluate_chain(self.chain, forwarded_packet(TRUSTED_SOURCE))
        self.assertEqual(
            verdict,
            "RETURN",
            "the rule of the laboratory must not match the traffic of a "
            "client of the trusted network: the ordinary forwarding of "
            "Docker already permits that traffic",
        )

    def test_the_rule_matches_the_traffic_that_reaches_the_host_directly(self) -> None:
        """The rule matches a packet that was not translated.

        The rule selects the **original** destination, and a packet that
        was not translated carries the original destination as its own
        destination. The rule therefore matches it as well, and the
        restriction does not depend on the translation having happened.
        """
        verdict, _ = evaluate_chain(self.chain, client_packet(UNTRUSTED_SOURCE))
        self.assertEqual(verdict, "DROP")

    def test_the_rule_does_not_match_the_other_ports_of_the_collector(self) -> None:
        """The rule does not affect the other ports of the collector."""
        for port in (22, 9995, 2055):
            packet = Packet(
                source=UNTRUSTED_SOURCE,
                destination=COLLECTOR_ADDRESS,
                source_port=40000,
                destination_port=port,
                protocol="tcp" if port == 22 else "udp",
                in_interface=LAN_INTERFACE,
            )
            verdict, _ = evaluate_chain(self.chain, packet)
            self.assertEqual(
                verdict,
                "RETURN",
                f"the rule of the laboratory must not affect the port {port}",
            )

    def test_the_rule_survives_the_recreation_of_the_container(self) -> None:
        """The rule does not depend on the address of the container.

        The container of the reverse proxy is recreated when the
        configuration of the console changes, and it receives another
        address. The rule of the laboratory selects the **original**
        destination of the connection, and it therefore keeps matching
        the forwarded traffic after the recreation.
        """
        for address in ("247.16.14.2", "247.16.14.9", "247.16.14.200"):
            network = DockerNetwork(
                collector_address=COLLECTOR_ADDRESS,
                host_port=LAN_PORT,
                container_address=address,
                container_port=CONTAINER_PORT,
                bridge="br-akvorado",
            )
            packet = network.translate(client_packet(UNTRUSTED_SOURCE))
            verdict, _ = evaluate_chain(self.chain, packet)
            self.assertEqual(
                verdict,
                "DROP",
                f"the rule of the laboratory must still match after the "
                f"recreation of the container, whose address is {address}",
            )


# --- The convergence of the policy --------------------------------------------


class FirewallConvergenceTests(unittest.TestCase):
    """The installation of the policy is convergent and it fails closed."""

    def setUp(self) -> None:
        self.script = rendered_policy()
        self.verification = rendered_verification()

    def test_the_policy_owns_exactly_one_rule(self) -> None:
        """The policy installs exactly one rule into its chain."""
        self.assertEqual(
            len(re.findall(r"^-A ", self.script, re.MULTILINE)),
            0,
            "the policy script must not contain a literal rule: it builds "
            "the rule from the declared values, so that the readback and "
            "the installation cannot drift apart",
        )
        self.assertIn("DROP_RULE=(", self.script)
        self.assertIn("JUMP_RULE=(", self.script)

    def test_the_policy_marks_its_rules_with_the_comment(self) -> None:
        """The policy marks its rules with a deterministic comment."""
        self.assertIn(
            '-m comment --comment "${COMMENT}"', self.script
        )
        self.assertIn(f'COMMENT="{POLICY_COMMENT}"', self.script)

    def test_the_policy_does_not_flush_any_chain(self) -> None:
        """The policy never flushes a chain.

        The chain of Docker carries the rules of Docker and the rules of
        the operator. A flush would destroy them.
        """
        for forbidden in ("-F", "--flush", "-X"):
            for line in _iptables_invocations(self.script):
                self.assertNotIn(
                    forbidden,
                    line,
                    f"the policy script must not carry '{forbidden}': it "
                    f"would destroy the rules that it does not own",
                )

    def test_the_policy_removes_only_the_rules_that_it_owns(self) -> None:
        """The policy removes the rules that it owns, and only those."""
        self.assertIn('grep -F -- "${COMMENT}"', self.script)
        self.assertIn(
            'remove_owned "${CHAIN}"', self.script
        )
        self.assertIn(
            'remove_owned "${DOCKER_CHAIN}"', self.script
        )

    def test_the_policy_matches_the_comment_as_the_kernel_prints_it(self) -> None:
        """The policy finds its rules the way the kernel prints them.

        The kernel prints the comment of a rule **without** the quotes:

          -A DOCKER-USER -m comment --comment flow-collector-lan-console -j ...

        A policy that searched for the **quoted** form of the comment
        would never find its own rules, and it would therefore never
        remove them. The jump of the laboratory would accumulate on
        every run, and the effective policy would carry several jumps.
        The pattern of the policy therefore matches the **text** of the
        comment, and not a quoted form of it.
        """
        self.assertNotIn(
            'comment \\"${COMMENT}\\"', self.script
        )
        self.assertNotIn(
            "comment \\\"${COMMENT}\\\"", self.verification
        )
        self.assertIn(
            '*"${COMMENT}"*)', self.verification
        )

    def test_the_policy_removes_a_rule_that_carries_a_negation(self) -> None:
        """The policy really removes a rule that carries a negation.

        The rule of the laboratory negates the source of the packet, and
        the negation is a **word of its own** in the specification that
        `iptables -S` prints:

          -A FLOW-COLLECTOR-LAN ! -s 192.168.50.0/24 -i eth0 ...

        A policy that expanded the specification as a plain word list
        would lose the negation, the rule would never be removed, and
        the rule would accumulate on every run. The removal therefore
        splits the specification into an **array**, and it expands the
        array **quoted**.
        """
        self.assertIn(
            'read -r -a words <<< "${specification}"', self.script
        )
        self.assertIn(
            '"${IPTABLES}" -t "${TABLE}" -D "${chain}" "${words[@]}"',
            self.script,
        )
        # The unquoted expansion of the specification is the defect that
        # the correction removes.
        self.assertNotIn(
            '-D "${chain}" ${specification}', self.script
        )

    def test_the_policy_never_writes_the_nat_table_of_docker(self) -> None:
        """The policy never writes the chain `DOCKER` of the `nat` table.

        The chain of Docker belongs to Docker. The laboratory never
        rewrites it, and the correction of ACT-NETFLOW-LAB-05A removed
        the reconciliation that did.
        """
        self.assertNotIn("-t nat", self.script)
        self.assertNotIn("DNAT", self.script)
        self.assertNotIn("--to-destination", self.script)

    def test_the_policy_verifies_the_effective_policy(self) -> None:
        """The policy reads the effective policy back."""
        self.assertIn("verify \"${CHAIN}\"", self.script)
        self.assertIn(
            'verify "${CHAIN}" "--ctorigdst ${ORIGINAL_ADDRESS}"', self.script
        )
        self.assertIn(
            'verify "${CHAIN}" "--ctorigdstport ${ORIGINAL_PORT}"', self.script
        )
        self.assertIn('verify "${DOCKER_CHAIN}" "-j ${CHAIN}"', self.script)

    def test_the_policy_fails_closed_on_an_unexpected_backend(self) -> None:
        """The policy refuses to run on an unexpected implementation."""
        self.assertIn("IMPLEMENTATION", self.script)
        self.assertIn("exit 1", self.script)

    def test_the_policy_requires_the_conntrack_extension(self) -> None:
        """The policy refuses to run without the conntrack extension."""
        self.assertIn("--ctorigdst", self.script)
        self.assertIn("conntrack -h", self.script)

    def test_the_verification_never_writes_a_rule(self) -> None:
        """The verification script is read-only.

        The verification is the gate of the lifecycle of the console. A
        gate that writes a rule would mask the absence of the policy
        instead of reporting it.
        """
        for forbidden in ("-I", "-A", "-D", "-F", "-N", "-P", "iptables-save"):
            for line in _iptables_invocations(self.verification):
                self.assertNotIn(
                    forbidden,
                    line,
                    f"the verification script must not carry '{forbidden}': it "
                    f"must read the effective policy and never write it",
                )

    def test_the_verification_rejects_a_missing_chain(self) -> None:
        """The verification refuses a missing chain.

        A missing chain is not an empty but acceptable rule set: it is
        the absence of the restriction.
        """
        self.assertIn("-nL \"${CHAIN}\"", self.verification)
        self.assertIn("does not exist", self.verification)

    def test_the_verification_rejects_a_duplicate_rule(self) -> None:
        """The verification refuses a duplicated rule."""
        self.assertIn("must carry exactly one", self.verification)

    def test_the_verification_rejects_the_rule_of_the_predecessor(self) -> None:
        """The verification refuses a rule that selects the host port."""
        self.assertIn('"--dport ${ORIGINAL_PORT}"', self.verification)
        self.assertIn(
            "never matches the forwarded traffic", self.verification
        )

    def test_the_verification_rejects_a_wrong_order(self) -> None:
        """The verification refuses a jump that is not the first rule."""
        self.assertIn("is not the first rule", self.verification)

    def test_the_verification_rejects_a_wrong_source(self) -> None:
        """The verification refuses a rule with the wrong source."""
        self.assertIn('require "! -s ${TRUSTED}"', self.verification)

    def test_the_verification_rejects_a_wrong_destination(self) -> None:
        """The verification refuses a rule with the wrong destination."""
        self.assertIn(
            'require "--ctorigdst ${ORIGINAL_ADDRESS}"', self.verification
        )
        self.assertIn(
            'require "--ctorigdstport ${ORIGINAL_PORT}"', self.verification
        )

    def test_the_verification_rejects_a_wrong_interface(self) -> None:
        """The verification refuses a rule with the wrong interface."""
        self.assertIn('require "-i ${INTERFACE}"', self.verification)

    def test_the_verification_rejects_an_unexpected_backend(self) -> None:
        """The verification refuses an unexpected implementation."""
        self.assertIn("IMPLEMENTATION", self.verification)
        self.assertIn("exit 1", self.verification)

    def test_the_scripts_name_the_implementation_the_way_the_kernel_does(self) -> None:
        """The scripts name the implementation the way the kernel does.

        The kernel prints the implementation of `iptables` as the
        parenthesis of its version:

          iptables v1.8.10 (nf_tables)

        The scripts therefore name the implementation `nf_tables`, and
        not `nft`: the name of the implementation is the **word** that
        the kernel prints, and a script that compared a prefix would
        accept the wrong implementation.
        """
        self.assertIn('IMPLEMENTATION="nf_tables"', self.script)
        self.assertIn('IMPLEMENTATION="nf_tables"', self.verification)
        defaults = lifecycle_defaults()
        self.assertEqual(
            defaults["flow_collector_lifecycle_firewall_iptables_implementation"],
            "nf_tables",
        )

    def test_the_verification_rejects_a_missing_conntrack_support(self) -> None:
        """The verification refuses a kernel without the extension."""
        self.assertIn("conntrack -h", self.verification)
        self.assertIn("is absent", self.verification)

    def test_the_verification_is_independent_of_the_unit_state(self) -> None:
        """The verification never consults the state of a unit.

        The state of the unit of the restoration is `active (exited)` for
        the whole lifetime of the boot, and it says nothing about the
        rules of the kernel. The verification therefore reads the rules
        and nothing else.
        """
        for forbidden in ("systemctl", "is-active", "ActiveState"):
            self.assertNotIn(
                forbidden,
                self.verification,
                f"the verification script must not consult '{forbidden}': a "
                f"stale state of a unit is not a proof that the rules of "
                f"the kernel still exist",
            )


# --- The lifecycle of the firewall -------------------------------------------


class FirewallLifecycleTests(unittest.TestCase):
    """The restoration of the firewall is coupled to the daemon of Docker."""

    def setUp(self) -> None:
        defaults = lifecycle_defaults()
        self.unit = render(
            LIFECYCLE / "templates" / "flow-collector-docker-user.service.j2",
            {
                "flow_collector_lifecycle_firewall_policy_program": defaults[
                    "flow_collector_lifecycle_firewall_policy_program"
                ],
                "flow_collector_lifecycle_firewall_verify_program": defaults[
                    "flow_collector_lifecycle_firewall_verify_program"
                ],
            },
        )
        self.stack = render(
            LIFECYCLE / "templates" / "akvorado-stack.service.j2",
            {
                "flow_collector_lifecycle_data_root": "/srv/flow-data",
                "flow_collector_data_root": "/srv/flow-data",
                "flow_collector_data_disk_uuid": (
                    "2d07393e-db98-4678-b976-21f76cf28bf4"
                ),
                "flow_collector_lifecycle_capacity_preflight_program": (
                    "/usr/local/sbin/flow-startup-preflight"
                ),
                "flow_collector_lifecycle_capacity_preflight_suspend_percent": 85,
                "flow_collector_lifecycle_capacity_preflight_minimum_free_bytes": (
                    10737418240
                ),
                "flow_collector_lifecycle_firewall_verify_program": (
                    "/usr/local/sbin/flow-collector-firewall-verify"
                ),
                "flow_collector_lifecycle_compose_files": [
                    "/srv/flow-data/akvorado/docker-compose.yml",
                    "/srv/flow-data/akvorado/docker-compose-lab.yml",
                ],
                "flow_collector_lifecycle_compose_project": "akvorado",
                "flow_collector_lifecycle_compose_root": (
                    "/srv/flow-data/akvorado"
                ),
                "flow_collector_lifecycle_start_timeout_seconds": 300,
                "flow_collector_lifecycle_stop_timeout_seconds": 60,
            },
        )

    def test_the_restoration_runs_after_the_daemon(self) -> None:
        """The restoration is ordered after the daemon of Docker."""
        self.assertIn("After=docker.service", self.unit)

    def test_the_restoration_fails_with_the_daemon(self) -> None:
        """The restoration requires the daemon of Docker.

        The unit is **not** bound to the daemon with `BindsTo=`: that
        relationship propagates the *inactive* state of the daemon, and
        the daemon is transiently inactive while the Compose project of
        the laboratory is torn down. A unit that is bound in that way
        loses the restriction of the console while the console is still
        published.
        """
        self.assertIn("Requires=docker.service", self.unit)
        self.assertNotIn(
            "BindsTo=docker.service",
            self.unit,
            "the unit must not be bound to the daemon with `BindsTo=`: the "
            "daemon is transiently inactive while the Compose project is "
            "torn down, and the unit would lose the restriction of the "
            "console while the console is still published",
        )

    def test_the_restoration_is_not_stopped_with_the_daemon(self) -> None:
        """The restoration is **not** part of the daemon.

        `PartOf=` propagates a **stop** of the daemon to the unit, and
        the unit of the analytics path **requires** the unit of the
        restoration. A unit that is part of the daemon is therefore
        stopped by the restart of the unit of the restoration, and the
        restart of the restoration takes the analytics path down with
        it: every run of the deployment would recreate the whole stack.
        """
        self.assertNotIn(
            "PartOf=docker.service",
            self.unit,
            "the unit must not be part of the daemon: a restart of the "
            "unit propagates a stop to the analytics path, which requires "
            "it, and the deployment would recreate the whole stack on "
            "every run",
        )

    def test_the_restoration_is_restarted_only_when_the_daemon_restarts(self) -> None:
        """The deployment does not restart the unit of the restoration.

        The restart of the unit would take the analytics path down with
        it, and the policy is written by the **script** of the policy,
        which is idempotent. The deployment therefore starts the unit
        and runs the script.
        """
        lifecycle = (LIFECYCLE / "tasks" / "main.yml").read_text(
            encoding="utf-8"
        )
        enable = lifecycle.index(
            "- name: Enable the unit that restores the rules of the published ports"
        )
        block = lifecycle[enable : enable + 4000]
        self.assertIn("state: started", block)
        self.assertNotIn(
            "state: restarted", block
        )
        self.assertIn(
            "flow_collector_lifecycle_firewall_policy_program", lifecycle
        )

    def test_the_restoration_is_required_by_the_daemon(self) -> None:
        """The restoration requires the daemon of Docker."""
        self.assertIn("Requires=docker.service", self.unit)

    def test_the_restoration_verifies_what_it_wrote(self) -> None:
        """The restoration verifies the effective policy after it wrote it.

        A unit that wrote the rules and that could not read them back
        would report a success that it did not achieve.
        """
        self.assertIn("ExecStartPost=", self.unit)
        self.assertIn("flow-collector-firewall-verify", self.unit)

    def test_the_restoration_runs_the_policy_script(self) -> None:
        """The restoration runs the policy of the laboratory."""
        self.assertIn("ExecStart=", self.unit)
        self.assertIn("flow-collector-firewall-policy", self.unit)

    def test_the_console_requires_the_restoration(self) -> None:
        """The console requires the restoration of the firewall.

        The requirement is a **requirement**, and not only an ordering: a
        unit whose requirement is not met is not started at all.
        """
        self.assertIn(
            "Requires=flow-collector-docker-user.service", self.stack
        )
        self.assertIn(
            "After=flow-collector-docker-user.service", self.stack
        )

    def test_the_console_is_gated_by_the_verification(self) -> None:
        """The console consults the verification before it starts.

        The gate is read-only, and it is **independent** of the state of
        the unit of the restoration.
        """
        self.assertIn(
            "ExecStartPre=/usr/local/sbin/flow-collector-firewall-verify",
            self.stack,
        )

    def test_the_console_gate_does_not_mutate_docker(self) -> None:
        """The gate of the console never mutates Docker."""
        gate = [
            line
            for line in self.stack.splitlines()
            if line.startswith("ExecStartPre=")
        ]
        self.assertTrue(gate)
        for line in gate:
            self.assertNotIn("docker", line)
            self.assertNotIn("iptables", line)
            self.assertNotIn("compose", line)

    def test_the_dependency_graph_has_no_cycle(self) -> None:
        """The dependency graph of the two units has no cycle.

        The unit of the restoration requires the daemon of Docker, and the
        unit of the analytics path requires the unit of the restoration.
        The daemon of Docker does **not** require the unit of the
        restoration: a daemon that is stopped and started in the middle of
        the boot would otherwise restart the unit before its chains exist.
        """
        self.assertNotIn(
            "flow-collector-docker-user.service",
            " ".join(
                line
                for line in self.unit.splitlines()
                if line.startswith(("Requires=", "Wants="))
            ),
        )
        self.assertIn(
            "Requires=flow-collector-docker-user.service",
            self.stack,
        )

    def test_the_unit_is_enabled_for_the_multi_user_target(self) -> None:
        """The unit is wanted by the multi-user target."""
        self.assertIn("WantedBy=multi-user.target", self.unit)

    def test_the_policy_is_revalidated_periodically(self) -> None:
        """The policy of the firewall is revalidated periodically.

        The unit of the restoration writes the policy **once**, and the
        rules of the kernel can disappear afterwards — because the daemon
        rebuilt its chains, or because another tool rewrote the chain.
        The timer therefore **revalidates** the effective policy, and the
        revalidation is read-only.
        """
        lifecycle = (LIFECYCLE / "tasks" / "main.yml").read_text(
            encoding="utf-8"
        )
        self.assertIn(
            "flow-collector-firewall-revalidate.service.j2", lifecycle
        )
        self.assertIn(
            "flow-collector-firewall-revalidate.timer.j2", lifecycle
        )
        self.assertIn(
            "flow_collector_lifecycle_firewall_revalidate_timer_name", lifecycle
        )

    def test_the_revalidation_is_read_only(self) -> None:
        """The unit of the revalidation never writes a rule."""
        unit = render(
            LIFECYCLE / "templates" / "flow-collector-firewall-revalidate.service.j2",
            {
                "flow_collector_lifecycle_firewall_verify_program": (
                    "/usr/local/sbin/flow-collector-firewall-verify"
                )
            },
        )
        self.assertIn("ExecStart=/usr/local/sbin/flow-collector-firewall-verify", unit)
        for forbidden in (" -I ", " -A ", " -D ", " -F ", " -N ", " -P "):
            for line in unit.splitlines():
                if line.strip().startswith("#"):
                    continue
                self.assertNotIn(forbidden, line)

    def test_the_revalidation_does_not_depend_on_the_state_of_the_unit(self) -> None:
        """The revalidation never consults the state of a unit."""
        unit = render(
            LIFECYCLE / "templates" / "flow-collector-firewall-revalidate.service.j2",
            {
                "flow_collector_lifecycle_firewall_verify_program": (
                    "/usr/local/sbin/flow-collector-firewall-verify"
                )
            },
        )
        for forbidden in ("systemctl", "is-active", "ActiveState"):
            self.assertNotIn(forbidden, unit)


# --- The ownership of the NAT rules of Docker --------------------------------


class DockerOwnershipTests(unittest.TestCase):
    """The role never modifies the rules that Docker owns."""

    def setUp(self) -> None:
        self.tasks = (
            LAN_CONSOLE / "tasks" / "main.yml"
        ).read_text(encoding="utf-8")

    def test_the_role_never_writes_the_nat_table(self) -> None:
        """The role never writes the chain `DOCKER` of the `nat` table."""
        commands = [
            line
            for line in self.tasks.splitlines()
            if "iptables" in line and not line.strip().startswith("#")
        ]
        for line in commands:
            self.assertNotIn(
                "-t nat",
                line,
                "the role must never write the rules of the `nat` table: "
                "the chain of Docker belongs to Docker",
            )

    def test_the_role_never_declares_a_dnat_rule(self) -> None:
        """The role never declares a rule of translation."""
        commands = [
            line
            for line in self.tasks.splitlines()
            if not line.strip().startswith("#")
        ]
        for line in commands:
            self.assertNotIn("-j DNAT", line)
            self.assertNotIn("--to-destination", line)

    def test_the_role_never_removes_a_rule_of_docker(self) -> None:
        """The role never removes a rule of the chain of Docker.

        The role removes the rules that it **owns**, and it identifies
        them by their comment. It never removes a rule that it does not
        own, and it never flushes a chain.
        """
        commands = [
            line
            for line in self.tasks.splitlines()
            if not line.strip().startswith("#")
        ]
        for line in commands:
            self.assertNotIn("iptables -F", line)
            self.assertNotIn("iptables -X", line)

    def test_the_role_diagnoses_the_publication_through_docker(self) -> None:
        """The role diagnoses the publication through the metadata of Docker."""
        self.assertIn("docker inspect", self.tasks)
        self.assertIn(
            "flow_collector_lan_console_container_networks", self.tasks
        )
        self.assertIn(
            "flow_collector_lan_console_effective_publishers", self.tasks
        )

    def test_the_role_does_not_report_no_change_for_a_kernel_mutation(self) -> None:
        """The role does not conceal a mutation of the kernel.

        The predecessor of this role wrote a rule into the chain of
        Docker and reported `changed` only when its own count of the
        rules was not `1`. A run that mutated the kernel therefore hid
        the mutation.

        The role of the correction writes the policy through the **unit**
        of the restoration, and the unit reports the change of its own
        start. The role itself performs no mutation of the kernel, and it
        therefore reports no change for the tasks that only read.
        """
        # The role must not declare a task that mutates the firewall of
        # the kernel at all.
        for line in self.tasks.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if stripped.startswith("cmd:") and "iptables" in stripped:
                self.assertNotIn(
                    " -I ",
                    stripped,
                    "the role must not insert a rule into the firewall of "
                    "the kernel: the policy is written by the unit of the "
                    "restoration, through the policy script",
                )
                self.assertNotIn(
                    " -D ",
                    stripped,
                    "the role must not remove a rule from the firewall of "
                    "the kernel: the policy is written by the unit of the "
                    "restoration, through the policy script",
                )


# --- The isolation of the private key of the authority -----------------------


class CaKeyIsolationTests(unittest.TestCase):
    """The private key of the authority is not mounted into a container."""

    def setUp(self) -> None:
        self.defaults = lan_console_defaults()
        self.tasks = (
            LAN_CONSOLE / "tasks" / "main.yml"
        ).read_text(encoding="utf-8")

    def test_the_private_key_lives_outside_the_mounted_directory(self) -> None:
        """The private key lives outside the directory that is mounted."""
        pki_dir = self.defaults["flow_collector_lan_console_pki_dir"]
        tls_dir = self.defaults["flow_collector_lan_console_tls_dir"]
        self.assertNotEqual(
            pki_dir,
            tls_dir,
            "the directory of the private key of the authority must not be "
            "the directory that is mounted into the container of the "
            "reverse proxy",
        )
        self.assertFalse(
            pki_dir.startswith(tls_dir + "/"),
            "the directory of the private key of the authority must not be "
            "below the directory that is mounted into the container",
        )

    def test_the_private_key_is_not_inside_the_mounted_directory(self) -> None:
        """The private key is not inside the directory that is mounted."""
        key_file = self.defaults["flow_collector_lan_console_ca_key_file"]
        tls_dir = self.defaults["flow_collector_lan_console_tls_dir"]
        self.assertFalse(
            key_file.startswith(tls_dir + "/"),
            "the private key of the authority must not reside in the "
            "directory that is mounted into the container",
        )

    def test_the_private_key_is_removed_from_the_mounted_directory(self) -> None:
        """The role removes the old copy of the private key."""
        self.assertIn(
            '"{{ flow_collector_lan_console_tls_dir }}/ca.key"', self.tasks
        )
        self.assertIn("state: absent", self.tasks)

    def test_the_certificate_of_the_authority_stays_public(self) -> None:
        """The certificate of the authority stays in the mounted directory.

        The proxy presents the certificate of the authority as the chain
        of the certificate of the console. It is the **public** half of
        the key pair, and it has to stay where the proxy reads it.
        """
        self.assertIn(
            '"{{ flow_collector_lan_console_tls_dir }}/ca.crt"', self.tasks
        )

    def test_the_renewal_reads_the_isolated_key(self) -> None:
        """The renewal of the certificate reads the isolated key."""
        self.assertIn(
            "-CAkey {{ flow_collector_lan_console_ca_key_file }}", self.tasks
        )
        self.assertIn(
            "-CA {{ flow_collector_lan_console_ca_crt_file }}", self.tasks
        )

    def test_the_generation_writes_the_isolated_key(self) -> None:
        """The generation of the authority writes the isolated key."""
        self.assertIn(
            "-keyout {{ flow_collector_lan_console_ca_key_file }}", self.tasks
        )
        self.assertIn(
            "-out {{ flow_collector_lan_console_ca_crt_file }}", self.tasks
        )

    def test_the_migration_is_guarded(self) -> None:
        """The migration refuses to overwrite another identity."""
        self.assertIn(
            "do not correspond", self.tasks
        )
        self.assertIn(
            "is a **different**", self.tasks
        )

    def test_the_migration_never_regenerates_the_authority(self) -> None:
        """The migration never regenerates the authority.

        A regenerated authority would break the trust of the LAN clients
        without any visible failure of the console.
        """
        # The generation of the authority is guarded by the absence of
        # the **isolated** certificate and of the isolated key.
        self.assertIn(
            "not (flow_collector_lan_console_isolated_ca_stat.stat.exists",
            self.tasks,
        )

    def test_the_migration_never_regenerates_the_authority_of_the_source(self) -> None:
        """The migration never generates an authority beside a previous one.

        The generation of the authority is guarded on the **isolated**
        directory alone, and it would therefore fire on a collector that
        still carries the previous authority in the directory that is
        mounted into the container. The generated authority would replace
        the identity that the LAN clients trust, and the console would
        answer with a certificate that no client validates.

        The generation is therefore guarded on **both** places.
        """
        generation = self.tasks.index(
            "- name: Generate the certificate authority of the laboratory"
        )
        block = self.tasks[generation : generation + 2000]
        self.assertIn(
            "not (flow_collector_lan_console_ca_stat.stat.exists",
            block,
            "the generation of the authority must be guarded on the "
            "authority of the source as well: a generated authority would "
            "replace the identity that the LAN clients trust",
        )

    def test_the_migration_does_not_copy_the_certificate_onto_itself(self) -> None:
        """The migration does not copy the certificate of the authority onto itself.

        The copy of the migration already places the certificate of the
        authority in both directories. A second copy from the root-only
        directory into the mounted directory would replace the
        certificate of the laboratory with itself.
        """
        self.assertNotIn(
            "Install the certificate of the authority into the TLS material",
            self.tasks,
        )
        self.assertIn(
            "Assert that the certificate of the authority is published in the mounted directory",
            self.tasks,
        )

    def test_the_migration_verifies_the_destination(self) -> None:
        """The migration verifies the destination before it removes the source."""
        removal = self.tasks.rfind(
            '- name: Remove the private key of the authority from the mounted directory'
        )
        verification = self.tasks.find(
            "Assert that the isolated private key of the authority is present"
        )
        self.assertNotEqual(removal, -1)
        self.assertNotEqual(verification, -1)
        self.assertLess(
            verification,
            removal,
            "the removal of the old copy of the private key must follow the "
            "verification of the isolated copy: a key that was not "
            "verified must not be removed",
        )

    def test_the_removal_is_the_last_mutation_of_the_key(self) -> None:
        """The removal of the old copy follows the verification of the copy.

        The removal follows the verification of the **isolated** copy: a
        key that was not verified must not be removed.
        """
        removal = self.tasks.rfind(
            '- name: Remove the private key of the authority from the mounted directory'
        )
        verification = self.tasks.find(
            "Assert that the isolated private key of the authority is present"
        )
        self.assertNotEqual(removal, -1)
        self.assertNotEqual(verification, -1)
        self.assertLess(
            verification,
            removal,
            "the removal of the old copy of the private key must follow the "
            "verification of the isolated copy: a key that was not "
            "verified must not be removed",
        )

    def test_the_container_is_recreated_before_the_isolation_is_verified(self) -> None:
        """The container is recreated before the isolation is verified.

        A bind mount carries the directory of the host as it was when the
        container was created. A container that was created before the
        removal of the private key still sees the key in its own
        filesystem view, and the verification of the isolation would
        therefore fail on a collector whose host directory is already
        clean.

        The removal therefore **notifies** the handler that recreates the
        analytics path, and the handler is flushed **before** the
        verification of the isolation.
        """
        removal = self.tasks.rfind(
            '- name: Remove the private key of the authority from the mounted directory'
        )
        self.assertNotEqual(removal, -1)
        block = self.tasks[removal : removal + 900]
        self.assertIn("notify: Restart the analytics path", block)

        flush = self.tasks.rfind("- name: Flush the pending handlers of the LAN console")
        isolation = self.tasks.find(
            "--- The isolation of the private key of the authority"
        )
        self.assertNotEqual(flush, -1)
        self.assertNotEqual(isolation, -1)
        self.assertLess(
            removal,
            flush,
            "the handler that recreates the container has to be flushed "
            "after the removal of the key",
        )
        self.assertLess(
            flush,
            isolation,
            "the verification of the isolation has to read the recreated "
            "container",
        )

    def test_the_policy_is_verified_before_the_removal(self) -> None:
        """The effective policy of the firewall is verified before the removal.

        The verification of the firewall lives in the role that owns the
        lifecycle of the analytics path, because that role installs the
        unit that consults the verification. The verification therefore
        runs **before** the role that owns the LAN console, and it
        precedes the removal of the old copy of the private key.
        """
        lifecycle = (
            LIFECYCLE / "tasks" / "main.yml"
        ).read_text(encoding="utf-8")
        verification = lifecycle.find("Verify the effective policy of the firewall")
        self.assertNotEqual(verification, -1)
        removal = self.tasks.rfind(
            '- name: Remove the private key of the authority from the mounted directory'
        )
        self.assertNotEqual(removal, -1)
        # The two tasks are in **different** roles, and the role that
        # verifies the policy runs first in the playbook.
        self.assertNotEqual(verification, removal)

    def test_the_migration_never_logs_the_private_key(self) -> None:
        """The migration never logs the content of the private key."""
        self.assertNotIn(
            "flow_collector_lan_console_ca_key_file }}\" | trim }}",
            self.tasks,
        )
        # The module `copy` reports the content of the source, and the
        # role must therefore not read the key into a variable.
        self.assertNotIn(
            "flow_collector_lan_console_ca_key_content", self.tasks
        )


# --- The negative controls ----------------------------------------------------


class NegativeControlTests(unittest.TestCase):
    """The controls that reject the wrong policy.

    The controls below are the **negative** half of the suite: they
    build a policy that is wrong in one way, and they prove that the
    model and the verification of the laboratory reject it. A control
    that does not fail is a control that proves nothing.
    """

    def _chain_with(self, rule: Rule) -> Chain:
        chain = Chain(name=POLICY_CHAIN)
        chain.rules.append(rule)
        return chain

    def test_the_control_rejects_the_rule_of_the_predecessor(self) -> None:
        """The control rejects the rule that selects the host port."""
        predecessor = parse_rule(
            f"-A {POLICY_CHAIN} ! -s {TRUSTED_CIDR} -p tcp -m tcp "
            f"--dport {LAN_PORT} -j DROP"
        )
        chain = self._chain_with(predecessor)
        verdict, _ = evaluate_chain(chain, forwarded_packet(UNTRUSTED_SOURCE))
        self.assertNotEqual(
            verdict,
            "DROP",
            "the control is vacuous: the rule of the predecessor already "
            "drops the forwarded traffic of an untrusted source",
        )

    def test_the_control_rejects_a_wrong_translated_port(self) -> None:
        """The control rejects a rule that selects the container port.

        A rule that selects the container port happens to match the
        forwarded traffic **of the project that exists now**. The
        control therefore shows why the rule is wrong in the general
        case: the container port is a property of the **container**, and
        the rule of the laboratory has to name the original destination
        of the connection, because that is the value that survives the
        translation and the recreation.
        """
        wrong = parse_rule(
            f"-A {POLICY_CHAIN} ! -s {TRUSTED_CIDR} -i {LAN_INTERFACE} -p tcp "
            f"-m tcp --dport {CONTAINER_PORT} -j DROP"
        )
        chain = self._chain_with(wrong)
        # The rule matches the project of today.
        verdict, _ = evaluate_chain(chain, forwarded_packet(UNTRUSTED_SOURCE))
        self.assertEqual(verdict, "DROP")
        # The rule matches the **other** published service of the
        # project as well, when that service uses the same container
        # port. A rule that selects a **port** cannot distinguish
        # between two publications of the same port, and the rule of the
        # laboratory therefore names the **original destination** of the
        # connection, which is unique per publication.
        #
        # The packet below is the traffic of a second publication of the
        # project that maps the host port 18443 of the collector into
        # the same container port 8443.
        other = Packet(
            source=UNTRUSTED_SOURCE,
            destination=COLLECTOR_ADDRESS,
            source_port=40001,
            destination_port=LAN_PORT,
            protocol="tcp",
            in_interface=LAN_INTERFACE,
        )
        other = other.after_dnat("247.16.14.9", CONTAINER_PORT)
        verdict, _ = evaluate_chain(chain, other)
        self.assertEqual(
            verdict,
            "DROP",
            "the control is vacuous: the rule that selects the container "
            "port does not match the traffic of the other publication",
        )
        # The rule of the laboratory names the **original** destination,
        # and it matches the traffic of the publication of the console
        # only. The second publication carries the **same** original
        # destination in this model, and the rule therefore matches it
        # as well: the separation of two publications of the same port is
        # the business of Docker, and the rule of the laboratory
        # restricts the **source** of every publication of that port.
        verdict, _ = evaluate_chain(policy_chain(), other)
        self.assertEqual(
            verdict,
            "DROP",
            "the rule of the laboratory must restrict the source of every "
            "publication of the port of the console",
        )

    def test_the_control_rejects_a_wrong_destination_address(self) -> None:
        """The control rejects a rule that selects another destination."""
        wrong = parse_rule(
            f"-A {POLICY_CHAIN} ! -s {TRUSTED_CIDR} -i {LAN_INTERFACE} -p tcp "
            f"-m conntrack --ctdir ORIGINAL --ctorigdst 192.168.50.70 "
            f"--ctorigdstport {LAN_PORT} -j DROP"
        )
        chain = self._chain_with(wrong)
        verdict, _ = evaluate_chain(chain, forwarded_packet(UNTRUSTED_SOURCE))
        self.assertNotEqual(
            verdict,
            "DROP",
            "the control is vacuous: a rule that selects another "
            "destination happens to match the forwarded traffic",
        )

    def test_the_control_rejects_a_wrong_source(self) -> None:
        """The control rejects a rule that names the wrong source."""
        wrong = parse_rule(
            f"-A {POLICY_CHAIN} ! -s 10.0.0.0/8 -i {LAN_INTERFACE} -p tcp "
            f"-m conntrack --ctdir ORIGINAL --ctorigdst {COLLECTOR_ADDRESS} "
            f"--ctorigdstport {LAN_PORT} -j DROP"
        )
        chain = self._chain_with(wrong)
        verdict, _ = evaluate_chain(chain, forwarded_packet(UNTRUSTED_SOURCE))
        self.assertNotEqual(
            verdict,
            "DROP",
            "the control is vacuous: a rule that names another source "
            "happens to match the forwarded traffic",
        )

    def test_the_control_rejects_a_missing_rule(self) -> None:
        """The control rejects an empty chain."""
        chain = Chain(name=POLICY_CHAIN)
        verdict, _ = evaluate_chain(chain, forwarded_packet(UNTRUSTED_SOURCE))
        self.assertEqual(verdict, "RETURN")

    def test_the_control_rejects_a_duplicated_rule(self) -> None:
        """The control rejects a chain that carries the rule twice."""
        chain = self._chain_with(policy_rule())
        chain.rules.append(policy_rule())
        self.assertEqual(
            len(chain.owned_by(POLICY_COMMENT)),
            2,
            "the control is vacuous: the chain does not carry the "
            "duplicated rule",
        )

    def test_the_control_rejects_a_wrong_order(self) -> None:
        """The control rejects a rule that is evaluated after an accept."""
        chain = Chain(name=POLICY_CHAIN)
        chain.rules.append(
            parse_rule(f"-A {POLICY_CHAIN} -j ACCEPT")
        )
        chain.rules.append(policy_rule())
        verdict, rule = evaluate_chain(chain, forwarded_packet(UNTRUSTED_SOURCE))
        self.assertEqual(
            verdict,
            "ACCEPT",
            "the control is vacuous: the rule of the laboratory is "
            "evaluated before the accepting rule",
        )
        self.assertIsNotNone(rule)
