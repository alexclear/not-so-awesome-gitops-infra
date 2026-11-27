#!/usr/bin/env python3
"""The behavioural tests of the readiness timeout hardening.

The effective readiness timeout must be finite, positive and bounded, and
every unusable value must be **rejected loudly** rather than silently
replaced by the upstream default. The predecessor's patch fell back to
the default for everything it could not parse, and it accepted an
infinity, which made the readiness budget unbounded.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "basalt", "files")
sys.path.insert(0, FILES)

import basalt_ready_patch as patch  # noqa: E402

SOURCE = "import os\n\nENGINE_READY_S = 900.0\n\n\ndef other():\n    return 1\n"


class TestTheBudget(unittest.TestCase):
    """The resolution of the effective budget."""

    def test_the_absence_of_a_value_uses_the_upstream_default(self):
        self.assertEqual(patch.resolve_ready_seconds(None), 900.0)

    def test_a_valid_value_is_used(self):
        self.assertEqual(patch.resolve_ready_seconds("1200"), 1200.0)

    def test_an_empty_value_is_rejected(self):
        with self.assertRaises(patch.ReadyBudgetError):
            patch.resolve_ready_seconds("")

    def test_a_whitespace_value_is_rejected(self):
        with self.assertRaises(patch.ReadyBudgetError):
            patch.resolve_ready_seconds("   ")

    def test_an_invalid_string_is_rejected(self):
        for value in ("abc", "90s", "9 0", "--5", "1,2"):
            with self.assertRaises(patch.ReadyBudgetError):
                patch.resolve_ready_seconds(value)

    def test_zero_is_rejected(self):
        for value in ("0", "0.0", "-0", 0, 0.0):
            with self.assertRaises(patch.ReadyBudgetError):
                patch.resolve_ready_seconds(value)

    def test_a_negative_value_is_rejected(self):
        for value in ("-1", "-0.5", -1, -0.5):
            with self.assertRaises(patch.ReadyBudgetError):
                patch.resolve_ready_seconds(value)

    def test_nan_is_rejected(self):
        for value in ("nan", "NaN", float("nan")):
            with self.assertRaises(patch.ReadyBudgetError):
                patch.resolve_ready_seconds(value)

    def test_an_infinity_is_rejected(self):
        for value in ("inf", "-inf", "Infinity", float("inf"), float("-inf")):
            with self.assertRaises(patch.ReadyBudgetError):
                patch.resolve_ready_seconds(value)

    def test_a_value_outside_the_approved_range_is_rejected(self):
        for value in ("0.5", "86401", "1000000"):
            with self.assertRaises(patch.ReadyBudgetError):
                patch.resolve_ready_seconds(value)

    def test_the_boundaries_are_accepted(self):
        self.assertEqual(patch.resolve_ready_seconds(str(patch.MIN_READY_S)),
                         patch.MIN_READY_S)
        self.assertEqual(patch.resolve_ready_seconds(str(patch.MAX_READY_S)),
                         patch.MAX_READY_S)

    def test_a_boolean_is_rejected(self):
        with self.assertRaises(patch.ReadyBudgetError):
            patch.resolve_ready_seconds(True)


class TestThePatchedSource(unittest.TestCase):
    """The patched source itself."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="basalt-ready-")
        self.target = os.path.join(self.tmp, "serve", "engine", "process.py")
        os.makedirs(os.path.dirname(self.target))
        with open(self.target, "w", encoding="utf-8") as handle:
            handle.write(SOURCE)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_patch_is_idempotent(self):
        once = patch.patch_text(SOURCE)
        twice = patch.patch_text(once)
        self.assertEqual(once, twice)

    def test_the_patched_source_rejects_an_unusable_value(self):
        patched = patch.patch_text(SOURCE)
        for value in ("", "abc", "0", "-1", "nan", "inf", "86401"):
            os.environ["BASALT_ENGINE_READY_S"] = value
            try:
                namespace = {}
                with self.assertRaises(ValueError, msg=value):
                    exec(compile(patched, "process.py", "exec"), namespace)
            finally:
                del os.environ["BASALT_ENGINE_READY_S"]

    def test_the_patched_source_accepts_a_valid_value(self):
        patched = patch.patch_text(SOURCE)
        os.environ["BASALT_ENGINE_READY_S"] = "1200"
        try:
            namespace = {}
            exec(compile(patched, "process.py", "exec"), namespace)
            self.assertEqual(namespace["ENGINE_READY_S"], 1200.0)
        finally:
            del os.environ["BASALT_ENGINE_READY_S"]

    def test_the_patched_source_uses_the_default_without_the_environment(self):
        patched = patch.patch_text(SOURCE)
        os.environ.pop("BASALT_ENGINE_READY_S", None)
        namespace = {}
        exec(compile(patched, "process.py", "exec"), namespace)
        self.assertEqual(namespace["ENGINE_READY_S"], 900.0)

    def test_the_permissive_predecessor_patch_is_replaced(self):
        """The defect the live host found.

        The predecessor's patch mentions ``BASALT_ENGINE_READY_S``, so
        a patch that only checked for the name would find the host
        already patched, do nothing, and report that it was patched --
        while the host kept the permissive behaviour.
        """
        permissive = (
            "import os\n\n"
            "def _engine_ready_s() -> float:\n"
            "    raw = os.environ.get(\"BASALT_ENGINE_READY_S\", \"900.0\")\n"
            "    try:\n"
            "        budget = float(raw)\n"
            "    except (TypeError, ValueError):\n"
            "        return 900.0\n"
            "    return budget if budget > 0 else 900.0\n\n"
            "ENGINE_READY_S = _engine_ready_s()\n"
        )
        self.assertFalse(patch.already_patched(permissive))
        repaired = patch.patch_text(permissive)
        self.assertTrue(patch.already_patched(repaired))
        self.assertIn("raise ValueError", repaired)
        self.assertNotIn("except (TypeError, ValueError)", repaired)

    def test_the_repair_of_the_permissive_patch_is_idempotent(self):
        permissive = (
            "import os\n\n"
            "def _engine_ready_s() -> float:\n"
            "    raw = os.environ.get(\"BASALT_ENGINE_READY_S\", \"900.0\")\n"
            "    try:\n"
            "        budget = float(raw)\n"
            "    except (TypeError, ValueError):\n"
            "        return 900.0\n"
            "    return budget if budget > 0 else 900.0\n\n"
            "ENGINE_READY_S = _engine_ready_s()\n"
        )
        repaired = patch.patch_text(permissive)
        self.assertEqual(patch.patch_text(repaired), repaired)

    def test_the_patch_refuses_a_source_it_does_not_understand(self):
        with self.assertRaises(SystemExit):
            patch.patch_text("import os\n\nSOMETHING_ELSE = 1\n")

    def test_the_patch_records_the_original_and_the_patched_identity(self):
        before = patch.file_sha256(self.target)
        state = patch.check_file(self.target)
        self.assertEqual(state["upstream_constant"], "900.0")
        self.assertFalse(state["patched"])
        patched = patch.patch_text(SOURCE)
        with open(self.target, "w", encoding="utf-8") as handle:
            handle.write(patched)
        after = patch.file_sha256(self.target)
        self.assertNotEqual(before, after)


class TestTheServiceUnit(unittest.TestCase):
    """The unit passes the budget, and the budgets are ordered."""

    def setUp(self):
        with open(os.path.join(ROOT, "roles", "basalt", "templates",
                               "basalt.service.j2"), "r", encoding="utf-8") as handle:
            self.unit = handle.read()

    def test_the_unit_passes_the_budget_through_the_environment(self):
        self.assertIn("BASALT_ENGINE_READY_S", self.unit)
        self.assertIn("{{ basalt_engine_ready_s }}", self.unit)

    def test_the_activation_validates_the_budget_before_the_start(self):
        with open(os.path.join(ROOT, "roles", "basalt", "tasks", "activate.yml"),
                  "r", encoding="utf-8") as handle:
            tasks = handle.read()
        validation = tasks.index("Validate the activation budgets")
        start = tasks.index("Submit the activation to the service manager")
        self.assertLess(validation, start)


if __name__ == "__main__":
    unittest.main()
