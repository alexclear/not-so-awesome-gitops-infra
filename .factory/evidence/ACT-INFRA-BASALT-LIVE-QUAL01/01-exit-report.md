
# 01 — The exit report

**Verdict: `LIVE_LIFECYCLE_QUALIFIED`.**

One live Basalt activation and one restoration cycle completed on
`192.168.50.111`. The activation **committed**, the disk-independence
discriminator shows **zero** physical storage read at inference time, and
the incumbent is back and holds the card again.

## The policy that was corrected

The frozen gate `experts_file=absent` measured the wrong thing. The
objective is **disk-independent inference**, and a file *mapping* is the
source of the experts, not a fallback. The policy now distinguishes:

| | |
| --- | --- |
| file mapping | **allowed**, informational |
| GPU expert residency | **required** — resident: 4803 of 4803 slots in VRAM |
| RAM expert complement | **required** — resident: 47.57 GiB, 47.57 GiB pinned |
| nonresident expert storage fallback | **forbidden** — absent: `files 0 blobs 0.0 MB read` |
| RAM-backed PLE | **required** — resident: the table is locked in RAM |
| direct PLE storage access | **forbidden** — absent: the table is mapped, not read from the drive |

The authority is the pinned engine's **own** counters, not the mapping:
`expert tiers: ... since the start RAM N blobs, files N blobs M.M MB read`
and, at start-up, `resident RAM mode: ... (no file reads)` with
`file (SSD) 0.0 GiB (0%)`. A **partial** complement is never a full
residency: a nonzero file tier is a fallback and the policy fails. The
engine was neither upgraded nor patched.

## The cycle

The activation ran through `basalt-activate.service`, the production
systemd entry point, and the phases were
`PENDING → INCUMBENT_STOPPED → ENGINE_STARTED → COMMITTED`: the durable
obligation preceded the incumbent's shutdown, the card was released
before Basalt took it, and the ledger held **one** allocation at every
observation. The readiness carried the model `qwen3.8-flash-next-iq3_s`
at `max_context 131072`, all five residency components as above,
53.6 GiB of page-locked memory and an authenticated inference that
answered (`200`). The restoration released the engine first, then
restored the incumbent through the same Nim lifecycle: `ready`,
instance `9870893828e44c6693ad3633a5c0b812`, 15102 MiB of VRAM, and the
obligation discharged **only** after the restoration succeeded.

## The disk-independence discriminator

One short request and one representative near-128K request
(115 615 prompt tokens), and no throughput suite. Around the near-128K
request, measured alone:

| | before | after | delta |
| --- | --- | --- | --- |
| `read_bytes` of the server process | 485 879 808 | 485 879 808 | **0** |
| `read_bytes` of the engine process | 93 868 605 440 | 93 868 605 440 | **0** |
| block-device read sectors (`bcache0`) | 6 097 486 298 | 6 097 486 298 | **0** |

The 93.9 GB of `read_bytes` are the **cumulative start-up** read of the
model pack, and they do not grow with a request. The first near-128K
request consumed 212.7 MiB of block reads; that is the first long
prefill (the elastic KV state and the engine's own log), **not** an
expert or PLE fallback — the engine's own counter states
`files 0 blobs 0.0 MB read` for that request too, and the second
request, the same workload, consumed zero. The pack's modification time
did not change, the available memory was 40 GiB, and the kernel OOM
events did not move (4).

## Four defects that the live cycle exposed

1. **The capture of the controller's own commands killed the program it
   started.** The output was delivered through a pipe; the capture
   closed the read end and the next write of the child raised
   `SIGPIPE`. The restoration started the incumbent's engine, which
   inherits its standard output, and the capture of that command
   stopped it — `stopping (Ctrl+C again to end the engine at once)`.
   The capture is now made through a **file**.
2. **The capture read its own length from the wrong place.** A cast of
   an open array to a string gave a capture of 135 bytes a length of
   4 368 266 408, and the controller died with `out of memory`. The
   bytes are now copied and never cast.
3. **The out-of-band recovery script could never succeed.** It tested
   an empty string against `*ready*`, so it always printed
   `RESTORE_EXHAUSTED` even when the incumbent was restored, and its
   `state=` line was a command rather than an assignment. It now reads
   the state back from the incumbent's own status command: `RESTORED`,
   exit 0, in 12.9 s.
4. **The readiness inference could never establish itself.** It asked
   for eight tokens and the model of this release thinks before it
   answers: the whole budget went to the thinking and the answer was
   empty. The request now states a reasoning budget of its own, which
   is the remedy the engine names itself.

## What this verdict is not

It is not a performance result: no throughput suite, no tuning sweep and
no trajectory were run. It is not an unrestricted production migration —
it authorizes the *consideration* of a controlled ClineMM dogfood
campaign. The cancellation is reported **separately** and remains
`INDETERMINATE`: no cancellation witness was attempted, because the
stage authority of the cancellation was not established, and no
cancellation result is claimed.

## Raw evidence

| | |
| --- | --- |
| `raw/host-preflight.log` | the host, the incumbent, the deadlines, the model identity, the clients |
| `raw/residency-probe.log` | the live probe of the residency and its boundary |
| `raw/behaviour-linux.log` | the 44 scenarios, executed on `192.168.50.111` |
| `raw/build-and-identity.log` | the build and the source identities |
| `raw/activation-readiness.json` | the committed operation and its readiness |
| `raw/restoration-result.json` | the restoration of the incumbent |
| `raw/disk-independence.log` | the counters of the disk-independence discriminator |
| `raw/engine-generation.log` | the engine's own log of the invocation that ran |
| `results/qualification.json` | the compact qualification |
