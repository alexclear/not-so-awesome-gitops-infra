#!/usr/bin/env python3
"""The behavioural tests of the bounded executable WAL-store fixture.

The predecessor's functional claim was that the extracted fragments
**parse**. The fixture's whole point is that a truncated program parses
and is functionally wrong, so the two properties are distinguished by
**executing** the program, not by parsing it.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "basalt", "files")
sys.path.insert(0, FILES)

import wal_fixture  # noqa: E402


class TestTheFixture(unittest.TestCase):
    """The fixture's own determinism and bounds."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wal-fixture-test-")

    def test_the_canonical_store_replays_what_it_appended(self):
        outcome = wal_fixture.run_fixture(self.tmp, wal_fixture.WAL_STORE)
        self.assertEqual(outcome["rc"], 0)
        self.assertEqual(outcome["stdout"], "alpha,beta,gamma")

    def test_the_replay_order_is_the_append_order(self):
        outcome = wal_fixture.run_fixture(self.tmp, wal_fixture.WAL_STORE)
        self.assertEqual(outcome["stdout"].split(","),
                         ["alpha", "beta", "gamma"])

    def test_the_truncated_program_parses_but_is_functionally_wrong(self):
        """The defect the fixture exists to expose."""
        import ast

        # it parses
        ast.parse(wal_fixture.TRUNCATED_WAL_STORE)
        # and it is functionally wrong
        outcome = wal_fixture.run_fixture(self.tmp, wal_fixture.TRUNCATED_WAL_STORE)
        self.assertEqual(outcome["rc"], 0)
        self.assertNotEqual(outcome["stdout"], "alpha,beta,gamma")
        self.assertEqual(outcome["stdout"], "alpha,beta")

    def test_the_fixture_is_deterministic(self):
        first = wal_fixture.run_fixture(self.tmp, wal_fixture.WAL_STORE)
        second = wal_fixture.run_fixture(self.tmp, wal_fixture.WAL_STORE)
        self.assertEqual(first["stdout"], second["stdout"])

    def test_the_fixture_is_bounded(self):
        """The program is small and its input is fixed."""
        self.assertLess(len(wal_fixture.WAL_STORE), 2000)
        self.assertLess(len(wal_fixture.TRUNCATED_WAL_STORE), 2000)

    def test_the_canonical_and_the_truncated_programs_differ(self):
        self.assertNotEqual(wal_fixture.WAL_STORE, wal_fixture.TRUNCATED_WAL_STORE)


if __name__ == "__main__":
    unittest.main()
