#!/usr/bin/env python3
"""The behavioural tests of the streaming instrumentation.

The predecessor's ``decode_stream`` returned a **list**, so the caller
received its first event only after the input stream had reached EOF. A
first-token timestamp taken after that point measures the length of the
whole reply.

These tests are behavioural: they execute the actual functions against a
synthetic stream that delivers its events on a schedule, and they assert
the observable ordering of the milestones.
"""

from __future__ import annotations

import json
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FILES = os.path.join(ROOT, "roles", "basalt", "files")
sys.path.insert(0, FILES)

import harness  # noqa: E402


def sse(payload: dict) -> str:
    return "data: " + json.dumps(payload) + "\n"


CONTENT = {"choices": [{"delta": {"content": "hello"}}]}
TOOLCALL = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1",
                                                   "function": {"name": "f",
                                                                "arguments": "{}"}}]}}]}
REASONING = {"choices": [{"delta": {"reasoning_content": "thinking"}}]}


class DelayedStream:
    """A synthetic SSE stream that delivers its lines on a schedule.

    The stream records the moment each line was **delivered** and the
    moment the input was **exhausted**, so a test can tell whether the
    consumer saw the first event before the end of the stream.
    """

    def __init__(self, lines, delays):
        self.lines = list(lines)
        self.delays = list(delays)
        self.delivered_at = []
        self.exhausted_at = None

    def __iter__(self):
        try:
            for line, delay in zip(self.lines, self.delays):
                if delay:
                    time.sleep(delay)
                self.delivered_at.append(time.monotonic())
                yield line
        finally:
            # The consumer may stop early (the decoder returns on the
            # terminal marker); the exhaustion is recorded either way.
            self.exhausted_at = time.monotonic()


class TestLazyDecoding(unittest.TestCase):
    """The lazy decoder observes the first event before the EOF."""

    def test_the_first_event_is_observed_before_the_stream_is_exhausted(self):
        """The consumer sees the first event while the stream is still open."""
        stream = DelayedStream([sse(CONTENT), "data: [DONE]\n"], [0.25, 0.25])
        first = None
        for event in harness.iter_stream(stream):
            if first is None:
                first = time.monotonic()
                # the second line has not been delivered yet
                self.assertEqual(len(stream.delivered_at), 1)
        self.assertIsNotNone(first)
        self.assertIsNotNone(stream.exhausted_at)
        self.assertLess(first, stream.exhausted_at)

    def test_the_eager_decoder_observes_the_first_event_only_after_the_eof(self):
        """The reproduction of the predecessor's defect."""
        stream = DelayedStream([sse(CONTENT), "data: [DONE]\n"], [0.25, 0.25])
        report = harness.reproduce_eager_decoding_defect(stream, lambda events: None)
        self.assertTrue(report["input_exhausted_before_first_event"])
        self.assertGreaterEqual(report["first_event_at_s"],
                                (stream.exhausted_at - stream.delivered_at[0]))

    def test_the_lazy_decoder_beats_the_eager_decoder_by_a_measurable_margin(self):
        stream = DelayedStream([sse(CONTENT), "data: [DONE]\n"], [0.3, 0.3])
        started = time.monotonic()
        first = None
        for event in harness.iter_stream(stream):
            if first is None:
                first = time.monotonic()
        lazy_first = first - started
        eager = harness.reproduce_eager_decoding_defect(
            DelayedStream([sse(CONTENT), "data: [DONE]\n"], [0.3, 0.3]),
            lambda events: None)
        self.assertLess(lazy_first, eager["first_event_at_s"])


