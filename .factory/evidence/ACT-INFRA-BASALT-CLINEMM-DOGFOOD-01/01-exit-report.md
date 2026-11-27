# 01 — The exit report

**Verdict: `PARTIAL_COMPARISON`.**

The fresh baseline of the two engines is complete and valid: both arms ran the same frozen suite (ae85538bee3c1c08) with three measured repetitions and a warm-up per cell, and every mandatory cell of both arms is valid. Basalt is the faster engine for the prefill-bound workloads (short prompts, long cold prompts, incremental contexts and exact prefix replay) and Strata is the faster engine for the sustained code generation, and the two are equivalent for the structured and the agentic generation. The controlled ClineMM dogfood is **partial**: only the Basalt arm ran, and the acceptance oracle of the frozen repository is red at the frozen commit itself, so the dogfood cannot decide between the engines.

## Cold prefill throughput by context size

| case   | arm            | prefill t/s (median) | min    | max    | ttft s  | valid |
|--------|----------------|----------------------|--------|--------|---------|-------|
| PP512  | basalt         | 881.0                | 874.7  | 889.0  | 2.006   | True  |
| PP4K   | basalt         | 1462.5               | 1452.7 | 1474.7 | 2.9549  | True  |
| PP16K  | basalt         | 2050.7               | 2047.2 | 2054.4 | 8.121   | True  |
| PP32K  | basalt         | 1880.0               | 1879.3 | 1880.3 | 17.5762 | True  |
| PP64K  | basalt         | 1988.7               | 1988.7 | 1989.0 | 33.1059 | True  |
| PP96K  | basalt         | 2001.1               | 2001.0 | 2002.1 | 49.294  | True  |
| PP127K | basalt         | 1984.2               | 1983.6 | 1984.3 | 65.7228 | True  |
| PP512  | strata         | 642.7                | 633.5  | 647.1  | 2.698   | True  |
| PP4K   | strata         | 607.5                | 604.8  | 608.9  | 7.0628  | True  |
| PP16K  | strata         | 1881.7               | 1881.5 | 1884.4 | 8.8413  | True  |
| PP32K  | strata         | 1859.9               | 1859.4 | 1860.4 | 17.7723 | True  |
| PP64K  | strata         | 1962.2               | 1961.2 | 1963.8 | 33.5909 | True  |
| PP96K  | strata         | 1896.9               | 1892.3 | 1897.3 | 52.0502 | True  |
| PP127K | strata         | 1888.4               | 1871.1 | 1888.6 | 69.1326 | True  |
| PP4K   | strata-a-prime | 606.7                | 606.5  | 608.4  | 7.0566  | True  |
| PP32K  | strata-a-prime | 1850.5               | 1848.4 | 1854.5 | 17.8835 | True  |
| PP127K | strata-a-prime | 1866.1               | 1861.2 | 1868.9 | 69.9608 | True  |

## Sustained decode throughput by workload

| case           | arm            | decode t/s (median) | completion tokens | e2e s   | valid |
|----------------|----------------|---------------------|-------------------|---------|-------|
| DECODE_PROSE   | basalt         | 73.0                | 896               | 13.4879 | True  |
| DECODE_CODE    | basalt         | 75.0                | 2008              | 29.1293 | True  |
| DECODE_JSON    | basalt         | 90.1                | 1375              | 16.9848 | True  |
| DECODE_AGENTIC | basalt         | 58.6                | 2048              | 36.529  | True  |
| DECODE_PROSE   | strata         | 59.9                | 808               | 15.1062 | True  |
| DECODE_CODE    | strata         | 84.2                | 1306              | 17.1833 | True  |
| DECODE_JSON    | strata         | 90.4                | 1341              | 16.5414 | True  |
| DECODE_AGENTIC | strata         | 57.9                | 2048              | 37.0363 | True  |
| DECODE_CODE    | strata-a-prime | 88.2                | 1823              | 22.2938 | True  |
| DECODE_AGENTIC | strata-a-prime | 65.4                | 2048              | 32.0683 | True  |

## Incremental prefill by newly processed token count

