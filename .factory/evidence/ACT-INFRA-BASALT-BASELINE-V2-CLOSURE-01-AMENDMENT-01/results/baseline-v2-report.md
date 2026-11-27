# The baseline v2, recomputed from the raw results

This document is **computed** by `scripts/basalt_baseline_v2_report.py` from the raw results of the campaign. The raw observations are not edited, and their digests are recorded below.

| arm | label | raw results | sha256 of the raw results |
|---|---|---|---|
| A | strata | `raw/arm-A-results.json` | `3033284270534325d75a7285be43e3c6cc611eb9db5efb749431ab5fe6e0ccec` |
| B | basalt | `raw/arm-B-results.json` | `4277c8224880005e9d7f7d24d82b4537d1b2345ebe2139a020da4a5ff85b46bf` |
| A-prime | strata-a-prime | `raw/arm-A-prime-results.json` | `49d073f1e4b2ab62122b1a22070e5dfa9785b4a6f470388fb6018c6e52cd12ee` |

## The membership of the campaign

| arm | label | cells | the cells |
|---|---|---|---|
| A | strata | 20 | DECODE_AGENTIC, DECODE_CODE, DECODE_JSON, DECODE_PROSE, INCREMENTAL_16K, INCR_16K, INCR_4K, INCR_50, INCR_512, PP127K, PP16K, PP32K, PP4K, PP512, PP64K, PP96K, REPLAY_64K, REPLAY_96K, TOOLCALL, WARM_REUSE_16K |
| B | basalt | 20 | DECODE_AGENTIC, DECODE_CODE, DECODE_JSON, DECODE_PROSE, INCREMENTAL_16K, INCR_16K, INCR_4K, INCR_50, INCR_512, PP127K, PP16K, PP32K, PP4K, PP512, PP64K, PP96K, REPLAY_64K, REPLAY_96K, TOOLCALL, WARM_REUSE_16K |
| A-prime | strata-a-prime | 7 | DECODE_AGENTIC, DECODE_CODE, INCR_4K, PP127K, PP32K, PP4K, REPLAY_64K |

* The manifest freezes 20 cells; the drift control A' was assigned 7 of them: PP4K, PP32K, PP127K, DECODE_CODE, DECODE_AGENTIC, REPLAY_64K, INCR_4K.
* The cells that **no** arm measured: none. A cell that was not measured is a **missing qualification**, and it is never a zero result.
* The compaction of the context is **not** a cell of the frozen suite: no arm measured it, and nothing in this report speaks of it.

## The cold prefill cells

The name of a cell is a claim about the prompt. The case that the campaign carries as `PP512` was regenerated after the manifest was frozen: the prompt of that case carries a **minimum rendered size** above the engine's cache block, so that the cell is a real cold prefill measurement, and the measured prompt is larger than the name says. The case is therefore reported by its **measured** size, and the logical target of the cell is carried in the table beside it.

* `PP512` is measured at 1536 rendered tokens (the engine counts 1711 of them) against a logical target of 512 tokens, and it is therefore reported as **`PP1536`**.

