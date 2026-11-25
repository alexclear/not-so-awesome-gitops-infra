# 03 — The P0 defect, reproduced and detected

The ACT requires the predecessor's invalid cold-prefix benchmark to be
reproduced, and the corrected harness to be shown to detect it. Both were
done on the live host, on the same engine, on the same case, with the same
frozen suite.

## 1. The defect in the predecessor's source

`ansible/roles/basalt/files/harness.py` (the predecessor's version,
preserved in `.evidence/ACT-INFRA-BASALT-STRATA-COMPARISON-01/05-strata-baseline/harness.py`)
documented:

> ``nonce`` is prepended to the user message when it is not empty.

and implemented:

```python
"content": (m["content"] + "\n\n[request marker: " + nonce + "]")
if m["role"] == "user" else m["content"],
```

The marker is **appended**. Every repetition of a case therefore shared the
whole prompt except its last few tokens, and the engines' prefix caches
served the rest.

## 2. The corrected harness reproduces the predecessor's placement

The corrected harness keeps the predecessor's placement **on purpose**, as
`promptlib.apply_marker_legacy()`, so that the defect can be reproduced and
then detected by the same code that will later reject it. The command:

```
python3 harness.py --base-url http://127.0.0.1:8080 \
    --key-file /root/act/keys/strata.key \
    --model qwen3.8-flash-next-iq3_s \
    --suite suite.json --output repro-legacy.json \
    --reps 3 --warmups 1 --only PP32K \
    --label strata-legacy-marker --tokenizer-dir ... --gguf ... \
    --legacy-marker
```

produced, on the live incumbent:

```
PP32K rep 0: status=ok prompt_tok=32790 cached=16392 new_tok=16398 ttft=10.575357
PP32K rep 1: status=ok prompt_tok=32790 cached=16392 new_tok=16398 ttft=10.522707
PP32K rep 2: status=ok prompt_tok=32790 cached=16392 new_tok=16398 ttft=10.495170
```

and the harness **rejected the cell**, with all three of its independent
checks firing:

```
FAIL: PP32K: the cold-prefix contract was not met
  (the repetitions share 32770 tokens of a 32768 token prompt; the limit is 719;
   the engine reused 50.0 % of the prompt from its cache;
   the engine read only 16398 tokens of a 32768 token prompt)
```

This is the P0 defect **reproduced on the live host** and **detected by the
corrected harness**. The predecessor recorded the very same cell as a
success.

## 3. The corrected placement passes the same gate

The same command without `--legacy-marker` — that is, with the marker at the
**beginning** of the first user message:

```
PP32K rep 0: status=ok prompt_tok=32790 cached=0 new_tok=32790 ttft=18.055347
PP32K rep 1: status=ok prompt_tok=32790 cached=0 new_tok=32790 ttft=17.992592
PP32K rep 2: status=ok prompt_tok=32790 cached=0 new_tok=32790 ttft=18.035283
```

`cached=0`: the engine processed the whole prompt itself, in all three
repetitions. The gate passed with no failures.

## 4. What the difference means

| | predecessor (legacy marker) | corrected marker |
|---|---|---|
| tokens served from the cache | 16 392 of 32 790 | **0** |
| tokens actually processed | 16 398 | **32 790** |
| TTFT | 10.53 s | **18.03 s** |
| common token prefix of the repetitions | 32 770 | **13** |

The predecessor's TTFT was 58 % of the corrected one, because it measured a
cache read rather than a prefill. The 13-token shared prefix is the chat
template's own fixed prefix and is disclosed as such.

## 5. The artifacts

| Artifact | Path on the host | Purpose |
|---|---|---|
| the reproduction | `/root/act/corr01/repro-legacy.json` | the predecessor's placement, measured and rejected |
| the corrected run | `/root/act/corr01/repro-fixed.json` | the corrected placement, measured and accepted |
| the frozen suite | `/root/act/corr01/suite.json` | SHA-256 `5449af4792c8a08d3cac53cf8a5476001ca0260e1d92fe4579fd5c38b31af67c` |

## 6. The gate is not a formality

`validate_cold_cell()` rejects a cold cell when **any** of three independent
checks fails:

1. the token-level common prefix of the repetitions exceeds the disclosed
   fixed template prefix plus 2 % of the prompt;
2. the engine's own cache counter shows a material reuse;
3. the engine's own prefill count does not cover the whole prompt.

A third condition matters for the engines' honesty: an engine that reports
**no** cache counter cannot pass check 2 at all. An unknown counter is not
a zero.

## 7. The live failure of a valid error response

The fail-closed contract was also exercised against the **live** engine,
with a deliberately wrong API key:

```
[negative-auth] PP512 rep 0: status=http_error terminal=http_error finish=None
wrote /root/act/corr01/negative-auth.json
FAIL: PP512: repetition 0 failed (http_error: http_error)
FAIL: PP512: the cold-prefix contract was not met
GATE False
STATUS http_error 401 http_error
```

A valid HTTP error response — the engine answered, correctly, with **401** —
is recorded as a **failure**, the gate is **False**, and the run's exit
status is non-zero. The predecessor's harness would have counted this
request among its "36/36 successful requests": it set
``record["status"] = "ok"`` for any stream that produced a 200 and had no
exception, and it had no notion of a gate at all.

The raw artifact is `raw/negative-auth.json`.