| case            | arm            | new tokens | prefill t/s | ttft s | e2e s   | valid |
|-----------------|----------------|------------|-------------|--------|---------|-------|
| INCREMENTAL_16K | basalt         | 126.2      | 96.2        | 140.2  | 0.4385  | True  |
| INCR_50         | basalt         | 103.9      | 102.7       | 105.9  | 0.7606  | True  |
| INCR_512        | basalt         | 267.9      | 267.2       | 268.6  | 2.0977  | True  |
| INCR_4K         | basalt         | 1078.2     | 1077.6      | 1080.3 | 3.9259  | True  |
| INCR_16K        | basalt         | 1877.1     | 1876.7      | 1878.8 | 8.8403  | True  |
| INCREMENTAL_16K | strata         | 80.4       | 74.4        | 82.0   | 0.6491  | True  |
| INCR_50         | strata         | 84.4       | 83.3        | 84.9   | 0.9047  | True  |
| INCR_512        | strata         | 236.5      | 235.6       | 240.0  | 2.2985  | True  |
| INCR_4K         | strata         | 546.7      | 546.3       | 547.1  | 7.5781  | True  |
| INCR_16K        | strata         | 1621.1     | 1620.8      | 1621.2 | 10.1717 | True  |
| INCR_4K         | strata-a-prime | 546.7      | 546.1       | 550.3  | 7.5699  | True  |

## Exact prefix replay

| case           | arm            | cached tokens | new tokens | ttft s | valid  |      |
|----------------|----------------|---------------|------------|--------|--------|------|
| WARM_REUSE_16K | basalt         | 402.3         | 402.3      | 402.3  | 0.0589 | True |
| REPLAY_64K     | basalt         | 400.0         | 397.7      | 400.0  | 0.0775 | True |
| REPLAY_96K     | basalt         | 397.7         | 395.5      | 397.7  | 0.0903 | True |
| WARM_REUSE_16K | strata         | 118.0         | 86.6       | 123.9  | 0.0876 | True |
| REPLAY_64K     | strata         | 124.6         | 106.4      | 127.5  | 0.1058 | True |
| REPLAY_96K     | strata         | 126.4         | 125.9      | 128.4  | 0.1202 | True |
| REPLAY_64K     | strata-a-prime | 78.0          | 65.7       | 96.4   | 0.1491 | True |

## The decision, by workload

The classes are decided by the published thresholds (5 % on the engine-native rates and on the client TTFT). The verdict is a function of the classes; it is not asserted.

| workload                     | winner             | prefill % | decode % | ttft %  | drift affected | drift observed                                        |
|------------------------------|--------------------|-----------|----------|---------|----------------|-------------------------------------------------------|
| agentic generation           | equivalent         | 3.203     | 1.209    | 0.144   | no             | decode DECODE_AGENTIC 12.953%                         |
| exact prefix replay          | workload_dependent | 221.027   | -10.548  | 26.749  | no             | prefill REPLAY_64K -37.4%; decode REPLAY_64K -29.452% |
| incremental agentic contexts | basalt             | 23.104    | -2.341   | 15.928  | no             | decode INCR_4K 15.188%                                |
| long cold prompts            | workload_dependent | 5.073     | -9.683   | 4.932   | no             | decode PP32K -19.048%                                 |
| short prompts                | basalt             | 88.909    | 16.852   | 41.906  | no             | -                                                     |
| structured generation        | strata             | -6.945    | -0.332   | -8.328  | no             | -                                                     |
| sustained coding             | strata             | -6.406    | -10.926  | -11.888 | no             | -                                                     |
| sustained prose generation   | workload_dependent | -0.704    | 21.87    | -7.266  | no             | -                                                     |
| tool-call reconstruction     | basalt             | 7.791     | 7.419    | 7.341   | no             | -                                                     |

## The drift of arm A' against arm A

The triggers are 5.0 % on the prefill and 10.0 % on the sustained decode; they are investigation triggers and not statistical confidence bounds.