| case | arm | logical target tokens | rendered prompt tokens | engine prompt tokens | prefill t/s (median) | min | max | client ttft s | valid | coldness |
|---|---|---|---|---|---|---|---|---|---|---|
| PP127K | A | 130048 | 130048 | 130232 | 1888.4 | 1871.1 | 1888.6 | 69.133 | yes | cold |
| PP16K | A | 16384 | 16384 | 16564 | 1881.7 | 1881.5 | 1884.4 | 8.841 | yes | cold |
| PP32K | A | 32768 | 32768 | 32951 | 1859.9 | 1859.4 | 1860.4 | 17.772 | yes | cold |
| PP4K | A | 4096 | 4096 | 4273 | 607.5 | 604.8 | 608.9 | 7.063 | yes | cold |
| PP1536 | A | 512 | 1536 | 1711 | 642.7 | 633.5 | 647.1 | 2.698 | yes | cold |
| PP64K | A | 65536 | 65536 | 65710 | 1962.2 | 1961.2 | 1963.8 | 33.591 | yes | cold |
| PP96K | A | 98304 | 98304 | 98491 | 1896.9 | 1892.3 | 1897.3 | 52.050 | yes | cold |
| PP127K | B | 130048 | 130048 | 130232 | 1984.2 | 1983.6 | 1984.3 | 65.723 | yes | cold |
| PP16K | B | 16384 | 16384 | 16564 | 2050.7 | 2047.2 | 2054.4 | 8.121 | yes | cold |
| PP32K | B | 32768 | 32768 | 32951 | 1880.0 | 1879.3 | 1880.3 | 17.576 | yes | cold |
| PP4K | B | 4096 | 4096 | 4273 | 1462.5 | 1452.7 | 1474.7 | 2.955 | yes | cold |
| PP1536 | B | 512 | 1536 | 1711 | 881.0 | 874.7 | 889.0 | 2.006 | yes | cold |
| PP64K | B | 65536 | 65536 | 65710 | 1988.7 | 1988.7 | 1989.0 | 33.106 | yes | cold |
| PP96K | B | 98304 | 98304 | 98491 | 2001.1 | 2001.0 | 2002.1 | 49.294 | yes | cold |
| PP127K | A-prime | 130048 | 130048 | 130232 | 1866.1 | 1861.2 | 1868.9 | 69.961 | yes | cold |
| PP32K | A-prime | 32768 | 32768 | 32951 | 1850.5 | 1848.4 | 1854.5 | 17.883 | yes | cold |
| PP4K | A-prime | 4096 | 4096 | 4273 | 606.7 | 606.5 | 608.4 | 7.057 | yes | cold |

The prefill rate is the **engine's own** rate: the engine's count of the prefilled tokens divided by the engine's own duration of the prefill. It is a rate and it is never a count of tokens.

## The sustained generation cells

| case | arm | completion tokens (median) | min | max | finish reasons | decode t/s (median) | client ttft s | client e2e s | valid |
|---|---|---|---|---|---|---|---|---|---|
| DECODE_AGENTIC | A | 2048 | 2048 | 2048 | length | 57.9 | 1.669 | 37.036 | yes |
| DECODE_CODE | A | 1306 | 1181 | 1319 | stop | 84.2 | 1.699 | 17.183 | yes |
| DECODE_JSON | A | 1341 | 1339 | 1382 | stop | 90.4 | 1.692 | 16.541 | yes |
| DECODE_PROSE | A | 808 | 805 | 851 | stop | 59.9 | 1.597 | 15.106 | yes |
| DECODE_AGENTIC | B | 2048 | 2048 | 2048 | length | 58.6 | 1.667 | 36.529 | yes |
| DECODE_CODE | B | 2008 | 1992 | 2048 | length, stop | 75.0 | 1.901 | 29.129 | yes |
| DECODE_JSON | B | 1375 | 1365 | 1376 | stop | 90.1 | 1.833 | 16.985 | yes |
| DECODE_PROSE | B | 896 | 823 | 898 | stop | 73.0 | 1.712 | 13.488 | yes |
| DECODE_AGENTIC | A-prime | 2048 | 1960 | 2048 | length, stop | 65.4 | 1.683 | 32.068 | yes |
| DECODE_CODE | A-prime | 1823 | 1202 | 1899 | stop | 88.2 | 1.677 | 22.294 | yes |

## The incremental cells

The newly processed tokens and the cached tokens are the **engine's own counters** of the request. They are counts, and they are never a rate.

| case | arm | newly processed tokens (mean) | cached tokens (mean) | prefill t/s (median) | client ttft s | client e2e s | valid |
|---|---|---|---|---|---|---|---|
| INCREMENTAL_16K | A | 50.0 | 16377.0 | 80.4 | 0.649 | 0.835 | yes |
| INCR_16K | A | 16408.0 | 16377.0 | 1621.1 | 10.172 | 11.785 | yes |
| INCR_4K | A | 4119.0 | 16377.0 | 546.7 | 7.578 | 9.185 | yes |
| INCR_50 | A | 74.0 | 16377.0 | 84.4 | 0.905 | 1.422 | yes |
| INCR_512 | A | 536.0 | 16377.0 | 236.5 | 2.298 | 3.884 | yes |
| INCREMENTAL_16K | B | 50.0 | 16377.0 | 126.2 | 0.438 | 0.669 | yes |
| INCR_16K | B | 16408.0 | 16377.0 | 1877.1 | 8.840 | 10.539 | yes |
| INCR_4K | B | 4119.0 | 16377.0 | 1078.2 | 3.926 | 5.387 | yes |
| INCR_50 | B | 74.0 | 16377.0 | 103.9 | 0.761 | 1.309 | yes |
| INCR_512 | B | 536.0 | 16377.0 | 267.9 | 2.098 | 3.682 | yes |
| INCR_4K | A-prime | 4119.0 | 16377.0 | 546.7 | 7.570 | 9.407 | yes |

