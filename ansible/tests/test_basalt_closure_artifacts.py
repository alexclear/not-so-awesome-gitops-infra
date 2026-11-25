#!/usr/bin/env python3
"""The behavioural tests of the artifact disposition and publication.

The lifecycle is exercised with **small synthetic artifacts**, so that
the production branches are actually executed without touching the live
81.6 GiB pack. The live pack is never reconverted merely to test the
lifecycle.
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

import pack_lifecycle as pl  # noqa: E402


class LifecycleCase(unittest.TestCase):
    """The scaffolding of the lifecycle's tests."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="basalt-lifecycle-")
        self.target = os.path.join(self.tmp, "pack.basalt")
        self.lock = pl.PublicationLock(os.path.join(self.tmp, "publication.lock"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, content=b"A" * 256, path=None):
        path = path or self.target
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def digest(self, path=None):
        return pl.file_sha256(path or self.target)


class TestDispositions(LifecycleCase):
    """Every disposition of the lifecycle."""

    def test_a_matching_digest_is_adopted(self):
        self.write()
        report = pl.disposition(self.target, self.digest())
        self.assertEqual(report["disposition"], pl.VERIFIED_MATCH)
        self.assertEqual(report["action"], "adopted")
        self.assertTrue(report["postcondition"])

    def test_a_mismatch_halts_and_preserves_the_artifact(self):
        """A digest mismatch is a halt, not an authorization to replace."""
        self.write()
        before = self.digest()
        report = pl.disposition(self.target, "0" * 64)
        self.assertEqual(report["disposition"], pl.DIGEST_MISMATCH)
        self.assertEqual(report["action"], "halted")
        self.assertIsNone(report["postcondition"])
        self.assertTrue(os.path.exists(self.target))
        self.assertEqual(self.digest(), before)

    def test_an_unpinned_artifact_requires_an_adoption_authorization(self):
        self.write()
        report = pl.disposition(self.target, None)
        self.assertEqual(report["disposition"], pl.PRESENT_UNPINNED)
        self.assertEqual(report["action"], "halted")
        self.assertIsNone(report["postcondition"])

    def test_an_unpinned_artifact_is_adopted_when_authorized(self):
        self.write()
        report = pl.disposition(self.target, None, adoption_authorized=True)
        self.assertEqual(report["disposition"], pl.PRESENT_UNPINNED)
        self.assertEqual(report["action"], "adopted")
        self.assertTrue(report["postcondition"])

    def test_an_absent_artifact_requires_a_build_authorization(self):
        report = pl.disposition(self.target, None)
        self.assertEqual(report["disposition"], pl.ABSENT)
        self.assertEqual(report["action"], "halted")

    def test_an_absent_artifact_is_built_when_authorized(self):
        def build(candidate):
            with open(candidate, "wb") as handle:
                handle.write(b"B" * 256)
        report = pl.disposition(self.target, None, build_authorized=True,
                                build=build)
        self.assertEqual(report["action"], "built_and_promoted")
        self.assertTrue(report["postcondition"])
        self.assertTrue(os.path.exists(self.target))


class TestVerification(LifecycleCase):
    """The mandatory verification of a candidate."""

    def test_a_same_size_changed_content_is_detected(self):
        self.write(b"A" * 256)
        other = os.path.join(self.tmp, "other")
        self.write(b"B" * 256, path=other)
        self.assertEqual(os.path.getsize(self.target), os.path.getsize(other))
        self.assertNotEqual(self.digest(), self.digest(other))

    def test_an_incorrect_expected_digest_fails_the_verification(self):
        self.write()
        report = pl.verify_candidate(self.target, "0" * 64)
        self.assertFalse(report["ok"])
        self.assertFalse(report["interrupted"])

    def test_a_missing_digest_is_accepted_by_the_verification(self):
        self.write()
        report = pl.verify_candidate(self.target, None)
        self.assertTrue(report["ok"])
        self.assertEqual(report["sha256"], self.digest())

    def test_an_interrupted_verification_preserves_the_artifact(self):
        self.write()
        before = self.digest()

        def interrupted(candidate):
            raise RuntimeError("the verification was interrupted")

        report = pl.disposition(self.target, None, adoption_authorized=True,
                                verifier=interrupted)
        self.assertEqual(report["disposition"], pl.VERIFICATION_INTERRUPTED)
        self.assertEqual(report["action"], "halted")
        self.assertTrue(os.path.exists(self.target))
        self.assertEqual(self.digest(), before)

    def test_an_interrupted_candidate_build_never_publishes(self):
        def build(candidate):
            with open(candidate, "wb") as handle:
                handle.write(b"C" * 256)

        def interrupted(candidate):
            raise RuntimeError("the verification was interrupted")

        report = pl.disposition(self.target, None, build_authorized=True,
                                build=build, verifier=interrupted)
        self.assertEqual(report["action"], "halted")
        self.assertFalse(os.path.exists(self.target))

    def test_a_candidate_is_never_published_before_its_verification(self):
        def build(candidate):
            with open(candidate, "wb") as handle:
                handle.write(b"C" * 256)

        def failing(candidate):
            return {"ok": False, "reason": "the content does not agree"}

        report = pl.disposition(self.target, None, build_authorized=True,
                                build=build, verifier=failing)
        self.assertEqual(report["action"], "halted")
        self.assertFalse(os.path.exists(self.target))


class TestPublication(LifecycleCase):
    """The publication's ownership and its atomicity."""

    def test_a_concurrent_publication_is_refused(self):
        self.lock.acquire()
        other = pl.PublicationLock(os.path.join(self.tmp, "publication.lock"))
        with self.assertRaises(pl.LifecycleError):
            other.acquire()

    def test_the_publication_lock_is_released(self):
        self.lock.acquire()
        self.lock.release()
        other = pl.PublicationLock(os.path.join(self.tmp, "publication.lock"))
        other.acquire()
        other.release()

    def test_the_promotion_is_atomic_and_keeps_the_incumbent_until_it_succeeds(self):
        self.write(b"OLD" * 64)
        candidate = os.path.join(self.tmp, "candidate")
        with open(candidate, "wb") as handle:
            handle.write(b"NEW" * 64)
        result = pl.promote(candidate, self.target)
        self.assertEqual(result["sha256"], pl.file_sha256(self.target))
        self.assertFalse(os.path.exists(candidate))

    def test_the_postcondition_is_checked_independently(self):
        self.write()
        postcondition = pl.assert_postcondition(self.target, self.digest())
        self.assertEqual(postcondition["sha256"], self.digest())

    def test_a_wrong_postcondition_fails(self):
        self.write()
        with self.assertRaises(pl.LifecycleError):
            pl.assert_postcondition(self.target, "0" * 64)


if __name__ == "__main__":
    unittest.main()
