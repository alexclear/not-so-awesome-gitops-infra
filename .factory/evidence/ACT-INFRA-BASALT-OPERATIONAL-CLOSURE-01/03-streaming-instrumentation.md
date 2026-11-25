# 03 — P0-A: the streaming latency instrumentation

## 1. The defect, and its reproduction

The predecessor's `harness.py::decode_stream()` was **eager**:

```python
def decode_stream(lines) -> list:
    events = []
    for raw in lines:
        ...
        events.append(StreamEvent(payload=json.loads(payload)))
    return events          # <- the caller sees the first event only here
```

The caller iterated the returned **list**. The list is complete only when
the input stream has reached EOF, so the caller's "first event" was
observed *after the whole reply had been produced*.

The reproduction is executed against the **actual** function, with a
synthetic input generator that delivers its lines on a schedule
(`ansible/tests/test_basalt_closure_streaming.py`):

| Measurement | Eager (the predecessor) | Lazy (the repair) |
|---|---:|---:|
| the first event is observed at | 0.61 s | 0.305 s |
| the stream reaches EOF at | 0.61 s | 0.61 s |
| the input was exhausted before the caller saw its first event | **yes** | **no** |

The eager decoder's first event is observed at the *same* moment as the
EOF; the lazy decoder's is observed at the first delivery.

The raw proof of the consequence is in the predecessor's own results:

| | Strata `DECODE_CODE` | Basalt `DECODE_CODE` |
|---|---:|---:|
| recorded client TTFT | 16.589714 s | 30.280052 s |
| recorded client E2E | 16.592673 s | 30.283225 s |
| the difference | 0.002959 s | 0.003173 s |

The TTFT and the E2E agree to within three milliseconds in **both** arms,
over a reply of 1 109 and 2 048 tokens respectively. A genuine
time-to-first-token cannot be 0.18 % of the total when the reply carries
more than a thousand tokens: the recorded TTFT is the E2E.

## 2. What the repair does

| Requirement | The repair |
|---|---|
| lazy SSE decoding | `harness.iter_stream()` is a **generator**: it yields each event as the transport delivers it |
| the first meaningful stream event | `ttft_event_s` |
| the first reasoning token | `ttft_reasoning_s` |
| the first visible content | `ttft_visible_s` |
| the first tool-call delta | `ttft_tool_call_s` |
| an overall monotonic deadline that can interrupt blocked reads | the deadline is **absolute** (`started + budget`); it is checked before every event, and the transport's own read timeout bounds a blocked read |
| malformed, incomplete or inconsistent terminal streams rejected | the malformed payload becomes an error event; a stream without the terminal marker is `premature_eof`; both are failures |
| a delayed-stream behavioural regression fixture | `DelayedStream` in the test file |
| the first-token timing is observed before the later chunks and the EOF | asserted by `test_the_first_event_is_observed_before_the_stream_is_exhausted` |
| an over-deadline stream cannot pass by continuing to emit | asserted by `test_an_over_deadline_stream_cannot_pass_by_continuing_to_emit` |

### The deadline is a monotonic overall deadline

The predecessor's check was `now - started > budget`, evaluated *after*
each event had already been received. It was therefore a check on the
**inter-event** interval, not on the overall elapsed time: a stream that
kept emitting events faster than the interval could run for ever.

The repair computes `deadline = started + budget` **before** the request
is sent, and the check is `monotonic() > deadline`. The elapsed time of
the transport read is inside the budget, and a stream that keeps
emitting cannot escape it.

## 3. The reclassification

| Quantity | Status | Reason |
|---|---|---|
| the client TTFT (`ttft_s`) | **`INVALID_MEASUREMENT`** | it was recorded after the stream was buffered |
| the client-derived decode throughput (`e2e_decode_tps`) | **`INVALID_MEASUREMENT`** | it is derived from the E2E and inherits the defect's premise |
| the engine-reported prefill and decode counters (`engine_*`) | **retained** | they are the engine's own measurements and are unaffected |
| the client E2E duration (`e2e_s`) | **retained** | it is the interval to the end of the stream, which the buffering does not change |

The predecessor's raw results are **preserved unchanged**. The
reclassification is a statement about them, not an edit of them.

## 4. The prefix-reuse statistics

The predecessor's published prefix-reuse figures were E2E-like for the
same reason. They are now published under their own name, with the mode
that produced them, in `compare.py`'s `prefix_reuse` table:

| Cell | Strata | Basalt |
|---|---:|---:|
| `WARM_REUSE_16K` | 0.475121 s | 0.342036 s |
| `INCREMENTAL_16K` | 0.826746 s | 0.611715 s |

These are **E2E-like** measurements of a warm or an incremental cell.
They are **not** published as verified TTFT.