## The exact prefix replay cells

| case | arm | cached tokens (mean) | newly processed tokens (mean) | prefill t/s (median) | client ttft s | client e2e s | valid |
|---|---|---|---|---|---|---|---|
| REPLAY_64K | A | 65529.0 | 7.0 | 124.6 | 0.106 | 0.386 | yes |
| REPLAY_96K | A | 98297.0 | 7.0 | 126.4 | 0.120 | 0.353 | yes |
| WARM_REUSE_16K | A | 16377.0 | 7.0 | 118.0 | 0.088 | 0.491 | yes |
| REPLAY_64K | B | 65529.0 | 7.0 | 400.0 | 0.077 | 0.365 | yes |
| REPLAY_96K | B | 98297.0 | 7.0 | 397.7 | 0.090 | 0.384 | yes |
| WARM_REUSE_16K | B | 16377.0 | 7.0 | 402.3 | 0.059 | 0.365 | yes |
| REPLAY_64K | A-prime | 65529.0 | 7.0 | 78.0 | 0.149 | 0.535 | yes |

## The comparison with the historical campaign

A historical figure belongs to a **prompt-identical** comparison only when the digest of the prompt is the digest of the prompt that was measured. A cell whose label matches but whose prompt differs is a **workload-level** comparison, and it is stated as such: the case whose prompt was regenerated after the manifest was frozen is one of them.

### The prompt-identical comparisons

| case | arm | the historical prefill t/s | the new prefill t/s | the drift % |
|---|---|---|---|---|
| DECODE_AGENTIC | A | 124.2 | 184.2 | 48.31 |
| DECODE_AGENTIC | B | 125.8 | 190.1 | 51.11 |
| DECODE_CODE | A | 99.5 | 168.6 | 69.45 |
| DECODE_CODE | B | 89.6 | 157.8 | 76.12 |
| DECODE_JSON | A | 124.3 | 191.5 | 54.06 |
| DECODE_JSON | B | 117.9 | 178.2 | 51.15 |
| DECODE_PROSE | A | 99.7 | 170.4 | 70.91 |
| DECODE_PROSE | B | 97.4 | 169.2 | 73.72 |
| INCREMENTAL_16K | A | 80.2 | 80.4 | 0.25 |
| INCREMENTAL_16K | B | 133.5 | 126.2 | -5.47 |
| PP127K | A | 1887.0 | 1888.4 | 0.07 |
| PP127K | B | 1980.8 | 1984.2 | 0.17 |
| PP16K | A | 1875.8 | 1881.7 | 0.31 |
| PP16K | B | 2090.1 | 2050.7 | -1.89 |
| PP32K | A | 1856.4 | 1859.9 | 0.19 |
| PP32K | B | 1876.3 | 1880.0 | 0.20 |
| PP4K | A | 587.3 | 607.5 | 3.44 |
| PP4K | B | 1597.7 | 1462.5 | -8.46 |
| PP64K | A | 1964.3 | 1962.2 | -0.11 |
| PP64K | B | 1984.1 | 1988.7 | 0.23 |
| PP96K | A | 1897.2 | 1896.9 | -0.02 |
| PP96K | B | 1998.9 | 2001.1 | 0.11 |
| TOOLCALL | A | 169.5 | 202.8 | 19.65 |
| TOOLCALL | B | 169.7 | 218.6 | 28.82 |
| WARM_REUSE_16K | A | 117.6 | 118.0 | 0.34 |
| WARM_REUSE_16K | B | 404.6 | 402.3 | -0.57 |

The parity of the prompt is established by the **digest** of the prompt and not by the label of the cell.

### The workload-level comparisons

