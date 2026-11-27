#!/usr/bin/env python3
"""The negative fixtures of the corrective harness.

Every fixture here proves that a *defect* of the predecessor's harness is
now a hard failure. A test that passes because the harness does nothing is
not a test, so each fixture drives the real code path with a synthetic
transport and asserts on the recorded measurement state.

The fixtures cover the defects the independent review listed:

* malformed SSE is silently ignored;
* a premature EOF becomes status ``ok``;
* the finish reason is not recorded;
* missing usage counters do not invalidate a measurement;
* a failed warm-up is discarded;
* the benchmark exits 0 after a failed mandatory request;
* the prompt hash does not cover the nonce-modified request;
* tool-call deltas are collected without a complete reconstruction;
* a cached cold request is accepted.

They also cover the empty-execution case and the legacy marker placement
that reproduced the predecessor's contaminated workload.
"""

from __future__ import annotations

import io
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = os.path.join(os.path.dirname(HERE), "roles", "basalt", "files")
sys.path.insert(0, FILES)

import harness  # noqa: E402
import promptlib  # noqa: E402


class FakeResponse:
    """A minimal context-manager stream of SSE lines."""

    def __init__(self, lines, status=200):
        self._lines = list(lines)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __iter__(self):
        return iter(self._lines)


def sse(payload):
    return "data: " + json.dumps(payload) + "\n"


def chunk(content="x", finish=None, usage=None, timings=None, tool_calls=None):
    delta = {"content": content}
    if tool_calls:
        delta["tool_calls"] = tool_calls
    payload = {"choices": [{"index": 0, "delta": delta}]}
    if finish:
        payload["choices"][0]["finish_reason"] = finish
    if usage:
        payload["usage"] = usage
    if timings:
        payload["timings"] = timings
    return sse(payload)


GOOD_USAGE = {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110}
DONE = "data: [DONE]\n"


def transport_of(lines, status=200):
    """A transport callable that returns the given stream."""
    def transport(request, body):
        return FakeResponse(lines, status=status)
    return transport


CASE = {
    "name": "T1",
    "category": "test",
    "mode": harness.COLD_PREFILL,
    "messages": [{"role": "user", "content": "hello world"}],
    "max_tokens": 16,
    "prompt_sha256": "frozen",
    "prompt_actual_tokens": 100,
    "marker_seed": "T1",
    "marker_nonce": "n",
}


def run(lines, mode=harness.COLD_PREFILL, status=200, marker="T1-r-0"):
    case = dict(CASE)
    case["_marker"] = marker
    return harness.run_case(case, "http://engine", "k", "m", 5, mode=mode,
                            marker=marker, transport=transport_of(lines, status))


class TestStreamTermination(unittest.TestCase):
    """A stream must terminate the way the engine's protocol says it does."""

    def test_a_complete_stream_is_accepted(self):
        record = run([chunk("hi", finish="stop"), sse({"usage": GOOD_USAGE}), DONE])
        self.assertEqual(record["status"], harness.OK)
        self.assertEqual(record["finish_reason"], "stop")
        self.assertEqual(record["terminal_state"], "done_marker")

    def test_a_premature_eof_is_not_a_success(self):
        record = run([chunk("hi", finish="stop"), sse({"usage": GOOD_USAGE})])
        self.assertNotEqual(record["status"], harness.OK)
        self.assertEqual(record["terminal_state"], "premature_eof")

    def test_a_malformed_event_is_not_ignored(self):
        lines = [chunk("hi", finish="stop"), "data: {not json\n", DONE]
        record = run(lines)
        self.assertNotEqual(record["status"], harness.OK)
        self.assertEqual(record["terminal_state"], "malformed_stream")
        self.assertIn("malformed_sse", record["error"])

    def test_an_http_error_is_not_a_measurement(self):
        record = run([chunk("hi", finish="stop"), DONE], status=500)
        self.assertNotEqual(record["status"], harness.OK)
        self.assertEqual(record["status"], "http_error")