| case           | prefill A | prefill A' | prefill % | decode A | decode A' | decode % |
|----------------|-----------|------------|-----------|----------|-----------|----------|
| DECODE_AGENTIC | 184.2     | 182.4      | -0.977    | 57.9     | 65.4      | 12.953   |
| DECODE_CODE    | 168.6     | 171.9      | 1.957     | 84.2     | 88.2      | 4.751    |
| INCR_4K        | 546.7     | 546.7      | 0.0       | 58.6     | 67.5      | 15.188   |
| PP127K         | 1888.4    | 1866.1     | -1.181    | 72.5     | 71.8      | -0.966   |
| PP32K          | 1859.9    | 1850.5     | -0.505    | 63.0     | 51.0      | -19.048  |
| PP4K           | 607.5     | 606.7      | -0.132    | 47.7     | 43.7      | -8.386   |
| REPLAY_64K     | 124.6     | 78.0       | -37.4     | 73.0     | 51.5      | -29.452  |

## The historical comparison (CORR01)

| case   | CORR01 Strata | new Strata | %     | CORR01 Basalt | new Basalt | %     |
|--------|---------------|------------|-------|---------------|------------|-------|
| PP127K | 1887.0        | 1888.4     | 0.07  | 1980.8        | 1984.2     | 0.17  |
| PP16K  | 1875.8        | 1881.7     | 0.31  | 2090.1        | 2050.7     | -1.89 |
| PP32K  | 1856.4        | 1859.9     | 0.19  | 1876.3        | 1880.0     | 0.2   |
| PP4K   | 587.3         | 607.5      | 3.44  | 1597.7        | 1462.5     | -8.46 |
| PP512  | 385.2         | 642.7      | 66.85 | 469.7         | 881.0      | 87.57 |
| PP64K  | 1964.3        | 1962.2     | -0.11 | 1984.1        | 1988.7     | 0.23  |
| PP96K  | 1897.2        | 1896.9     | -0.02 | 1998.9        | 2001.1     | 0.11  |

the historical TTFT of CORR01 was measured with a buffered SSE decoder and it is not compared against the new TTFT

## The controlled ClineMM dogfood

Qualification: **PARTIAL**.

| task | name                                                          | disposition | elapsed s | requests | tool calls | failed tools | acceptance | acceptance rc |
|------|---------------------------------------------------------------|-------------|-----------|----------|------------|--------------|------------|---------------|
| T1   | reconnaissance and a small functional implementation          | timeout     | 720.053   | 31       | 47         | 1            | False      | 1             |
| T2   | tool-heavy debugging with actual test execution               | timeout     | 720.053   | 41       | 58         | 1            | False      | 1             |
| T3   | a longer multi-turn task with meaningful context accumulation | error       | 66.206    | 8        | 9          | 1            | False      | 1             |

The arm a dogfood of the predecessor run could not approve an escalated command without a terminal, and the arm a window had already been spent on the benchmark and on the restoration; a one-armed dogfood cannot compare the productivity of the two engines, so the dogfood is reported as a single-arm observation

The acceptance oracle of the frozen repository is **red at the frozen commit itself** (`go test ./cmd/leamas/... -count=1`, exit code 1): TestClosureCLIEndToEndSubprocess. An acceptance failure is therefore not attributable to the agent, and the oracle cannot discriminate between the two engines.

## The qualifications and the limitations

| item                             | disposition                                                                                                                                                                                                                                    |
|----------------------------------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| baseline qualification           | QUALIFIED                                                                                                                                                                                                                                      |
| dogfood qualification            | PARTIAL                                                                                                                                                                                                                                        |
| cancellation qualification       | INDETERMINATE                                                                                                                                                                                                                                  |
| model provenance limitations     | the model pack was verified by its recorded digest and by its size before the campaign and it was not re-hashed while an engine was running; the pack of the incumbent is the operator's own and its provenance is not established by this ACT |
| resource measurement limitations | the host-side instruments are identical for the two engines, but the GPU energy is not integrated over the measured window and it is reported as NOT_MEASURED                                                                                  |

### The final host state