| case | arm | the historical prefill t/s | the new prefill t/s | the drift % |
|---|---|---|---|---|
| PP1536 | A | 385.2 | 642.7 | 66.85 |
| PP1536 | B | 469.7 | 881.0 | 87.57 |

* The cell `PP1536` of the arm A is a **workload-level** comparison: the prompt of the cell was regenerated after the historical measurement: the two figures belong to different prompts and the comparison is a comparison of the workload, not of the prompt. The figure is **not** a speedup of the same prompt, and it is not published as one.
* The cell `PP1536` of the arm B is a **workload-level** comparison: the prompt of the cell was regenerated after the historical measurement: the two figures belong to different prompts and the comparison is a comparison of the workload, not of the prompt. The figure is **not** a speedup of the same prompt, and it is not published as one.

## The drift of A against A'

The triggers are 5.0 % on the prefill and 10.0 % on the sustained decode. They are investigation triggers and not statistical confidence bounds.

| case | prefill t/s A | prefill t/s A' | prefill drift % | decode t/s A | decode t/s A' | decode drift % | a trigger was reached |
|---|---|---|---|---|---|---|---|
| DECODE_AGENTIC | 184.2 | 182.4 | -0.977 | 57.9 | 65.4 | 12.953 | yes |
| DECODE_CODE | 168.6 | 171.9 | 1.957 | 84.2 | 88.2 | 4.751 | no |
| INCR_4K | 546.7 | 546.7 | 0.000 | 58.6 | 67.5 | 15.188 | yes |
| PP127K | 1888.4 | 1866.1 | -1.181 | 72.5 | 71.8 | -0.966 | no |
| PP32K | 1859.9 | 1850.5 | -0.505 | 63.0 | 51.0 | -19.048 | yes |
| PP4K | 607.5 | 606.7 | -0.132 | 47.7 | 43.7 | -8.386 | no |
| REPLAY_64K | 124.6 | 78.0 | -37.400 | 73.0 | 51.5 | -29.452 | yes |

### The propagation of the drift

* The drift is **observable** in 7 cells: DECODE_AGENTIC, DECODE_CODE, INCR_4K, PP127K, PP32K, PP4K, REPLAY_64K.
* The drift is **not observable** in 13 cells: DECODE_JSON, DECODE_PROSE, INCREMENTAL_16K, INCR_16K, INCR_50, INCR_512, PP1536, PP16K, PP64K, PP96K, REPLAY_96K, TOOLCALL, WARM_REUSE_16K. The drift control did not measure them, and a cell that was not measured carries an **unquantified** drift: it is not a zero drift and it is not a qualification.

## The correctness of the repetitions

