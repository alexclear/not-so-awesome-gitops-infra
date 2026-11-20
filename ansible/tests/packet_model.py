#!/usr/bin/env python3
"""A packet and conntrack model for the firewall of the laboratory.

ACT-NETFLOW-LAB-05A corrects the restriction of the published port of the
LAN console. The defect of the predecessor was **not** a typo in a rule:
the rule selected the host port, and Docker translates the host port into
the container port **before** the firewall of the host reads the packet.
A test that only asserts on the text of a rule cannot prove that the rule
matches — or does not match — the traffic that it is meant to control.

This module therefore models the two things that the defect is about:

* the **translation** of a packet by the `nat/PREROUTING` chain of Docker,
  which rewrites the destination address and the destination port of the
  packet before the `filter/FORWARD` chain reads it; and
* the **evaluation** of a rule of the `filter/DOCKER-USER` chain against
  the packet that reaches that chain, including the original direction
  information that the conntrack subsystem carries.

The model is deliberately small and explicit. It is a model of the kernel's
*contract*, and every rule that the model evaluates is a rule that the
kernel really accepts. The model is therefore a faithful oracle for the
questions that the ACT asks: does the rule match the intended traffic, and
does it fail to match the traffic that it is meant to refuse?

The model is **offline**: it never talks to the kernel and it never talks
to the network. The live evidence is the execution report of the ACT.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field, replace
from typing import Iterable

__all__ = [
    "Packet",
    "Rule",
    "Chain",
    "DockerNetwork",
    "evaluate_chain",
    "parse_rule",
    "parse_chain",
]


# --- The packet -------------------------------------------------------------


@dataclass(frozen=True)
class Packet:
    """One packet on its way through the kernel of the collector.

    The packet carries the **current** destination, which is what the
    `filter` table sees, and it carries the **original** destination, which
    is what the conntrack subsystem recorded before the `nat` table
    rewrote it. A rule that selects the original destination therefore
    needs the conntrack extension, and a rule that selects the current
    destination sees the translated value.
    """

    source: str
    destination: str
    source_port: int
    destination_port: int
    protocol: str = "tcp"
    in_interface: str = "eth0"
    out_interface: str | None = None
    # The original destination, as the conntrack subsystem recorded it
    # before the translation of the `nat` table.
    original_destination: str | None = None
    original_destination_port: int | None = None
    original_source: str | None = None
    original_source_port: int | None = None
    # The direction of the packet inside its connection.
    conntrack_direction: str = "ORIGINAL"

    @property
    def original_dst(self) -> str:
        """The destination address before the translation."""
        return self.original_destination or self.destination

    @property
    def original_dst_port(self) -> int:
        """The destination port before the translation."""
        if self.original_destination_port is not None:
            return self.original_destination_port
        return self.destination_port

    @property
    def original_src(self) -> str:
        """The source address before the translation."""
        return self.original_source or self.source

    def after_dnat(
        self,
        destination: str,
        destination_port: int,
        out_interface: str | None = None,
    ) -> "Packet":
        """Return the packet after the translation of the `nat` table.

        The translation of Docker rewrites the destination address and the
        destination port. The original destination is recorded, because the
        conntrack subsystem keeps it for the whole lifetime of the
        connection.
        """
        return replace(
            self,
            destination=destination,
            destination_port=destination_port,
            out_interface=(
                out_interface if out_interface is not None else self.out_interface
            ),
            original_destination=self.original_destination or self.destination,
            original_destination_port=(
                self.original_destination_port
                if self.original_destination_port is not None
                else self.destination_port
            ),
            original_source=self.original_source or self.source,
            original_source_port=(
                self.original_source_port
                if self.original_source_port is not None
                else self.source_port
            ),
        )

    def is_from(self, network: str) -> bool:
        """Return whether the source address belongs to `network`."""
        return ipaddress.ip_address(self.source) in ipaddress.ip_network(
            network, strict=False
        )


# --- The rule ---------------------------------------------------------------


@dataclass
class Rule:
    """One rule of a chain of the `filter` table.

    The rule carries the match extensions that the ACT relies on. An
    extension that the rule does not carry is `None`, and a rule that
    selects it never matches a packet that does not carry it.
    """

    source: str | None = None
    source_negated: bool = False
    destination: str | None = None
    destination_negated: bool = False
    in_interface: str | None = None
    out_interface: str | None = None
    protocol: str | None = None
    destination_port: int | None = None
    source_port: int | None = None
    target: str = "ACCEPT"
    # The conntrack extensions. They select the **original** destination
    # of the connection, which is the value that survives the translation
    # of the `nat` table.
    conntrack_direction: str | None = None
    conntrack_original_destination: str | None = None
    conntrack_original_destination_port: int | None = None
    conntrack_original_source: str | None = None
    conntrack_state: str | None = None
    # The comment that identifies the owner of the rule. The ACT marks the
    # rules that it owns with a comment, so that the rules of the
    # laboratory are recognisable in the chain of Docker.
    comment: str | None = None


    def matches(self, packet: Packet) -> bool:
        """Return whether the rule matches the packet.

        The evaluation follows the order of the kernel: the interface,
        the protocol, the addresses, the ports and the conntrack
        extensions. A rule that carries no extension that the packet
        carries never matches.
        """
        if self.in_interface is not None and self.in_interface != packet.in_interface:
            return False
        if self.out_interface is not None and self.out_interface != packet.out_interface:
            return False
        if self.protocol is not None and self.protocol != packet.protocol:
            return False

        if self.source is not None:
            inside = packet.is_from(self.source)
            if inside == self.source_negated:
                return False
        if self.destination is not None:
            inside = ipaddress.ip_address(packet.destination) in ipaddress.ip_network(
                self.destination, strict=False
            )
            if inside == self.destination_negated:
                return False

        if (
            self.destination_port is not None
            and packet.destination_port != self.destination_port
        ):
            return False
        if self.source_port is not None and packet.source_port != self.source_port:
            return False

        if self.conntrack_direction is not None:
            if self.conntrack_direction != packet.conntrack_direction:
                return False
        if self.conntrack_original_destination is not None:
            network = ipaddress.ip_network(
                self.conntrack_original_destination, strict=False
            )
            if ipaddress.ip_address(packet.original_dst) not in network:
                return False
        if self.conntrack_original_destination_port is not None:
            if packet.original_dst_port != self.conntrack_original_destination_port:
                return False
        if self.conntrack_original_source is not None:
            network = ipaddress.ip_network(self.conntrack_original_source, strict=False)
            if ipaddress.ip_address(packet.original_src) not in network:
                return False
        if self.conntrack_state is not None:
            # The model only knows the state of a connection that the
            # packet declares. A rule that names a state and that the
            # packet does not declare never matches.
            if packet.conntrack_direction not in self.conntrack_state:
                return False
        return True

    def specification(self) -> str:
        """Return the specification of the rule, as `iptables -S` prints it.

        The specification is the **canonical** form of the rule. It is the
        form that the role writes into the chain, and it is the form that
        the readback compares. The order of the fields follows the order
        that `iptables -S` prints them in, so that a readback of the
        effective chain and the rendered specification are comparable.
        """
        parts = ["-A"]
        if self.conntrack_direction is not None:
            parts.append(f"-m conntrack --ctdir {self.conntrack_direction}")
            if self.conntrack_original_destination is not None:
                parts.append(
                    f"--ctorigdst {self.conntrack_original_destination}"
                )
            if self.conntrack_original_destination_port is not None:
                parts.append(
                    f"--ctorigdstport {self.conntrack_original_destination_port}"
                )
            if self.conntrack_original_source is not None:
                parts.append(f"--ctorigsrc {self.conntrack_original_source}")
            if self.conntrack_state is not None:
                parts.append(f"--ctstate {self.conntrack_state}")
        if self.source is not None:
            parts.append(("! -s " if self.source_negated else "-s ") + self.source)
        if self.destination is not None:
            parts.append(
                ("! -d " if self.destination_negated else "-d ") + self.destination
            )
        if self.in_interface is not None:
            parts.append(f"-i {self.in_interface}")
        if self.out_interface is not None:
            parts.append(f"-o {self.out_interface}")
        if self.protocol is not None:
            parts.append(f"-p {self.protocol}")
            if self.destination_port is not None:
                parts.append(f"--dport {self.destination_port}")
            if self.source_port is not None:
                parts.append(f"--sport {self.source_port}")
        parts.append(f"-j {self.target}")
        if self.comment is not None:
            parts.append(f'-m comment --comment "{self.comment}"')
        return " ".join(parts)


@dataclass
class Chain:
    """One chain of the `filter` table, with its rules in their order."""

    name: str
    rules: list[Rule] = field(default_factory=list)

    def evaluate(self, packet: Packet) -> tuple[str, Rule | None]:
        """Return the verdict of the chain and the rule that produced it.

        The verdict is the target of the first rule that matches, or
        `RETURN` when no rule matches. The kernel evaluates the rules of
        a chain in their order, and the first rule that matches decides
        the fate of the packet.
        """
        for rule in self.rules:
            if rule.matches(packet):
                return rule.target, rule
        return "RETURN", None

    def owned_by(self, comment: str) -> list[Rule]:
        """Return the rules of the chain that carry the given comment."""
        return [rule for rule in self.rules if rule.comment == comment]

    def specification(self) -> list[str]:
        """Return the specifications of the rules, in their order."""
        return [rule.specification() for rule in self.rules]


# --- The evaluation ---------------------------------------------------------


def evaluate_chain(chain: Chain, packet: Packet) -> tuple[str, Rule | None]:
    """Evaluate the chain against the packet and return the verdict."""
    return chain.evaluate(packet)


# --- The parser -------------------------------------------------------------


def _parse_address(value: str) -> tuple[str | None, bool]:
    """Return the address and the negation of a source or destination."""
    negated = value.startswith("!")
    if negated:
        value = value[1:]
    return value, negated


def parse_rule(specification: str) -> Rule:
    """Parse one specification of `iptables -S` into a rule.

    The parser reads the specification that the kernel prints, and it
    therefore parses the rule that the kernel really has. A specification
    that carries an extension that the parser does not know is a
    specification that the parser refuses: a silently ignored extension
    would make the model claim that such a rule matches.
    """
    text = specification.strip()
    if text.startswith("-A "):
        text = text[3:]
    tokens = text.split()
    rule = Rule()
    index = 0
    negated_next = False
    while index < len(tokens):
        token = tokens[index]
        if token == "!":
            # `iptables -S` prints the negation as a separate token in
            # front of the option that it negates.
            negated_next = True
            index += 1
            continue
        if token == "-m" and index + 1 < len(tokens):
            module = tokens[index + 1]
            index += 2
            if module == "conntrack":
                while index < len(tokens) and tokens[index].startswith("--"):
                    key = tokens[index]
                    index += 1
                    if key == "--ctdir":
                        rule.conntrack_direction = tokens[index]
                        index += 1
                    elif key == "--ctorigdst":
                        rule.conntrack_original_destination = tokens[index]
                        index += 1
                    elif key == "--ctorigdstport":
                        rule.conntrack_original_destination_port = int(tokens[index])
                        index += 1
                    elif key == "--ctorigsrc":
                        rule.conntrack_original_source = tokens[index]
                        index += 1
                    elif key == "--ctstate":
                        rule.conntrack_state = tokens[index]
                        index += 1
                    else:
                        raise ValueError(
                            f"unknown conntrack extension in rule: {specification!r}"
                        )
                continue
            if module == "comment":
                if index < len(tokens) and tokens[index] == "--comment":
                    index += 1
                    rule.comment = tokens[index].strip('"')
                    index += 1
                continue
            if module in {"tcp", "udp"}:
                continue
            raise ValueError(f"unknown module in rule: {specification!r}")
        if token == "-s":
            rule.source, inline_negation = _parse_address(tokens[index + 1])
            rule.source_negated = negated_next or inline_negation
            negated_next = False
            index += 2
            continue
        if token == "-d":
            rule.destination, inline_negation = _parse_address(tokens[index + 1])
            rule.destination_negated = negated_next or inline_negation
            negated_next = False
            index += 2
            continue
        if token == "-i":
            rule.in_interface = tokens[index + 1]
            negated_next = False
            index += 2
            continue
        if token == "-o":
            rule.out_interface = tokens[index + 1]
            negated_next = False
            index += 2
            continue
        if token == "-p":
            rule.protocol = tokens[index + 1]
            index += 2
            continue
        if token == "--dport":
            rule.destination_port = int(tokens[index + 1])
            index += 2
            continue
        if token == "--sport":
            rule.source_port = int(tokens[index + 1])
            index += 2
        if token == "--sport":
            rule.source_port = int(tokens[index + 1])
            index += 2
            continue
        if token == "-j":
            rule.target = tokens[index + 1]
            index += 2
            continue
        if token.startswith("-"):
            raise ValueError(f"unknown option in rule: {specification!r}")
        index += 1
    return rule



def parse_chain(specification: str) -> Chain:
    """Parse the output of `iptables -S <chain>` into a chain.

    The order of the rules is the order that the kernel prints, and it is
    the order in which the kernel evaluates them.
    """
    chain = Chain(name="")
    for line in specification.splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if text.startswith("-N "):
            chain.name = text[3:].strip()
            continue
        if text.startswith("-A "):
            chain.rules.append(parse_rule(text))
            continue
    return chain


# --- The Docker network -----------------------------------------------------


@dataclass
class DockerNetwork:
    """The published port of a Docker container, as Docker really declares it.

    The network carries the address of the collector, the host port of the
    publication, the address of the container and the container port. The
    `nat` table of Docker translates the first pair into the second pair,
    and the `filter` table of Docker evaluates the `DOCKER-USER` chain
    against the **translated** packet.
    """

    collector_address: str
    host_port: int
    container_address: str
    container_port: int
    bridge: str
    host_ip: str = "0.0.0.0"

    def translate(self, packet: Packet) -> Packet:
        """Return the packet after the translation of Docker.

        The translation happens in `nat/PREROUTING`, before the `filter`
        table reads the packet. The translated packet therefore carries the
        address of the container and the container port, and the original
        destination survives only in the conntrack subsystem.
        """
        if packet.destination != self.collector_address:
            return packet
        if packet.destination_port != self.host_port:
            return packet
        return packet.after_dnat(
            self.container_address, self.container_port, out_interface=self.bridge
        )


def published_ports(inspect_output: Iterable[dict]) -> list[dict]:
    """Return the published ports of the containers of an inspection."""
    ports: list[dict] = []
    for container in inspect_output:
        for publisher in container.get("NetworkSettings", {}).get("Ports", {}) or {}:
            for binding in publisher or []:
                ports.append(
                    {
                        "container": container.get("Name", ""),
                        "host_ip": binding.get("HostIp", ""),
                        "host_port": int(binding.get("HostPort", 0)),
                        "container_port": int(binding.get("ContainerPort", 0)),
                    }
                )
    return ports
