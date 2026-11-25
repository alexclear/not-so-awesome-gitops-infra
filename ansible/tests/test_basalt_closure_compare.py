#!/usr/bin/env python3
"""The behavioural tests of the comparison generator.

The predecessor's ``compare.py`` did not enforce the contract its own
docstring described: it accepted any arm set, it compared medians rather
than repetitions, it published rejected cold cells, and it exited zero
whatever it produced.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "basalt", "files")
sys.path.insert(0, FILES)

import compare  # noqa: E402

SUITE = "suite-sha-256"


def run(repetition, status="ok", new_tokens=1000, request_hash="h0",
        mode="COLD_PREFILL", completion=800, case="PP512", accepted=True):
    cell = {
        "case": case,
        "mode": mode,
        "cold_validation": {"accepted": accepted, "reasons": [] if accepted else ["x"]},
        "runs": [],
    }
    for index in range(3):
        cell["runs"].append({
            "repetition": index,
            "status": status,
            "request_sha256": "%s-%d" % (request_hash, index),
            "newly_processed_tokens": new_tokens,
            "prompt_tokens": new_tokens,
            "cached_tokens": 0,
            "completion_tokens": completion,
            "ttft_s": 1.5,
            "e2e_s": 2.5,
            "engine_decode_tps": 100.0,
            "finish_reason": "stop",
        })
    return cell


def payload(label, cells, suite=SUITE):
    return {"label": label, "suite_sha256": suite, "suite_version": "v2",
            "results": cells}


class TestTheContract(unittest.TestCase):
    """The contract the comparison enforces."""

    def setUp(self):
        self.left = payload("basalt", [run(0)])
        self.right = payload("strata", [run(0)])

    def test_a_valid_pair_is_compared(self):
        report = compare.build({"basalt": self.left, "strata": self.right},
                               ("basalt", "strata"), [])
        self.assertEqual(report["corresponding_request_pairs"], 3)

    def test_an_empty_arm_set_is_refused(self):
        with self.assertRaises(compare.ComparisonError):
            compare.build({}, ("basalt", "strata"), [])

    def test_a_missing_arm_is_refused(self):
        with self.assertRaises(compare.ComparisonError):
            compare.build({"basalt": self.left}, ("basalt", "strata"), [])

    def test_a_different_suite_is_refused(self):
        other = payload("strata", [run(0)], suite="another-suite")
        with self.assertRaises(compare.ComparisonError):
            compare.build({"basalt": self.left, "strata": other},
                          ("basalt", "strata"), [])

    def test_a_missing_mandatory_case_is_refused(self):
        other = payload("strata", [run(0, case="PP1024")])
        with self.assertRaises(compare.ComparisonError):
            compare.build({"basalt": self.left, "strata": other},
                          ("basalt", "strata"), ["PP512"])

    def test_a_duplicate_case_is_refused(self):
        other = payload("strata", [run(0), run(0)])
        with self.assertRaises(compare.ComparisonError):
            compare.build({"basalt": self.left, "strata": other},
                          ("basalt", "strata"), [])

    def test_a_failed_mandatory_request_is_refused(self):
        """A failed request must not be silently discarded."""
        other = payload("strata", [run(0, status="error")])
        with self.assertRaises(compare.ComparisonError):
            compare.build({"basalt": self.left, "strata": other},
                          ("basalt", "strata"), ["PP512"])

    def test_a_mismatching_request_hash_is_refused(self):
        other = payload("strata", [run(0, request_hash="different")])
        with self.assertRaises(compare.ComparisonError):
            compare.build({"basalt": self.left, "strata": other},
                          ("basalt", "strata"), [])

    def test_a_non_finite_measurement_is_refused(self):
        left = payload("basalt", [run(0)])
        left["results"][0]["runs"][0]["newly_processed_tokens"] = float("inf")
        with self.assertRaises(compare.ComparisonError):
            compare.build({"basalt": left, "strata": self.right},
                          ("basalt", "strata"), [])

    def test_a_rejected_cold_cell_is_not_in_the_verified_table(self):
        """The cell is absent for the arm that rejected it."""
        other = payload("strata", [run(0, accepted=False)])
        report = compare.build({"basalt": self.left, "strata": other},
                               ("basalt", "strata"), [])
        self.assertEqual(len(report["rejected_cold_cells"]), 1)
        row = [r for r in report["verified_cold_prefill"] if r["case"] == "PP512"][0]
        self.assertNotIn("strata", row["engines"])
        self.assertIn("basalt", row["engines"])
        self.assertIn("strata", row["rejected_in"])

    def test_a_cell_rejected_by_every_arm_is_absent_from_the_table(self):
        left = payload("basalt", [run(0, accepted=False)])
        right = payload("strata", [run(0, accepted=False)])
        report = compare.build({"basalt": left, "strata": right},
                               ("basalt", "strata"), [])
        names = [row["case"] for row in report["verified_cold_prefill"]]
        self.assertNotIn("PP512", names)


class TestPerRepetition(unittest.TestCase):
    """The comparison is made per repetition."""

    def setUp(self):
        self.left = payload("basalt", [run(0)])
        self.right = payload("strata", [run(0)])

    def test_a_median_that_hides_a_repetition_is_not_comparable(self):
        """Two of three repetitions agree; the third does not.

        The medians are identical, so a median-based comparison would
        call the cell comparable. The per-repetition comparison must not.
        """
        left = payload("basalt", [run(0)])
        right = payload("strata", [run(0)])
        right["results"][0]["runs"][2]["newly_processed_tokens"] = 100
        report = compare.build({"basalt": left, "strata": right},
                               ("basalt", "strata"), [])
        row = report["verified_cold_prefill"][0]
        self.assertFalse(row["comparable"])
        self.assertGreater(row["new_work_spread"], 0.05)

    def test_the_comparability_is_per_repetition(self):
        report = compare.build({"basalt": self.left, "strata": self.right},
                               ("basalt", "strata"), [])
        row = report["verified_cold_prefill"][0]
        self.assertEqual(len(row["per_repetition"]), 3)
        self.assertTrue(row["comparable"])

    def test_the_sustained_classification_is_per_repetition(self):
        report = compare.build({"basalt": self.left, "strata": self.right},
                               ("basalt", "strata"), [])
        decode = [row for row in report["sustained_decode"]
                  if row["case"] == "PP512"]
        self.assertEqual(decode, [])


class TestTheCLI(unittest.TestCase):
    """The comparison's exit code."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="basalt-compare-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, name, payload_value):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(payload_value, handle)
        return path

    def test_an_invalid_comparison_exits_non_zero(self):
        left = self.write("left.json", payload("basalt", [run(0)]))
        right = self.write("right.json", payload("strata", [run(0, status="error")]))
        output = os.path.join(self.tmp, "out.json")
        code = compare.main(["--result", "basalt=" + left,
                              "--result", "strata=" + right,
                              "--mandatory-case", "PP512",
                              "--output", output])
        self.assertNotEqual(code, 0)
        with open(output, "r", encoding="utf-8") as handle:
            report = json.load(handle)
        self.assertFalse(report["valid"])

    def test_a_valid_comparison_exits_zero(self):
        left = self.write("left.json", payload("basalt", [run(0)]))
        right = self.write("right.json", payload("strata", [run(0)]))
        output = os.path.join(self.tmp, "out.json")
        code = compare.main(["--result", "basalt=" + left,
                              "--result", "strata=" + right,
                              "--mandatory-case", "PP512",
                              "--output", output])
        self.assertEqual(code, 0)
        with open(output, "r", encoding="utf-8") as handle:
            report = json.load(handle)
        self.assertTrue(report["valid"])

    def test_the_prefix_reuse_figures_are_not_published_as_ttft(self):
        left = self.write("left.json", payload("basalt", [run(0, mode="WARM_EXACT_REUSE",
                                                              case="WARM_REUSE_16K")]))
        right = self.write("right.json", payload("strata", [run(0, mode="WARM_EXACT_REUSE",
                                                               case="WARM_REUSE_16K")]))
        output = os.path.join(self.tmp, "out.json")
        compare.main(["--result", "basalt=" + left,
                      "--result", "strata=" + right, "--output", output])
        with open(output, "r", encoding="utf-8") as handle:
            report = json.load(handle)
        self.assertIn("prefix_reuse", report)
        row = report["prefix_reuse"][0]
        self.assertEqual(row["engines"]["basalt"]["mode"], "WARM_EXACT_REUSE")
        self.assertIn("E2E-like", report["rules"]["prefix_reuse"])


if __name__ == "__main__":
    unittest.main()