| case | arm | repetition | valid | reason | http status | finish reason | completion tokens |
|---|---|---|---|---|---|---|---|
| DECODE_AGENTIC | A | 0 | yes | ok | 200 | length | 2048 |
| DECODE_AGENTIC | A | 1 | yes | ok | 200 | length | 2048 |
| DECODE_AGENTIC | A | 2 | yes | ok | 200 | length | 2048 |
| DECODE_CODE | A | 0 | yes | ok | 200 | stop | 1181 |
| DECODE_CODE | A | 1 | yes | ok | 200 | stop | 1319 |
| DECODE_CODE | A | 2 | yes | ok | 200 | stop | 1306 |
| DECODE_JSON | A | 0 | yes | ok | 200 | stop | 1339 |
| DECODE_JSON | A | 1 | yes | ok | 200 | stop | 1341 |
| DECODE_JSON | A | 2 | yes | ok | 200 | stop | 1382 |
| DECODE_PROSE | A | 0 | yes | ok | 200 | stop | 808 |
| DECODE_PROSE | A | 1 | yes | ok | 200 | stop | 851 |
| DECODE_PROSE | A | 2 | yes | ok | 200 | stop | 805 |
| INCREMENTAL_16K | A | 0 | yes | ok | 200 | stop | 12 |
| INCREMENTAL_16K | A | 1 | yes | ok | 200 | stop | 12 |
| INCREMENTAL_16K | A | 2 | yes | ok | 200 | stop | 12 |
| INCR_16K | A | 0 | yes | ok | 200 | stop | 110 |
| INCR_16K | A | 1 | yes | ok | 200 | stop | 103 |
| INCR_16K | A | 2 | yes | ok | 200 | stop | 96 |
| INCR_4K | A | 0 | yes | ok | 200 | stop | 191 |
| INCR_4K | A | 1 | yes | ok | 200 | stop | 99 |
| INCR_4K | A | 2 | yes | ok | 200 | stop | 87 |
| INCR_50 | A | 0 | yes | ok | 200 | stop | 21 |
| INCR_50 | A | 1 | yes | ok | 200 | stop | 34 |
| INCR_50 | A | 2 | yes | ok | 200 | stop | 34 |
| INCR_512 | A | 0 | yes | ok | 200 | stop | 90 |
| INCR_512 | A | 1 | yes | ok | 200 | stop | 116 |
| INCR_512 | A | 2 | yes | ok | 200 | stop | 84 |
| PP127K | A | 0 | yes | ok | 200 | stop | 17 |
| PP127K | A | 1 | yes | ok | 200 | stop | 21 |
| PP127K | A | 2 | yes | ok | 200 | stop | 21 |
| PP16K | A | 0 | yes | ok | 200 | stop | 21 |
| PP16K | A | 1 | yes | ok | 200 | stop | 21 |
| PP16K | A | 2 | yes | ok | 200 | stop | 23 |
| PP32K | A | 0 | yes | ok | 200 | stop | 18 |
| PP32K | A | 1 | yes | ok | 200 | stop | 17 |
| PP32K | A | 2 | yes | ok | 200 | stop | 17 |
| PP4K | A | 0 | yes | ok | 200 | stop | 20 |
| PP4K | A | 1 | yes | ok | 200 | stop | 11 |
| PP4K | A | 2 | yes | ok | 200 | stop | 21 |
| PP512 | A | 0 | yes | ok | 200 | stop | 21 |
| PP512 | A | 1 | yes | ok | 200 | stop | 21 |
| PP512 | A | 2 | yes | ok | 200 | stop | 21 |
| PP64K | A | 0 | yes | ok | 200 | stop | 21 |
| PP64K | A | 1 | yes | ok | 200 | stop | 21 |
| PP64K | A | 2 | yes | ok | 200 | stop | 21 |
| PP96K | A | 0 | yes | ok | 200 | stop | 21 |
| PP96K | A | 1 | yes | ok | 200 | stop | 21 |
| PP96K | A | 2 | yes | ok | 200 | stop | 21 |
| REPLAY_64K | A | 0 | yes | ok | 200 | stop | 21 |
| REPLAY_64K | A | 1 | yes | ok | 200 | stop | 21 |
| REPLAY_64K | A | 2 | yes | ok | 200 | stop | 21 |
| REPLAY_96K | A | 0 | yes | ok | 200 | stop | 19 |
| REPLAY_96K | A | 1 | yes | ok | 200 | stop | 19 |
| REPLAY_96K | A | 2 | yes | ok | 200 | stop | 19 |
| TOOLCALL | A | 0 | yes | ok | 200 | tool_calls | 66 |
| TOOLCALL | A | 1 | yes | ok | 200 | tool_calls | 39 |
| TOOLCALL | A | 2 | yes | ok | 200 | tool_calls | 40 |
| WARM_REUSE_16K | A | 0 | yes | ok | 200 | stop | 19 |
| WARM_REUSE_16K | A | 1 | yes | ok | 200 | stop | 19 |
| WARM_REUSE_16K | A | 2 | yes | ok | 200 | stop | 19 |
| DECODE_AGENTIC | B | 0 | yes | ok | 200 | length | 2048 |
| DECODE_AGENTIC | B | 1 | yes | ok | 200 | length | 2048 |
| DECODE_AGENTIC | B | 2 | yes | ok | 200 | length | 2048 |
| DECODE_CODE | B | 0 | yes | ok | 200 | stop | 2008 |
| DECODE_CODE | B | 1 | yes | ok | 200 | length | 2048 |
| DECODE_CODE | B | 2 | yes | ok | 200 | stop | 1992 |
| DECODE_JSON | B | 0 | yes | ok | 200 | stop | 1365 |
| DECODE_JSON | B | 1 | yes | ok | 200 | stop | 1375 |
| DECODE_JSON | B | 2 | yes | ok | 200 | stop | 1376 |
| DECODE_PROSE | B | 0 | yes | ok | 200 | stop | 896 |
| DECODE_PROSE | B | 1 | yes | ok | 200 | stop | 898 |
| DECODE_PROSE | B | 2 | yes | ok | 200 | stop | 823 |
| INCREMENTAL_16K | B | 0 | yes | ok | 200 | stop | 12 |
| INCREMENTAL_16K | B | 1 | yes | ok | 200 | stop | 12 |
| INCREMENTAL_16K | B | 2 | yes | ok | 200 | stop | 12 |
| INCR_16K | B | 0 | yes | ok | 200 | stop | 112 |
| INCR_16K | B | 1 | yes | ok | 200 | stop | 112 |
| INCR_16K | B | 2 | yes | ok | 200 | stop | 97 |
| INCR_4K | B | 0 | yes | ok | 200 | stop | 113 |
| INCR_4K | B | 1 | yes | ok | 200 | stop | 98 |
| INCR_4K | B | 2 | yes | ok | 200 | stop | 72 |
| INCR_50 | B | 0 | yes | ok | 200 | stop | 34 |
| INCR_50 | B | 1 | yes | ok | 200 | stop | 29 |
| INCR_50 | B | 2 | yes | ok | 200 | stop | 31 |
| INCR_512 | B | 0 | yes | ok | 200 | stop | 117 |
| INCR_512 | B | 1 | yes | ok | 200 | stop | 102 |
| INCR_512 | B | 2 | yes | ok | 200 | stop | 104 |
| PP127K | B | 0 | yes | ok | 200 | stop | 21 |
| PP127K | B | 1 | yes | ok | 200 | stop | 21 |
| PP127K | B | 2 | yes | ok | 200 | stop | 19 |
| PP16K | B | 0 | yes | ok | 200 | stop | 21 |
| PP16K | B | 1 | yes | ok | 200 | stop | 21 |
| PP16K | B | 2 | yes | ok | 200 | stop | 21 |
| PP32K | B | 0 | yes | ok | 200 | stop | 18 |
| PP32K | B | 1 | yes | ok | 200 | stop | 21 |
| PP32K | B | 2 | yes | ok | 200 | stop | 18 |
| PP4K | B | 0 | yes | ok | 200 | stop | 11 |
| PP4K | B | 1 | yes | ok | 200 | stop | 11 |
| PP4K | B | 2 | yes | ok | 200 | stop | 21 |
| PP512 | B | 0 | yes | ok | 200 | stop | 21 |
| PP512 | B | 1 | yes | ok | 200 | stop | 21 |
| PP512 | B | 2 | yes | ok | 200 | stop | 21 |
| PP64K | B | 0 | yes | ok | 200 | stop | 21 |
| PP64K | B | 1 | yes | ok | 200 | stop | 21 |
| PP64K | B | 2 | yes | ok | 200 | stop | 21 |
| PP96K | B | 0 | yes | ok | 200 | stop | 21 |
| PP96K | B | 1 | yes | ok | 200 | stop | 21 |
| PP96K | B | 2 | yes | ok | 200 | stop | 21 |
| REPLAY_64K | B | 0 | yes | ok | 200 | stop | 19 |
| REPLAY_64K | B | 1 | yes | ok | 200 | stop | 21 |
| REPLAY_64K | B | 2 | yes | ok | 200 | stop | 21 |
| REPLAY_96K | B | 0 | yes | ok | 200 | stop | 19 |
| REPLAY_96K | B | 1 | yes | ok | 200 | stop | 19 |
| REPLAY_96K | B | 2 | yes | ok | 200 | stop | 19 |
| TOOLCALL | B | 0 | yes | ok | 200 | tool_calls | 74 |
| TOOLCALL | B | 1 | yes | ok | 200 | tool_calls | 48 |
| TOOLCALL | B | 2 | yes | ok | 200 | tool_calls | 39 |
| WARM_REUSE_16K | B | 0 | yes | ok | 200 | stop | 21 |
| WARM_REUSE_16K | B | 1 | yes | ok | 200 | stop | 21 |
| WARM_REUSE_16K | B | 2 | yes | ok | 200 | stop | 21 |
| DECODE_AGENTIC | A-prime | 0 | yes | ok | 200 | length | 2048 |
| DECODE_AGENTIC | A-prime | 1 | yes | ok | 200 | stop | 1960 |
| DECODE_AGENTIC | A-prime | 2 | yes | ok | 200 | length | 2048 |
| DECODE_CODE | A-prime | 0 | yes | ok | 200 | stop | 1823 |
| DECODE_CODE | A-prime | 1 | yes | ok | 200 | stop | 1899 |
| DECODE_CODE | A-prime | 2 | yes | ok | 200 | stop | 1202 |
| INCR_4K | A-prime | 0 | yes | ok | 200 | stop | 114 |
| INCR_4K | A-prime | 1 | yes | ok | 200 | stop | 126 |
| INCR_4K | A-prime | 2 | yes | ok | 200 | stop | 130 |
| PP127K | A-prime | 0 | yes | ok | 200 | stop | 17 |
| PP127K | A-prime | 1 | yes | ok | 200 | stop | 21 |
| PP127K | A-prime | 2 | yes | ok | 200 | stop | 21 |
| PP32K | A-prime | 0 | yes | ok | 200 | stop | 21 |
| PP32K | A-prime | 1 | yes | ok | 200 | stop | 17 |
| PP32K | A-prime | 2 | yes | ok | 200 | stop | 18 |
| PP4K | A-prime | 0 | yes | ok | 200 | stop | 21 |
| PP4K | A-prime | 1 | yes | ok | 200 | stop | 11 |
| PP4K | A-prime | 2 | yes | ok | 200 | stop | 21 |
| REPLAY_64K | A-prime | 0 | yes | ok | 200 | stop | 21 |
| REPLAY_64K | A-prime | 1 | yes | ok | 200 | stop | 21 |
| REPLAY_64K | A-prime | 2 | yes | ok | 200 | stop | 21 |