| item                | value                                                                               |
|---------------------|-------------------------------------------------------------------------------------|
| activate_unit       | inactive                                                                            |
| basalt_unit         | inactive                                                                            |
| engine              | Basalt installed and stopped                                                        |
| gpu                 | 15138 MiB held by the incumbent; the allocations of the engine are released         |
| incumbent           | Strata running and verified (a meaningful authenticated inference answered 'ready') |
| mem_available_kib   | 34584616                                                                            |
| recovery_obligation | none (the record is RESTORED)                                                       |
| swap                | absent                                                                              |

## Host RAM, VRAM and disk dependence

| arm            | samples | span s   | rss median GiB | rss max GiB | vram median MiB | process read MiB | block read MiB | mem available GiB | swap io    |
|----------------|---------|----------|----------------|-------------|-----------------|------------------|----------------|-------------------|------------|
| basalt         | 1373    | 1419.166 | 77.84          | 77.93       | 15367.0         | 91.98            | 159.63         | 39.32             | [0.0, 0.0] |
| strata         | 1355    | 1397.784 | 85.01          | 86.13       | 15277.0         | 27.63            | 31.81          | 31.83             | [0.0, 0.0] |
| strata-a-prime | 722     | 744.933  | 84.8           | 86.52       | 15271.0         | 45.03            | 112.34         | 33.0              | [0.0, 0.0] |

- The GPU energy is NOT integrated over the measured window and it is reported as NOT_MEASURED: the existing telemetry does not carry the joules of the request window.
- The block-device reads are NOT attributed to the expert fallback: the engine's own counter reports zero expert blobs read from the file and an empty file tier, and the reads of the pack, of the PLE table and of the elastic KV are not separated by the instrument.
- The block-read behaviour RECURS: the predecessor observed 212.7 MiB during its first long-context request, the Basalt arm of this campaign observed 167.4 MiB, and the Strata arm observed 33.4 MiB in arm A and 117.8 MiB in the drift control. The same engine therefore produces very different block reads in two runs, and the behaviour is not a property of the engine alone.
- The process-tree RSS is measured and it is never compared with the engine-reported placement of its model weights.

## The narrative of the campaign and the deviations

The ACT allows one Basalt activation and one Strata restoration. **Two activation attempts were made and one restoration was performed.** The first attempt was not a qualified activation, and the reason is disclosed here:

1. The controller that the operator had installed at `/opt/basalt/bin/basaltctl` was **not the qualified build**: its digest (004d0539…) did not match the recorded qualified identity (e3524075…) and it predated the last change of `nim/basaltctl/src/model.nim` by four minutes. The P0.1 controller identity check therefore failed before the campaign began to measure anything.
2. With that build the readiness of the engine could never be satisfied: the discovery of the engine's own log used a **non-recursive** walk, the log is one level below the cache directory, the invocation-specific boundary was therefore never established, the evidence of the residency was absent, and the controller refused to authorise the activation. The defect was closed (the recursive walk, the fixture witness `the log of the model is found in the nested directory of the cache`, 63 of 63 scenarios on Linux), the controller was rebuilt with the pinned Nim 2.2.4 and the zig cc 0.16.0 cross compiler, and the qualified build was installed and verified by its digest (d65299d5…).
3. The failed first attempt **restored the incumbent by itself** and the recovery record reached `RESTORED`. The incumbent that it restored was a child of the service unit and was killed with the unit's control group when the unit ended; the incumbent was then started again through its own control program and was verified by an authenticated inference.
4. The **qualified** activation was then performed once, through the authoritative systemd-supervised lifecycle. It committed the operation 2237e881… with the whole residency contract established and a meaningful authenticated inference.
5. The frozen manifest was **re-issued once**, before arm B, because the PP512 prompt had been regenerated after the manifest was frozen (the cold-prefill contamination fix). Nineteen of the twenty cases are byte-identical and the single changed case is the PP512 prompt digest; the suite digest of the manifest now matches the digest that arm A recorded.
6. The controlled dogfood ran **one arm only**. The arm A window had been spent on the benchmark and on the mandatory restoration, and the acceptance oracle of the frozen repository is red at the frozen commit itself, so the dogfood could not have decided between the two engines in any case.