class TestFinishReason(unittest.TestCase):
    """The finish reason must be present and legitimate."""

    def test_a_missing_finish_reason_fails(self):
        record = run([chunk("hi"), sse({"usage": GOOD_USAGE}), DONE])
        self.assertNotEqual(record["status"], harness.OK)
        self.assertEqual(record["status"], "missing_finish_reason")

    def test_an_unknown_finish_reason_fails(self):
        record = run([chunk("hi", finish="whatever"), sse({"usage": GOOD_USAGE}), DONE])
        self.assertNotEqual(record["status"], harness.OK)
        self.assertEqual(record["status"], "invalid_finish_reason")

    def test_a_length_finish_is_recorded_and_the_budget_is_named(self):
        usage = {"prompt_tokens": 100, "completion_tokens": 16, "total_tokens": 116}
        record = run([chunk("hi", finish="length"), sse({"usage": usage}), DONE])
        self.assertEqual(record["status"], harness.OK)
        self.assertTrue(harness.budget_exhausted(record))


class TestUsageCounters(unittest.TestCase):
    """Missing counters must invalidate a measurement."""

    def test_missing_usage_fails(self):
        record = run([chunk("hi", finish="stop"), DONE])
        self.assertNotEqual(record["status"], harness.OK)
        self.assertEqual(record["status"], "missing_usage")

    def test_a_missing_completion_count_fails(self):
        usage = {"prompt_tokens": 100}
        record = run([chunk("hi", finish="stop"), sse({"usage": usage}), DONE])
        self.assertNotEqual(record["status"], harness.OK)
        self.assertEqual(record["status"], "missing_usage")


class TestCacheCounterIsNeverZero(unittest.TestCase):
    """An unknown cache counter must not become a zero."""

    def test_an_engine_without_a_cache_counter_is_unknown(self):
        record = run([chunk("hi", finish="stop"), sse({"usage": GOOD_USAGE}), DONE])
        self.assertFalse(record["cache_counter_known"])
        self.assertIsNone(record["cached_tokens"])
        self.assertIsNone(record["newly_processed_tokens"])

    def test_a_reported_cache_counter_is_used(self):
        usage = {"prompt_tokens": 100, "completion_tokens": 10,
                 "prompt_tokens_details": {"cached_tokens": 40}}
        record = run([chunk("hi", finish="stop"), sse({"usage": usage}), DONE])
        self.assertTrue(record["cache_counter_known"])
        self.assertEqual(record["cached_tokens"], 40)
        self.assertEqual(record["newly_processed_tokens"], 60)


class TestToolCallReconstruction(unittest.TestCase):
    """A tool call is reconstructed by its stream index."""

    def test_a_split_call_is_one_complete_call(self):
        deltas = [
            {"index": 0, "id": "call_1", "type": "function",
             "function": {"name": "get_weather", "arguments": "{\"ci"}},
            {"index": 0, "function": {"arguments": "ty\": \"Lisbon\"}"}},
        ]
        lines = []
        for delta in deltas:
            lines.append(sse({"choices": [{"index": 0, "delta": {"tool_calls": [delta]}}]}))
        lines.append(chunk("", finish="tool_calls"))
        lines.append(sse({"usage": GOOD_USAGE}))
        lines.append(DONE)
        record = run(lines)
        complete, incomplete = harness.reconstruct_tool_calls(deltas)
        self.assertEqual(len(complete), 1)
        self.assertEqual(incomplete, [])
        self.assertEqual(complete[0]["name"], "get_weather")
        self.assertEqual(json.loads(complete[0]["arguments"]), {"city": "Lisbon"})
        self.assertEqual(record["status"], harness.OK)

    def test_an_incomplete_call_fails_the_measurement(self):
        deltas = [{"index": 0, "id": "c", "type": "function",
                   "function": {"name": "f", "arguments": "{\"a\":"}}]
        lines = [sse({"choices": [{"index": 0, "delta": {"tool_calls": deltas}}]}),
                 chunk("", finish="tool_calls"),
                 sse({"usage": GOOD_USAGE}), DONE]
        record = run(lines)
        self.assertNotEqual(record["status"], harness.OK)
        self.assertEqual(record["status"], "incomplete_tool_calls")


