#!/usr/bin/env python3
"""The negative controls of the structured plan gate.

Every control is an **isolated fixture**: a synthetic plan document that is
fed to the evaluation function of the gate directly. No OpenTofu plan is
created, no plan is applied, and no state file is read or written. The
fixtures therefore prove the decision logic of the gate without touching the
live infrastructure in any way.

Run:

    python3 -m unittest discover -s pve-opentofu-ubuntu/tests -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import plan_gate  # noqa: E402


def _change(address: str, actions: list[str], mode: str = "managed") -> dict:
    """Build one entry of the ``resource_changes`` list of a plan."""
    return {
        "address": address,
        "mode": mode,
        "type": address.split(".")[0],
        "name": address.split(".")[-1],
        "change": {"actions": actions, "before": None, "after": None},
    }


def _plan(changes: list[dict]) -> dict:
    """Build a minimal but complete plan document."""
    return {
        "format_version": "1.2",
        "terraform_version": "1.11.8",
        "resource_changes": changes,
    }


class PlanGateTest(unittest.TestCase):
    """The controls of the structured plan gate."""

    def evaluate(self, changes, **kwargs):
        parameters = {
            "allowed": {},
            "forbidden": set(),
            "allow_any_action": set(),
        }
        parameters.update(kwargs)
        return plan_gate.evaluate(_plan(changes), **parameters)

    # --- The positive controls ---------------------------------------------

    def test_a_no_op_plan_is_accepted(self):
        decision = self.evaluate(
            [_change("proxmox_virtual_environment_vm.flow_collector", ["no-op"])]
        )
        self.assertTrue(decision.accepted, decision.reasons)

    def test_an_explicitly_allowed_update_is_accepted(self):
        decision = self.evaluate(
            [_change("proxmox_virtual_environment_vm.flow_collector", ["update"])],
            allowed={"proxmox_virtual_environment_vm.flow_collector": {"update"}},
        )
        self.assertTrue(decision.accepted, decision.reasons)

    def test_an_explicitly_allowed_creation_is_accepted(self):
        decision = self.evaluate(
            [_change("terraform_data.flow_collector_cloud_image_provenance", ["create"])],
            allowed={
                "terraform_data.flow_collector_cloud_image_provenance": {"create"}
            },
        )
        self.assertTrue(decision.accepted, decision.reasons)

    def test_a_replacement_is_accepted_only_with_an_explicit_authorisation(self):
        """A destructive action is possible, but only when it is authorised."""
        decision = self.evaluate(
            [_change("proxmox_virtual_environment_vm.flow_collector", ["delete", "create"])],
            allowed={
                "proxmox_virtual_environment_vm.flow_collector": {"delete", "create"}
            },
            allow_any_action={"proxmox_virtual_environment_vm.flow_collector"},
        )
        self.assertTrue(decision.accepted, decision.reasons)


    # --- The negative controls ---------------------------------------------

    def test_an_unrelated_resource_creation_is_refused(self):
        """A resource that is not in the allowlist must be refused."""
        decision = self.evaluate(
            [_change("proxmox_virtual_environment_vm.somebody_else", ["create"])]
        )
        self.assertFalse(decision.accepted)
        self.assertTrue(
            any("outside the exact allowlist" in reason for reason in decision.reasons),
            decision.reasons,
        )

    def test_a_change_to_a_non_vm_resource_is_refused(self):
        """A non-VM resource outside the allowlist must be refused."""
        decision = self.evaluate(
            [_change("proxmox_virtual_environment_file.something", ["update"])]
        )
        self.assertFalse(decision.accepted)

    def test_a_deletion_is_refused(self):
        """A deletion is refused even for an otherwise allowed address."""
        decision = self.evaluate(
            [_change("proxmox_virtual_environment_vm.flow_collector", ["delete"])],
            allowed={"proxmox_virtual_environment_vm.flow_collector": {"update"}},
        )
        self.assertFalse(decision.accepted)
        self.assertTrue(
            any("destroys or replaces" in reason for reason in decision.reasons),
            decision.reasons,
        )

    def test_a_replacement_is_refused(self):
        """A replacement is refused even for an otherwise allowed address."""
        decision = self.evaluate(
            [_change("proxmox_virtual_environment_vm.flow_collector", ["delete", "create"])],
            allowed={"proxmox_virtual_environment_vm.flow_collector": {"update"}},
        )
        self.assertFalse(decision.accepted)
        self.assertTrue(
            any("destroys or replaces" in reason for reason in decision.reasons),
            decision.reasons,
        )

    def test_a_change_to_the_inference_vm_is_refused(self):
        """VM 200 is protected: any change to it is refused."""
        decision = self.evaluate(
            [_change("proxmox_virtual_environment_vm.inference", ["update"])],
            allowed={"proxmox_virtual_environment_vm.inference": {"update"}},
        )
        self.assertFalse(decision.accepted)
        self.assertTrue(
            any("shared or protected" in reason for reason in decision.reasons),
            decision.reasons,
        )

    def test_a_change_to_the_pci_mapping_is_refused(self):
        """A change to the PCI hardware mapping of VM 200 is refused."""
        decision = self.evaluate(
            [_change("proxmox_hardware_mapping_pci.tesla_p40", ["update"])],
            allowed={"proxmox_hardware_mapping_pci.tesla_p40": {"update"}},
        )
        self.assertFalse(decision.accepted)

    def test_a_change_to_the_shared_image_is_refused(self):
        """A change to the shared cloud image is refused."""
        decision = self.evaluate(
            [_change("proxmox_download_file.ubuntu_noble", ["update"])],
            allowed={"proxmox_download_file.ubuntu_noble": {"update"}},
        )
        self.assertFalse(decision.accepted)

    def test_a_forbidden_address_is_refused_even_when_allowed(self):
        """An explicitly forbidden address wins over the allowlist."""
        decision = self.evaluate(
            [_change("proxmox_virtual_environment_vm.inference", ["update"])],
            allowed={"proxmox_virtual_environment_vm.inference": {"update"}},
            forbidden={"proxmox_virtual_environment_vm.inference"},
        )
        self.assertFalse(decision.accepted)

    def test_a_forbidden_address_that_is_only_read_is_accepted(self):
        """A resource that the plan only reads is not a forbidden change."""
        decision = self.evaluate(
            [_change("proxmox_virtual_environment_vm.inference", ["no-op"])],
            forbidden={"proxmox_virtual_environment_vm.inference"},
        )
        self.assertTrue(decision.accepted, decision.reasons)

    def test_a_missing_summary_is_refused(self):
        """A plan without the 'resource_changes' key cannot be inspected."""
        with self.assertRaises(RuntimeError) as context:
            plan_gate._parse_plan(json.dumps({"format_version": "1.2"}))
        self.assertIn("resource_changes", str(context.exception))

    def test_a_malformed_plan_document_is_refused(self):
        """A document that is not JSON is refused, not treated as empty."""
        with self.assertRaises(RuntimeError):
            plan_gate._parse_plan("{ this is not json")

    def test_a_plan_that_is_not_an_object_is_refused(self):
        with self.assertRaises(RuntimeError):
            plan_gate._parse_plan("[1, 2, 3]")

    def test_a_change_without_an_action_is_refused(self):
        """A change without an action cannot be reasoned about."""
        decision = self.evaluate(
            [{"address": "proxmox_virtual_environment_vm.flow_collector", "mode": "managed"}]
        )
        self.assertFalse(decision.accepted)
        self.assertTrue(
            any("carries no action" in reason for reason in decision.reasons),
            decision.reasons,
        )

    def test_a_change_without_an_address_is_refused(self):
        decision = self.evaluate(
            [{"mode": "managed", "change": {"actions": ["create"]}}]
        )
        self.assertFalse(decision.accepted)

    def test_an_unknown_action_is_refused(self):
        """An action that the gate does not know must not be accepted."""
        decision = self.evaluate(
            [_change("proxmox_virtual_environment_vm.flow_collector", ["teleport"])],
            allowed={"proxmox_virtual_environment_vm.flow_collector": {"teleport"}},
        )
        self.assertFalse(decision.accepted)
        self.assertTrue(
            any("unknown action" in reason for reason in decision.reasons),
            decision.reasons,
        )

    def test_a_data_source_that_is_replaced_is_refused(self):
        decision = self.evaluate(
            [_change("proxmox_file.ubuntu_noble_cloud_image", ["delete", "create"], mode="data")]
        )
        self.assertFalse(decision.accepted)

    def test_a_no_op_data_source_is_accepted(self):
        decision = self.evaluate(
            [_change("proxmox_file.ubuntu_noble_cloud_image", ["read"], mode="data")]
        )
        self.assertTrue(decision.accepted, decision.reasons)


if __name__ == "__main__":
    unittest.main()
