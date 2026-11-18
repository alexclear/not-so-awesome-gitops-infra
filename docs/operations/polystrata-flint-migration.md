# The Flint migration on the Tesla P40

This document records the migration of the inference service from the Qwen3.8
Coder model to Flint 40B-A2.5B, and the introduction of the API
authentication and the trusted-LAN exposure. It is the record of what was
deployed and of what was measured.

## The result

| | |
| --- | --- |
| Repository entry | `act/pve-polystrata-flint-auth-06` |
| ACT-06 deployment HEAD | `3dd30a3ad6400ed8c18ec153c8c3bfaaafae5dea` |
| Pushed | no; `origin/main` is unchanged at `3032428` |
| Upstream commit | `f096adb0c2739b6348a5c69f94dfb09737c4b044` (`v0.1.45-poly.3`) |
| Model | `flint-UD-Q3_K_XL.gguf`, `unsloth/flint-GGUF` at `20468edfc38ab43d6914cc88b08cbecb05d0fc62` |
| Engine | `strata-poly`, CUDA 12.9, `sm_61` |
| Service | `polystrata.service`, `0.0.0.0:8080`, API key required |

## The upstream revision

The revision before the change was
`7a6c098362d014cd7a0b498897ae387635169c41`, the tip of the upstream `main`
branch. It already carries the `flint` model family, but the `-poly`
releases of the upstream engine work are a separate line, and
`v0.1.45-poly.3` is the first revision that upstream itself released with
both the Flint family and the experimental Pascal path of the CUDA 12
engine. The deployment pins the immutable SHA of that revision.

The upstream project states that the CUDA 12 build of the `strata-poly`
engine is untested on Pascal and Volta cards. The deployment therefore
proves the P40 support itself.

## The proof that the P40 has code to run

The engine's own metadata reports a local build with the CUDA 12 toolkit
and the architecture `sm_61`:

```json
{ "source": "local", "version": "0.1.45", "archs": [61], "toolkit": 12 }
```

`cuobjdump --list-elf` reports **29 cubins for `sm_61`** and `sm_61` is the
**only** architecture in the binary, so the Pascal kernels are present and
not merely configured. A build for another CUDA architecture is not
accepted as a validation of the P40.

## The model

| | |
| --- | --- |
| File | `flint-UD-Q3_K_XL.gguf`, 18,494,977,472 bytes |
| SHA-256 | `91b8d85ab6ff7fb095d9a972f9afa6f3fa2b9acb642867a079f3e013ea3c350c` |
| Verified | yes; the digest on the guest matches the pinned one |
| Tokenizer | `/srv/polystrata-data/packs/flint-ud_q3_k_xl/tokenizer/` |

## The secret

The key is encrypted with SOPS against the age recipient
`age1jpjy2dck4gtgtp0lr5vsdn478a4hxm3kl2kyqzen7uga5c3zlyqsa2pya9`, which is
committed at `ansible/secrets/age-recipient.pub` and declared in the
repository's `.sops.yaml`. The private identity never enters the

## The authentication

| Case | Result |
| --- | --- |
| `GET /health` | `200`, `"api_key": true` |
| `GET /v1/models` without a key | `401` |
| `GET /v1/models` with a wrong key | `401` |
| `GET /v1/models` with the key | `200` |
| completion without a key | `401` |
| completion with a wrong key | `401` |
| completion with the key | `200`, `PolyStrata P40 OK` |
| empty credential | the service refuses to start, `status=78/CONFIG` |

The empty credential case was measured on the guest: the wrapper writes
`polystrata: the API key credential is empty; refusing to start without
authentication` and systemd records `Main process exited, code=exited,
status=78/CONFIG`. The upstream server refuses an empty `STRATA_API_KEY` as
well, so neither layer can be talked into running without authentication.

## The firewall