class TestRequestIdentity(unittest.TestCase):
    """The recorded hash must cover the request that was transmitted."""

    def test_the_hash_covers_the_marked_request(self):
        record = run([chunk("hi", finish="stop"), sse({"usage": GOOD_USAGE}), DONE])
        body = harness.build_body(CASE, "m", harness.cases_of_mode(
            dict(CASE, _marker="T1-r-0"), harness.COLD_PREFILL))
        self.assertEqual(record["request_sha256"], promptlib.request_sha256(body))
        self.assertNotEqual(record["request_sha256"], record["frozen_prompt_sha256"])


class TestMarkerPlacement(unittest.TestCase):
    """The marker must be at the beginning, not at the end."""

    def test_the_marker_is_at_the_beginning(self):
        marked = promptlib.apply_marker(CASE["messages"], "M")
        self.assertTrue(marked[0]["content"].startswith("[request marker: M]"))

    def test_the_legacy_marker_is_at_the_end(self):
        marked = promptlib.apply_marker_legacy(CASE["messages"], "M")
        self.assertTrue(marked[0]["content"].endswith("[request marker: M]"))
        self.assertTrue(marked[0]["content"].startswith("hello world"))


class TestMarkerPlacement(unittest.TestCase):
    """The marker, and the distinct material that goes with it."""

    def test_the_marker_is_at_the_beginning(self):
        messages = [{"role": "user", "content": "the body"}]
        marked = harness.promptlib.apply_marker(messages, "CASE-r-0-NONCE")
        self.assertTrue(marked[0]["content"].startswith("[request marker: CASE-r-0-NONCE]"))
        self.assertTrue(marked[0]["content"].endswith("the body"))

    def test_the_legacy_marker_is_at_the_end(self):
        messages = [{"role": "user", "content": "the body"}]
        marked = harness.promptlib.apply_marker_legacy(messages, "CASE-r-0-NONCE")
        self.assertTrue(marked[0]["content"].startswith("the body"))
        self.assertTrue(marked[0]["content"].endswith("[request marker: CASE-r-0-NONCE]"))

    def test_the_distinct_material_breaks_the_shared_runs(self):
        """The defect that the live engine exposed.

        The marker at the beginning leaves the rest of the prompt
        byte-identical, and the engine's block cache reuses that
        material wherever it finds it. The distinct material is
        distributed through the whole prompt, and no run of tokens
        between two bands is longer than one cache block.
        """
        body = " ".join("word%04d" % index for index in range(4000))
        first = harness.promptlib.apply_marker(
            [{"role": "user", "content": body}], "CASE-r-0-NONCE")
        second = harness.promptlib.apply_marker(
            [{"role": "user", "content": body}], "CASE-r-1-NONCE")
        a = harness.promptlib.apply_distinct_material(
            first[0]["content"], "CASE-r-0-NONCE", 6)
        b = harness.promptlib.apply_distinct_material(
            second[0]["content"], "CASE-r-1-NONCE", 6)
        self.assertNotEqual(a, b)
        # The material is **deterministic**: the same marker gives the
        # same prompt on every host and for every engine.
        self.assertEqual(
            a,
            harness.promptlib.apply_distinct_material(
                first[0]["content"], "CASE-r-0-NONCE", 6))
        # The bands are distributed: the material is present in the
        # middle of the prompt and not only at its beginning.
        self.assertGreater(a.count("[material "), 4)
        # And the prompt grows only by the material itself.
        self.assertLess(len(a) - len(first[0]["content"]), 2000)


