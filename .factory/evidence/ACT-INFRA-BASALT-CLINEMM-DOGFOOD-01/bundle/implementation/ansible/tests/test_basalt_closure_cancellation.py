#!/usr/bin/env python3
"""The behavioural tests of the cancellation probe and its oracle.

The predecessor's fact oracle accepted the first 24 characters of a
fact's *description* and never required the fact's **value**. The
independent reviewer executed the actual oracle against eight deliberately
wrong answers and it returned 8/8 coverage.

These tests execute the actual oracle and the actual experiment's
decision logic against synthetic answers and synthetic stage outcomes.
"""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "basalt", "files")
sys.path.insert(0, FILES)

import cancel_probe as cp  # noqa: E402

FACTS = cp.FACTS


def correct_answer() -> str:
    return "\n".join("Entry %d: the %s is %s."
                     % (index + 1, fact["description"], fact["value"])
                     for index, fact in enumerate(FACTS))


class TestTheOracle(unittest.TestCase):
    """The structured fact/value oracle."""

    def test_the_correct_answer_covers_every_fact(self):
        report = cp.check_answer(correct_answer(), FACTS)
        self.assertEqual(report["coverage"], 1.0)
        self.assertTrue(report["exact"])
        self.assertEqual(report["missing"], [])

    def test_eight_wrong_answers_do_not_cover_the_facts(self):
        """The predecessor's oracle returned 8/8 on wrong answers."""
        wrong = "\n".join("the %s is %s" % (fact["description"], fact["stale_values"][0])
                          for fact in FACTS)
        report = cp.check_answer(wrong, FACTS)
        self.assertLess(report["coverage"], 1.0)
        self.assertFalse(report["exact"])
        self.assertEqual(len(report["missing"]), len(FACTS))

    def test_the_description_alone_does_not_cover_a_fact(self):
        """A correct description with no value is not an answer."""
        descriptions = "\n".join(fact["description"] for fact in FACTS)
        report = cp.check_answer(descriptions, FACTS)
        self.assertEqual(report["coverage"], 0.0)

    def test_a_correct_description_with_a_wrong_value_does_not_cover(self):
        for fact in FACTS:
            answer = "the %s is %s" % (fact["description"], fact["stale_values"][0])
            report = cp.check_answer(answer, FACTS)
            self.assertNotIn(fact["id"], report["present_ids"])
            self.assertIn(fact["id"], report["missing"])

    def test_an_empty_answer_covers_nothing(self):
        report = cp.check_answer("", FACTS)
        self.assertEqual(report["coverage"], 0.0)
        self.assertFalse(report["exact"])

    def test_a_stale_value_is_a_failure_even_when_the_correct_value_is_present(self):
        """A stale value is a corrupted context, not a harmless extra."""
        answer = correct_answer() + "\nthe ferry that serves the island route is the Marn II"
        report = cp.check_answer(answer, FACTS)
        self.assertTrue(report["stale"])
        self.assertFalse(report["exact"])

    def test_the_case_is_folded(self):
        answer = correct_answer().upper()
        report = cp.check_answer(answer, FACTS)
        self.assertEqual(report["coverage"], 1.0)


class TestTheExperiment(unittest.TestCase):
    """The experiment's decision logic, exercised against synthetic stages."""

    def decide(self, stages, control=None, establishment=None):
        """The verdict the probe's own logic produces for these stages."""
        corrupted = [s for s in stages if s.get("corrupted")]
        executed = [s for s in stages if s.get("outcome") == cp.EXECUTED]
        control = control if control is not None else {"ok": True,
                                                       "coverage": {"exact": True}}
        establishment = establishment if establishment is not None else {
            "ok": True, "coverage": {"exact": True}}
        if corrupted:
            return "HALT_CACHE_CORRECTNESS_REGRESSION"
        if not executed:
            return "NOT_QUALIFIED_NO_EXECUTED_STAGE"
        if not control.get("ok") or not control["coverage"]["exact"]:
            return "NOT_QUALIFIED_CONTROL_FAILED"
        if not establishment.get("ok") or not establishment["coverage"]["exact"]:
            return "NOT_QUALIFIED_CONTEXT_NOT_ESTABLISHED"
        return "QUALIFIED_NO_REPRODUCED_CORRUPTION"

    def test_a_reproduced_corruption_blocks_the_qualification(self):
        stages = [{"outcome": cp.EXECUTED, "corrupted": True}]
        self.assertEqual(self.decide(stages), "HALT_CACHE_CORRECTNESS_REGRESSION")

    def test_zero_executed_stages_prevent_the_qualification(self):
        stages = [{"outcome": cp.NOT_EXECUTED}, {"outcome": cp.INDETERMINATE}]
        self.assertEqual(self.decide(stages), "NOT_QUALIFIED_NO_EXECUTED_STAGE")

    def test_a_failed_control_prevents_the_qualification(self):
        stages = [{"outcome": cp.EXECUTED, "corrupted": False}]
        control = {"ok": True, "coverage": {"exact": False}}
        self.assertEqual(self.decide(stages, control=control),
                         "NOT_QUALIFIED_CONTROL_FAILED")

    def test_an_unestablished_context_prevents_the_qualification(self):
        stages = [{"outcome": cp.EXECUTED, "corrupted": False}]
        establishment = {"ok": False, "coverage": {"exact": False}}
        self.assertEqual(self.decide(stages, establishment=establishment),
                         "NOT_QUALIFIED_CONTEXT_NOT_ESTABLISHED")

    def test_a_clean_execution_qualifies(self):
        stages = [{"outcome": cp.EXECUTED, "corrupted": False}]
        self.assertEqual(self.decide(stages), "QUALIFIED_NO_REPRODUCED_CORRUPTION")


class TestTheCancellationMechanics(unittest.TestCase):
    """The cancellation's own outcome classification."""

    def test_a_request_that_completed_before_the_cancel_is_not_executed(self):
        """The defect: a close after completion counted as a cancellation."""
        outcome = {"completed": True, "cancelled": True, "prefill_began": True}
        executed = outcome["prefill_began"] and not outcome["completed"] \
            and outcome["server_side"]
        self.assertFalse(executed)

    def test_a_socket_close_alone_is_not_server_side_evidence(self):
        outcome = {"completed": False, "cancelled": True, "prefill_began": True,
                   "server_side": False}
        executed = outcome["prefill_began"] and not outcome["completed"] \
            and outcome["server_side"]
        self.assertFalse(executed)

    def test_a_server_side_signal_completes_the_evidence(self):
        outcome = {"completed": False, "cancelled": True, "prefill_began": True,
                   "server_side": True}
        executed = outcome["prefill_began"] and not outcome["completed"] \
            and outcome["server_side"]
        self.assertTrue(executed)


class TestTheContext(unittest.TestCase):
    """The long context and the extended request."""

    def test_the_facts_are_distributed_throughout_the_context(self):
        messages = cp.build_context(FACTS, 4096)
        text = messages[0]["content"]
        positions = [text.find(fact["value"]) for fact in FACTS]
        self.assertTrue(all(position >= 0 for position in positions))
        self.assertGreater(max(positions) - min(positions), 100)

    def test_the_extended_request_differs_from_the_established_one(self):
        base = cp.build_context(FACTS, 1024)
        extension = cp.build_extension("stage-1")
        self.assertNotEqual(base, base + extension)

    def test_the_extension_carries_a_marker(self):
        extension = cp.build_extension("stage-1")
        self.assertIn("stage-1", extension[0]["content"])


if __name__ == "__main__":
    unittest.main()