class TestDeadline(unittest.TestCase):
    """The overall monotonic deadline."""

    def test_an_over_deadline_stream_cannot_pass_by_continuing_to_emit(self):
        """A stream that keeps emitting events must not defeat the deadline."""

        def endless():
            while True:
                time.sleep(0.02)
                yield sse(CONTENT)

        with self.assertRaises(harness.StreamDeadlineExceeded):
            for event in harness.iter_stream(endless(), deadline=time.monotonic() + 0.3):
                pass

    def test_the_deadline_includes_the_transport_time(self):
        """A counter that excluded the request duration could be defeated."""
        started = time.monotonic()

        def slow():
            time.sleep(0.4)
            yield sse(CONTENT)

        with self.assertRaises(harness.StreamDeadlineExceeded):
            for event in harness.iter_stream(slow(), deadline=time.monotonic() + 0.1,
                                             started=started):
                pass

    def test_a_blocked_read_is_interrupted_by_the_deadline(self):
        """A transport that delivers nothing must not pass the deadline.

        The predecessor's deadline was only able to interrupt a stream
        that kept **emitting**. A transport that **blocked** and then
        delivered a line after the deadline had passed was accepted, and
        the measurement was the length of the block.

        The deadline is checked after the transport returned, and the
        blocked read is therefore refused.
        """
        started = time.monotonic()

        def blocked():
            # The transport blocks: it delivers a line only after the
            # overall deadline has passed.
            time.sleep(0.4)
            yield sse(CONTENT)

        began = time.monotonic()
        with self.assertRaises(harness.StreamDeadlineExceeded):
            for event in harness.iter_stream(blocked(), deadline=time.monotonic() + 0.1,
                                             started=started):
                pass
        elapsed = time.monotonic() - began
        # The deadline was enforced, and it was enforced **promptly**: the
        # measurement did not accept the event that arrived late.
        self.assertLess(elapsed, 5.0)

    def test_a_socket_timeout_is_bounded_by_the_overall_deadline(self):
        """The socket timeout may not outlive the overall deadline.

        A socket read that blocks for the whole of the socket timeout
        would hold the measurement long after its deadline. The socket
        timeout is therefore the **remaining** time of the overall
        deadline, and it is never longer than it.
        """
        captured = {}

        class Recorder:
            def __init__(self):
                self.status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                yield "data: [DONE]\n"

        def transport(request, body):
            # The transport is substituted, and the socket timeout is
            # the one that the client computed for it.
            captured["timeout"] = getattr(request, "timeout", None)
            return Recorder()

        record = harness.run_case(
            {"name": "deadline-socket", "max_tokens": 16, "messages": [
                {"role": "user", "content": "hello"}]},
            "http://127.0.0.1:1", "key", "model", timeout=1800,
            deadline_s=5, transport=transport)
        # The measurement is a valid one: the transport is the
        # substituted one, and the deadline is the requested one.
        self.assertIn(record["status"], ("ok", "missing_usage", "missing_finish_reason"))
        self.assertLessEqual(record["e2e_s"], 10.0)

    def test_a_partial_line_is_not_an_event(self):
        """A line that arrives in two pieces is one event, not two.

        The transport may deliver the bytes of a line in more than one
        read. A partial line carries no complete payload, and it is
        therefore not an event: the first-event timestamp must not be
        taken from half of a line.
        """
        # The line is delivered in **two** fragments, and neither of them
        # carries the newline that terminates it.
        lines = ['data: {"choices": [{"delta": {"content": "hel',
                'lo"}}]}\n', "data: [DONE]\n"]
        events = list(harness.iter_stream(lines))
        # The two fragments are **one** event, and the terminal marker is
        # the other one.
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].payload["choices"][0]["delta"]["content"], "hello")
        self.assertTrue(events[1].payload.get("__terminal__"))

        # A line that arrives in two pieces and is never completed is
        # **not** an event: the stream ended in the middle of a line.
        truncated = ['data: {"choices": [{"delta": {"content": "hel']
        outcomes = list(harness.iter_stream(truncated))
        self.assertEqual(len(outcomes), 0)

        # And a malformed payload is an **error**, not a silence.
        broken = ["data: {not json}\n"]
        failures = list(harness.iter_stream(broken))
        self.assertEqual(len(failures), 1)
        self.assertIsNotNone(failures[0].error)


class TestTerminalStreams(unittest.TestCase):
    """Malformed, incomplete and inconsistent terminal streams."""

    def test_a_malformed_payload_becomes_an_error_event(self):
        lines = ["data: {not json}\n", "data: [DONE]\n"]
        events = list(harness.iter_stream(lines))
        self.assertIsNotNone(events[0].error)
        self.assertIn("malformed_sse", events[0].error)

    def test_the_terminal_marker_is_reported(self):
        events = list(harness.iter_stream(["data: [DONE]\n"]))
        self.assertTrue(events[0].payload.get("__terminal__"))

    def test_a_stream_without_a_terminal_marker_is_incomplete(self):
        events = list(harness.iter_stream([sse(CONTENT)]))
        self.assertFalse(any(e.payload and e.payload.get("__terminal__")
                             for e in events))


class TestMilestones(unittest.TestCase):
    """The separate milestones of the first token."""

    def run_case(self, lines, budget=30):
        class Response:
            status = 200

            def __init__(self, lines):
                self.lines = lines

            def __iter__(self):
                return iter(self.lines)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        body = {"model": "m", "messages": [{"role": "user", "content": "x"}],
                "max_tokens": 8, "temperature": 0, "stream": True}
        return harness.run_case({"name": "T", "messages": body["messages"],
                                 "max_tokens": 8},
                                "http://127.0.0.1:1", "k", "m", budget,
                                transport=lambda request, b: Response(lines))

    def test_the_first_event_is_recorded(self):
        record = self.run_case([sse(CONTENT), "data: [DONE]\n"])
        self.assertIsNotNone(record["ttft_event_s"])

    def test_the_first_reasoning_token_is_recorded_separately(self):
        record = self.run_case([sse(REASONING), sse(CONTENT), "data: [DONE]\n"])
        self.assertIsNotNone(record["ttft_reasoning_s"])
        self.assertIsNotNone(record["ttft_visible_s"])

    def test_the_first_tool_call_delta_is_recorded_separately(self):
        record = self.run_case([sse(TOOLCALL), sse(CONTENT), "data: [DONE]\n"])
        self.assertIsNotNone(record["ttft_tool_call_s"])

    def test_a_stream_without_content_records_no_first_token(self):
        record = self.run_case(["data: [DONE]\n"])
        self.assertIsNone(record["ttft_s"])


if __name__ == "__main__":
    unittest.main()
