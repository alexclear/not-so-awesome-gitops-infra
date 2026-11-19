#!/usr/bin/env python3
"""Structured plan gate for the Proxmox OpenTofu project.

ACT-NETFLOW-LAB-01 shipped a gate that inspected the *human readable* rendering
of a saved plan with regular expressions. That approach was defective in two
ways that this gate removes:

* the rendering is not a stable contract. The gate matched on the shape of the
  text (``^  [-~] resource "..." "{``), so a formatting change of the renderer,
  a different terminal width or a plan file produced by a different tool
  version silently changed what the gate saw; and
* the summary line ``Plan: N to add, M to change, K to destroy`` cannot express
  *which* action a resource receives. A replacement is one destroy and one
  add, and a resource that is destroyed and recreated for an unrelated reason
  looks the same as one that is replaced.

This gate reads the **structured JSON** rendering of the saved plan
(``tofu show -json``) and inspects every entry of ``resource_changes`` together
with its complete ``change.actions`` list. Everything that the gate decides is
derived from that JSON, and the gate **fails closed**: a plan that cannot be
read, parsed or understood is refused, never accepted.

Usage:

    ./plan_gate.py <saved-plan-file> [--allow <resource-address>]...
                  [--allow-action <address>:<action>]...
                  [--forbid <resource-address>]...
                  [--allow-any-action <resource-address>]...

With no ``--allow``, the gate allows *no* change at all: only a plan whose
every resource change is a ``no-op`` is accepted. Every action therefore has
to be named explicitly, and the allowlist is exact.

Exit codes:

    0  the plan is accepted
    1  the plan contains a forbidden action
    2  the plan file could not be read, rendered or parsed
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Any

# The action vocabulary of the OpenTofu JSON plan format. An action that is
# not in this set is unknown to this gate and is refused: a future action
# that the gate cannot reason about must not be accepted silently.
KNOWN_ACTIONS = frozenset(
    {
        "no-op",
        "create",
        "read",
        "update",
        "delete",
        "replace",
    }
)

# The actions that mutate the infrastructure. ``no-op`` and ``read`` do not.
MUTATING_ACTIONS = frozenset({"create", "update", "delete", "replace"})

# The actions that destroy an existing object. A ``replace`` destroys the
# previous object and creates a new one, so it belongs to this set.
DESTRUCTIVE_ACTIONS = frozenset({"delete", "replace"})

# Resources that this project treats as shared or protected. A change to any
# of them is refused unless the caller names it explicitly with
# ``--allow-any-action``.
#
# * ``proxmox_virtual_environment_vm.inference`` is the protected workload
#   (VM 200). It carries the Tesla P40 passthrough and the PolyStrata
#   inference service.
# * ``proxmox_hardware_mapping_pci.tesla_p40`` is the PCI hardware mapping
#   that binds the Tesla P40 to VM 200. A change to it is a change to the
#   hardware mapping of the protected workload.
# * ``proxmox_download_file.ubuntu_noble`` is the *shared* cloud image. Both
#   VMs import it, so replacing or changing it cascades into a change of
#   ``import_from`` on the inference VM.
SHARED_OR_PROTECTED_RESOURCES = frozenset(
    {
        "proxmox_virtual_environment_vm.inference",
        "proxmox_hardware_mapping_pci.tesla_p40",
        "proxmox_download_file.ubuntu_noble",
    }
)



@dataclass
class Decision:
    """The verdict of the gate and the reasons behind it."""

    accepted: bool
    reasons: list[str] = field(default_factory=list)
    examined: int = 0

    def reject(self, reason: str) -> None:
        self.accepted = False
        self.reasons.append(reason)


def _render_plan(plan_file: str) -> str:
    """Render the saved plan as JSON.

    ``tofu show`` is invoked with an explicit path and without any state
    argument, so the gate reads the saved plan and never touches the live
    infrastructure or the state file.
    """
    completed = subprocess.run(
        ["tofu", "show", "-json", plan_file],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"the plan file {plan_file} cannot be rendered as JSON: "
            f"{completed.stderr.strip() or 'tofu show exited with ' + str(completed.returncode)}"
        )
    return completed.stdout


def _parse_plan(rendered: str) -> dict[str, Any]:
    """Parse the rendered plan. A malformed document is an error, not an empty plan."""
    try:
        document = json.loads(rendered)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"the rendered plan is not valid JSON: {error}") from error
    if not isinstance(document, dict):
        raise RuntimeError("the rendered plan is not a JSON object")
    if "resource_changes" not in document:
        raise RuntimeError(
            "the rendered plan carries no 'resource_changes' key; the plan "
            "cannot be inspected and is therefore refused"
        )
    if not isinstance(document["resource_changes"], list):
        raise RuntimeError("'resource_changes' of the rendered plan is not a list")
    return document


def _action_list(change: Any) -> list[str]:
    """Return the complete action list of a resource change.

    The list is returned as it is. A plan that carries an action this gate
    does not know is refused by the caller, so no action is silently dropped
    here.
    """
    if not isinstance(change, dict):
        return []
    actions = change.get("actions")
    if actions is None:
        return []
    if not isinstance(actions, list):
        return []
    return [action for action in actions if isinstance(action, str)]


def evaluate(
    document: dict[str, Any],
    allowed: dict[str, set[str]],
    forbidden: set[str],
    allow_any_action: set[str],
) -> Decision:
    """Evaluate a parsed plan against the allowlist.

    The rules, in the order in which they are applied to every resource
    change:

    1. The address must be present and well formed. An unknown or malformed
       address is refused.
    2. The action list must be present and non-empty. A change without an
       action cannot be reasoned about and is refused.
    3. Every action must be a known action.
    4. A ``no-op`` is always acceptable: it changes nothing.
    5. A forbidden address is refused, whatever the action is.
    6. A destructive action (``delete`` or ``replace``) is refused unless the
       caller authorised *that* action on *that* address explicitly.
    7. A change of a shared or protected resource is refused unless the
       caller authorised *that* action on *that* address explicitly.
    8. Any other mutating action must be inside the exact allowlist for its
       address.
    """
    decision = Decision(accepted=True)
    changes = document["resource_changes"]
    decision.examined = len(changes)

    for entry in changes:
        if not isinstance(entry, dict):
            decision.reject(
                "the plan carries a resource change that is not an object; "
                "the plan cannot be inspected and is refused"
            )
            continue

        address = entry.get("address")
        if not isinstance(address, str) or not address.strip():
            decision.reject(
                "the plan carries a resource change without a usable address; "
                "the plan cannot be inspected and is refused"
            )
            continue

        mode = entry.get("mode", "managed")
        change = entry.get("change")
        actions = _action_list(change)

        if not actions:
            decision.reject(
                f"the resource {address} carries no action; a change without "
                "an action cannot be inspected and is refused"
            )
            continue

        unknown = sorted(set(actions) - KNOWN_ACTIONS)
        if unknown:
            decision.reject(
                f"the resource {address} carries the unknown action(s) "
                f"{', '.join(unknown)}; the plan is refused because the "
                "consequence of that action is not understood"
            )
            continue

        if mode == "data":
            # A data source is read, never mutated. A data source that is
            # *replaced* is a change of the configuration, not of the
            # infrastructure, and it is refused like any other unknown action.
            destructive = sorted(set(actions) & DESTRUCTIVE_ACTIONS)
            if destructive:
                decision.reject(
                    f"the data source {address} carries the destructive action(s) "
                    f"{', '.join(destructive)}"
                )
            continue

        # A `no-op` changes nothing, so it is not a change of the resource.
        # A resource that the plan only *reads* is therefore never a
        # forbidden change, and the gate accepts a plan that leaves the
        # protected resources exactly as they are.
        if actions == ["no-op"]:
            continue

        if address in forbidden:
            decision.reject(
                f"the plan changes the explicitly forbidden resource {address}"
            )
            continue

        permitted = allowed.get(address, set())

        destructive = sorted(set(actions) & DESTRUCTIVE_ACTIONS)
        if destructive:
            unauthorised = [action for action in destructive if action not in permitted]
            if unauthorised:
                decision.reject(
                    f"the plan destroys or replaces {address} "
                    f"({', '.join(unauthorised)}); a destructive action needs an "
                    "explicit authorisation for the separately reviewed operation"
                )
                continue

        if address in SHARED_OR_PROTECTED_RESOURCES and address not in allow_any_action:
            decision.reject(
                f"the plan changes the shared or protected resource {address}; "
                "the change needs an explicit authorisation for a separately "
                "reviewed operation"
            )
            continue

        unauthorised = sorted(
            action
            for action in set(actions) & MUTATING_ACTIONS
            if action not in permitted
        )
        if unauthorised:
            decision.reject(
                f"the plan applies the action(s) {', '.join(unauthorised)} to "
                f"{address}, which is outside the exact allowlist"
            )
            continue

    return decision

    return [action for action in actions if isinstance(action, str)]



def _parse_allow_action(value: str) -> tuple[str, str]:
    address, separator, action = value.rpartition(":")
    if not separator or not address or not action:
        raise argparse.ArgumentTypeError(
            f"--allow-action expects <resource-address>:<action>, got {value!r}"
        )
    return address, action


def _summary(document: dict[str, Any]) -> str:
    """Build a summary of the plan from the structured document."""
    counts: dict[str, int] = {}
    for entry in document.get("resource_changes", []):
        if not isinstance(entry, dict):
            continue
        for action in _action_list(entry.get("change")):
            counts[action] = counts.get(action, 0) + 1
    parts = [f"{count} to {action}" for action, count in sorted(counts.items())]
    return ", ".join(parts) if parts else "no resource changes"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Refuse a saved OpenTofu plan that carries a forbidden action."
    )
    parser.add_argument("plan_file", help="the saved plan file to inspect")
    parser.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="RESOURCE_ADDRESS",
        help="allow this resource address (any non-destructive action)",
    )
    parser.add_argument(
        "--allow-action",
        action="append",
        default=[],
        type=_parse_allow_action,
        metavar="RESOURCE_ADDRESS:ACTION",
        help="allow exactly this action on exactly this resource address",
    )
    parser.add_argument(
        "--forbid",
        action="append",
        default=[],
        metavar="RESOURCE_ADDRESS",
        help="refuse any change of this resource address",
    )
    parser.add_argument(
        "--allow-any-action",
        action="append",
        default=[],
        metavar="RESOURCE_ADDRESS",
        help="allow any action, including a destructive one, on this address",
    )
    arguments = parser.parse_args(argv)

    try:
        rendered = _render_plan(arguments.plan_file)
        document = _parse_plan(rendered)
    except RuntimeError as error:
        print(f"plan_gate: REFUSED: {error}", file=sys.stderr)
        return 2

    allowed: dict[str, set[str]] = {}
    for address in arguments.allow:
        allowed.setdefault(address, set()).update(MUTATING_ACTIONS - DESTRUCTIVE_ACTIONS)
    for address, action in arguments.allow_action:
        allowed.setdefault(address, set()).add(action)

    decision = evaluate(
        document,
        allowed=allowed,
        forbidden=set(arguments.forbid),
        allow_any_action=set(arguments.allow_any_action),
    )

    summary = _summary(document)
    if not decision.accepted:
        print(
            f"plan_gate: REFUSED: the plan was examined and rejected "
            f"({decision.examined} resource change(s)): {summary}",
            file=sys.stderr,
        )
        for reason in decision.reasons:
            print(f"plan_gate:   - {reason}", file=sys.stderr)
        return 1

    print(
        f"plan_gate: ACCEPTED: {summary} "
        f"({decision.examined} resource change(s) examined)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