```
Status: active
Default: deny (incoming), allow (outgoing), disabled (routed)

To                         Action      From
22/tcp                     ALLOW IN    192.168.50.0/24
8080/tcp                   ALLOW IN    192.168.50.0/24
```

The guest had no firewall before this change. The policy denies the
incoming traffic by default and opens the inference port and SSH from the
trusted LAN only.

## The measurements

| | Flint 40B-A2.5B UD-Q3_K_XL | Coder IQ1_M (baseline) |
| --- | --- | --- |
| Prompt | 22 tokens | 12 tokens |
| Decode | 12.1 tokens/s | 31.4-61.4 tokens/s |
| Prompt read | 14.1 tokens/s | 13.8 tokens/s |
| Expert cache | 100 % | 86-90 % |

The two models are not the same workload, so the decode rates are not
directly comparable: Flint is a reasoning model that writes its thinking
before the answer, and the Coder model answers directly. The comparable
figures are the prompt path, which is within 2 % of each other.

The GPU:

| | |
| --- | --- |
| Card | Tesla P40, compute capability 6.1 |
| Driver | 580.178.04 |
| VRAM used | 19,449 - 19,643 MiB of 23,040 MiB |
| Temperature | 35 - 37 °C, peak during the inference |

## The functional validation

| Test | Result |
| --- | --- |
| NVIDIA P40 visible and allocating memory | yes; 19.6 GiB of the 23 GiB in use |
| Authenticated HTTP request | `200` |
| Nonempty final response | `PolyStrata P40 OK` |
| Coding completion of at least 256 tokens | 256 tokens |
| Structured tool call | `get_weather` with `{"city": "Saint Petersburg"}`, `finish_reason: tool_calls` |
| Prompt of at least 8,000 tokens | 21,853 prompt tokens |
| GPU temperature and memory | 35-37 °C, 19,643 MiB |
| Service restart | authentication preserved |
| Guest reboot | authentication preserved |
| Second Ansible run | `ok=178 changed=3 failed=0` |

The second run changed three things: the APT cache, the unit file and the
service restart that follows it. It downloaded no model, compiled no
engine and rebooted no guest.

## The rollback

The Coder installation is complete and was measured in place during this
work: the `strata` engine in `engine-cuda12/`, its `BUILD.json`, the run
configuration `strata-coder-iq1_m.json` and the two model shards.

The rollback was performed and measured: with the wrapper pointed at the
Coder configuration, the service answered the authenticated request on the
LAN with `PolyStrata P40 OK` and refused the request without a key with
`401`. The rollback target is therefore available, not merely present.

## The checks that were not run

* The `strata-poly` engine was never run on a second card, so the
  multi-card path of that engine was not exercised.
* The image encoder was not built and the image path was not exercised;
  Flint reads text only.
* The GPU was not measured under a sustained load that would show the
  thermal behaviour over hours; the recorded temperatures cover the
  deployment's own inferences.
* The firewall policy was measured from the trusted LAN only. The refusal
  of a source outside `192.168.50.0/24` follows from the rule table, which
  the deployment reads back and asserts, but no host outside that network
  was available to test it from.
* The upstream `flint` family is marked experimental by the upstream
  project, and the CUDA 12 build of the `strata-poly` engine is described
  by the upstream project as untested on Pascal cards. The deployment
  proved that the card has the code and that the model answers, but the
  upstream's own qualification stands.

repository: it lives outside it with permissions `0600`, and its public
key derived from it matches the committed recipient.

The key itself is 64 hexadecimal characters, which is 256 bits of
cryptographically secure randomness. On the guest it is a root-owned file
with mode `0400` at `/etc/polystrata-credentials/api-key`, outside
`/opt/polystrata` and outside `/srv/polystrata-data`.

The secret appears **nowhere** in the working tree, **nowhere** in the
entire Git history of every branch, in no unit argument, in no unit file,
in no process table and in no line of the service's journal. It decrypts
from the committed ciphertext with the age identity.