## The verification

| check | verdict | detail |
|---|---|---|
| the arms ran one suite | pass | the suite digest of every arm: {"A": "ae85538bee3c1c08c5b8b95ae1b1fd387da1805791b3b07dc02368a0cd470b1b", "A-prime": "ae85538bee3c1c08c5b8b95ae1b1fd387da1805791b3b07dc02368a0cd470b1b", "B": "ae85538bee3c1c08c5b8b95ae1b1fd387da1805791b3b07dc02368a0cd470b1b"} |
| the suite of the arms is the frozen suite of the manifest | pass | the manifest names the suite ae85538bee3c1c08c5b8b95ae1b1fd387da1805791b3b07dc02368a0cd470b1b |
| the cells of the arm A are cells of the manifest | pass | the arm measured 20 cells of the manifest's 20 |
| every cell of the arm A has 3 repetitions | pass | the cells with a wrong number of repetitions:  |
| the repetitions of the arm A are numbered | pass | the cells with wrong repetition indices:  |
| the cells of the arm B are cells of the manifest | pass | the arm measured 20 cells of the manifest's 20 |
| every cell of the arm B has 3 repetitions | pass | the cells with a wrong number of repetitions:  |
| the repetitions of the arm B are numbered | pass | the cells with wrong repetition indices:  |
| the cells of the arm A-prime are cells of the manifest | pass | the arm measured 7 cells of the manifest's 20 |
| every cell of the arm A-prime has 3 repetitions | pass | the cells with a wrong number of repetitions:  |
| the repetitions of the arm A-prime are numbered | pass | the cells with wrong repetition indices:  |
| the drift control measured the cells that the manifest names | pass | the manifest names 7 cells for the drift control and the control measured 7 |
| the cells that no arm measured are known | pass | the cells that no arm measured: none |
| the logical identity of every request is the same in every arm | pass | the cells whose frozen prompt differs between the arms:  |
| the transmitted identity of every request is the same in every arm | pass | the cells whose transmitted request differs between the arms:  |
| the rendered length of a prompt is the same in every arm | pass | the cells whose rendered prompt length differs between the arms:  |
| the frozen suite and the re-issued manifest agree about every case | disclosed | the cases whose prompt was regenerated after the manifest was frozen: PP512 |
| the drift is computed only where the drift control measured | pass | the drift is observable in 7 cells and it is not observable in 13 cells |
| the historical comparison classifies every row by the parity of the prompt | pass | the prompt-identical rows: 26; the workload-level rows: 2 |

The verification **passed**: True.