class TestColdContract(unittest.TestCase):
    """A cold cell with a reused prefix must be rejected."""

    def test_a_cached_cold_cell_is_rejected(self):
        cell = {
            "case": "PP32K",
            "prompt_rendered_tokens": 32780,
            "common_prefix_tokens_max": 32760,
            "runs": [{
                "status": harness.OK,
                "prompt_tokens": 32780,
                "cached_tokens": 16387,
                "cache_counter_known": True,
                "engine_prefill_n": 16393,
            }],
        }
        report = harness.validate_cold_cell(cell)
        self.assertFalse(report["accepted"])
        self.assertEqual(report["checks"]["common_prefix"]["verdict"], "fail")
        self.assertEqual(report["checks"]["engine_cache_counter"]["verdict"], "fail")

    def test_a_genuinely_cold_cell_is_accepted(self):
        cell = {
            "case": "PP32K",
            "prompt_rendered_tokens": 32780,
            "common_prefix_tokens_max": 70,
            # The shared run is the chat template's own fixed prefix: it
            # is shorter than one cache block, and it cannot be reused
            # as a cached block.
            "longest_shared_run_tokens_max": 40,
            "runs": [{
                "status": harness.OK,
                "prompt_tokens": 32780,
                "cached_tokens": 0,
                "cache_counter_known": True,
                "engine_prefill_n": 32780,
            }],
        }
        report = harness.validate_cold_cell(cell)
        self.assertTrue(report["accepted"], report["reasons"])

    def test_a_cell_without_a_cache_counter_is_rejected(self):
        cell = {
            "case": "PP32K",
            "prompt_rendered_tokens": 32780,
            "common_prefix_tokens_max": 70,
            "longest_shared_run_tokens_max": 70,
            "runs": [{
                "status": harness.OK,
                "prompt_tokens": 32780,
                "cached_tokens": None,
                "cache_counter_known": False,
                "engine_prefill_n": 32780,
            }],
        }
        report = harness.validate_cold_cell(cell)
        self.assertFalse(report["accepted"])

    def test_a_cell_that_shared_its_material_is_rejected(self):
        """The defect that the live engine exposed.

        The CORR01 contract checked the **common prefix** of the
        repetitions. The engine's block cache is not only
        prefix-sensitive: it matches the **material** of the prompt
        wherever it finds it. A repetition whose first tokens differ
        and whose remaining tokens are byte-identical therefore passed
        the prefix check -- 13 shared tokens of a 512 token prompt --
        while the engine had read only 7 tokens of the prompt and had
        served 98.7 % of it from its cache.

        The cell is rejected when the repetitions share a run of tokens
        that is longer than one cache block, even when the prefix is
        short and even when the engine's own counters say that it read
        the whole prompt.
        """
        cell = {
            "case": "PP512",
            "prompt_rendered_tokens": 512,
            # The prefix is short: the marker is at the beginning.
            "common_prefix_tokens_max": 13,
            # The **material** is shared: the tail of the prompt is
            # byte-identical and it is longer than one cache block.
            "longest_shared_run_tokens_max": 300,
            "runs": [{
                "status": harness.OK,
                "prompt_tokens": 534,
                "cached_tokens": 0,
                "cache_counter_known": True,
                "engine_prefill_n": 534,
            }],
        }
        report = harness.validate_cold_cell(cell)
        self.assertFalse(report["accepted"])
        self.assertEqual(report["checks"]["shared_material_run"]["verdict"], "fail")
        # The prefix check still passed: the two checks are independent.
        self.assertEqual(report["checks"]["common_prefix"]["verdict"], "pass")


    def test_a_prompt_shorter_than_one_block_cannot_be_cold(self):
        """The structural limit that the live engine exposed.

        A prompt that hashes into a single cache block is matched by the
        engine's block cache whenever that block is present. The live
        engine served a 685 token prompt with ``cached=678`` and
        ``engine_prefill_n=7`` on every repetition.

        The cell is reported as **structurally incapable** of a cold
        prefill: it is neither a failure nor a success, and the reason
        is disclosed.
        """
        cell = {
            "case": "PP512",
            "prompt_rendered_tokens": 512,
            "common_prefix_tokens_max": 13,
            "longest_shared_run_tokens_max": 16,
            "runs": [{
                "status": harness.OK,
                "prompt_tokens": 685,
                "cached_tokens": 678,
                "cache_counter_known": True,
                "engine_prefill_n": 7,
            }],
        }
        report = harness.validate_cold_cell(cell)
        self.assertFalse(report["accepted"])
        structural = report["checks"]["structural_coldness"]
        self.assertEqual(structural["verdict"], "incapable")
        self.assertIn("shorter than one cache block", structural["reason"])

    def test_a_prompt_longer_than_one_block_can_be_cold(self):
        """The structural check is a property of the size, not a verdict."""
        cell = {
            "case": "PP4K",
            "prompt_rendered_tokens": 4096,
            "common_prefix_tokens_max": 13,
            "longest_shared_run_tokens_max": 40,
            "runs": [{
                "status": harness.OK,
                "prompt_tokens": 4273,
                "cached_tokens": 0,
                "cache_counter_known": True,
                "engine_prefill_n": 4273,
            }],
        }
        report = harness.validate_cold_cell(cell)
        self.assertTrue(report["accepted"], report["reasons"])
        self.assertEqual(report["checks"]["structural_coldness"]["verdict"], "possible")

    def test_a_long_prompt_may_cycle_its_vocabulary(self):
        """A long prompt repeats its vocabulary, and that is not contamination.

        The frozen filler of the suite has a hundred words, and a
        ninety-six-thousand token prompt cycles it about a thousand
        times. The live engine read the whole of that prompt, and the
        shared run of fourteen thousand tokens was the vocabulary
        cycling and not a reused prefix.
        """
        cell = {
            "case": "PP96K",
            "prompt_rendered_tokens": 98304,
            "common_prefix_tokens_max": 13,
            "longest_shared_run_tokens_max": 14089,
            "runs": [{
                "status": harness.OK,
                "prompt_tokens": 98491,
                "cached_tokens": 0,
                "cache_counter_known": True,
                "engine_prefill_n": 98491,
            }],
        }
        report = harness.validate_cold_cell(cell)
        self.assertTrue(report["accepted"], report["reasons"])
        self.assertEqual(report["checks"]["shared_material_run"]["verdict"], "pass")


    def test_a_decode_cell_is_not_a_cold_prefill_measurement(self):
        """The cold contract is about the prefill, not about the decode.

        A sustained-decode cell has a short prompt by construction, and
        the prompt is not what the cell measures. The predecessor applied
        the contract to every cell of the mode ``COLD_PREFILL``, and a
        decode cell therefore failed it for a reason that had nothing to
        do with the decode it measured.
        """
        performance = {"case": "PP4K", "category": "performance"}
        decode = {"case": "DECODE_CODE", "category": "decode"}
        toolcall = {"case": "TOOLCALL", "category": "toolcall"}
        self.assertTrue(harness.cell_measures_cold_prefill(performance))
        self.assertFalse(harness.cell_measures_cold_prefill(decode))
        self.assertFalse(harness.cell_measures_cold_prefill(toolcall))

    def test_a_cell_without_a_measured_material_is_rejected(self):
        """An unmeasured shared material is never an absence."""
        cell = {
            "case": "PP512",
            "prompt_rendered_tokens": 512,
            "common_prefix_tokens_max": 13,
            "longest_shared_run_tokens_max": None,
            "runs": [{
                "status": harness.OK,
                "prompt_tokens": 534,
                "cached_tokens": 0,
                "cache_counter_known": True,
                "engine_prefill_n": 534,
            }],
        }
        report = harness.validate_cold_cell(cell)
        self.assertFalse(report["accepted"])
        self.assertEqual(report["checks"]["shared_material_run"]["verdict"], "not_measured")


class TestGate(unittest.TestCase):
    """The benchmark must fail when a mandatory request failed."""

    def test_an_empty_execution_fails(self):
        import tempfile
        suite = {"cases": []}
        with tempfile.TemporaryDirectory() as tmp:
            suite_path = os.path.join(tmp, "suite.json")
            out = os.path.join(tmp, "out.json")
            with open(suite_path, "w", encoding="utf-8") as handle:
                json.dump(suite, handle)
            argv = sys.argv
            sys.argv = ["harness.py", "--base-url", "http://engine",
                        "--key-file", "/dev/null", "--model", "m",
                        "--suite", suite_path, "--output", out]
            try:
                code = harness.main()
            finally:
                sys.argv = argv
            self.assertNotEqual(code, 0)
            with open(out, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            self.assertFalse(payload["gate"]["passed"])
            self.assertEqual(payload["results"], [])


if __name__ == "__main__":
    unittest.main()
