# 01 — The reproduction of the confirmed defects

Every defect below was reproduced against the **actual** implementation
with **bounded synthetic fixtures**, before it was repaired. The
reproduction is executable: it is the test that holds the repair, and
the test fails against the predecessor's implementation.

No dangerous overlapping allocation was ever induced on the live host: the
reproductions are synthetic, and the live cycle is the only operation
that touched the host's engines.

## 1. The activation's defects (P0-C)

| # | The defect | The reproduction | The evidence |
|---|---|---|---|
| 1 | the incumbent is stopped before the recovery supervisor is armed | `test_the_recovery_is_armed_before_the_incumbent_is_stopped` — the adapter's own call record shows the order | the synthetic adapter's `calls` list: `["status", "arm", "stop", ...]` |
| 2 | a failed or indeterminate status command is treated as evidence that the incumbent is stopped | `test_a_failed_status_command_does_not_establish_that_the_incumbent_is_stopped` — the status returns `{"state": "indeterminate"}` | the incumbent's `stop` is **never** called |
| 3 | the timeout path initiates recovery without proving that Basalt has stopped | `test_the_rollback_stops_the_engine_before_the_incumbent_returns` | the rollback's `engine_stop` precedes its `rollback` in the call record |
| 4 | both the wrapper and the watchdog can initiate recovery | `test_the_competing_detached_watchdog_is_gone` — the file must not exist | the predecessor's `basalt_watchdog.sh` is **deleted** |
| 5 | recording a watchdog PID is not proof that the recovery is armed | `test_a_pid_file_is_not_an_acknowledgement` — the acknowledgement is `{"armed": false, "pid": 1234}` | the transaction refuses with `EXIT_NOT_ARMED` and the incumbent is not stopped |
| 6 | HTTP success from `/v1/models` alone does not establish model readiness | `test_an_http_success_alone_does_not_establish_readiness` — the identity has `models_status_code: 200` and no model | the transaction refuses with `EXIT_READINESS_FAILED` |

## 2. The streaming instrumentation's defect (P0-A)

| The defect | The reproduction |
|---|---|
| `decode_stream()` accumulates the events into a list and returns only after the input stream has been consumed | `test_the_first_event_is_observed_before_the_stream_is_exhausted` — the **actual** function is executed over a `DelayedStream` that delivers its lines on a schedule |

The measured difference, with the same synthetic stream:

| | the first event is observed at | the EOF is at |
|---|---:|---:|
| the predecessor's eager decoder | 0.61 s | 0.61 s |
| the repaired lazy decoder | **0.305 s** | 0.61 s |

And the proof in the predecessor's own records: the client TTFT and the
client E2E agree to within **three milliseconds** in both engines, over
replies of 1 109 and 2 048 tokens.

## 3. The cancellation probe's defects (P0-B)

| The defect | The reproduction |
|---|---|
| the fact oracle accepts the first 24 characters of the fact's description | `test_the_description_alone_does_not_cover_a_fact` — the eight descriptions alone score **0.0**; the eight **wrong** values score **0.0**, against the predecessor's 8/8 |
| the same body is cancelled and resubmitted | `test_the_extension_carries_a_marker` — the cancelled body and the resubmitted body differ |
| a successful `response.close()` counts as an executed cancellation even after completion | `test_a_request_that_completed_before_the_cancel_is_not_executed` |
| a socket close alone is not server-side evidence | `test_a_socket_close_alone_is_not_server_side_evidence` |
| zero executed stages can produce a non-corruption verdict | `test_zero_executed_stages_prevent_the_qualification` |
| the program returns zero regardless of its verdict | the program returns **1** whenever it does not qualify |

## 4. The artifact lifecycle's defects (P0-D)

| The defect | The reproduction |
|---|---|
| the verification task excludes `adopt_unverified` | `test_the_build_is_conditional_on_the_disposition` and the role's own `when:` conditions |
| the build and the promotion use the **installed** pack as their `creates`, so a rebuild disposition skips both | `test_the_build_condition_is_the_candidate_and_not_the_installed_pack` |
| the recorded digest is reported but never asserted against the pin | `test_the_identity_postcondition_is_asserted` |
| a digest mismatch is treated as an authorization to replace | `test_a_mismatch_halts_and_preserves_the_artifact` — the artifact's digest is **unchanged** afterwards |

## 5. The readiness budget's defects (P2)

| The defect | The reproduction |
|---|---|
| an empty value falls back to the default | `test_an_empty_value_is_rejected` |
| an invalid string falls back to the default | `test_an_invalid_string_is_rejected` |
| zero and negative values fall back to the default | `test_zero_is_rejected`, `test_a_negative_value_is_rejected` |
| NaN is not rejected | `test_nan_is_rejected` |
| **an infinity is accepted**, making the readiness budget unbounded | `test_an_infinity_is_rejected` |
| a value outside the approved range is accepted | `test_a_value_outside_the_approved_range_is_rejected` |

## 6. The memory guard's defects (P1-A)

| The defect | The reproduction |
|---|---|
| the guard is invoked before it is installed | `test_the_role_installs_the_guard_before_it_uses_it` — the guard's first use is at a later line than its installation |
| an empty incumbent PID list establishes the maintenance phase vacuously | `test_an_empty_pid_list_does_not_establish_the_phase` |
| the output is sliced from an unbounded buffer afterwards | `test_a_large_output_does_not_grow_the_buffer_without_bound` — 4 MiB of output, at most 64 KiB retained |
| only the leader of the process tree is killed on a timeout | `test_the_children_are_killed_on_a_timeout` — the child's pid is checked after the guard's timeout |
| an indeterminate incumbent status does not refuse the phase | `test_an_indeterminate_incumbent_status_refuses_the_phase` |

## 7. The comparison generator's defects (P1-B)

| The defect | The reproduction |
|---|---|
| any arm set is accepted | `test_an_empty_arm_set_is_refused`, `test_a_missing_arm_is_refused` |
| the suite identity is not checked | `test_a_different_suite_is_refused` |
| the corresponding request hashes are not checked | `test_a_mismatching_request_hash_is_refused` |
| a failed mandatory request is silently discarded | `test_a_failed_mandatory_request_is_refused` |
| a rejected cold cell appears in the verified cold table | `test_a_rejected_cold_cell_is_not_in_the_verified_table` |
| the comparability is made on medians | `test_a_median_that_hides_a_repetition_is_not_comparable` |
| an invalid comparison exits zero | `test_an_invalid_comparison_exits_non_zero` |

## 8. The five defects the live host found

The synthetic fixtures did not find these; the **live** cycle did. They
are recorded here because a reproduction that only the live host
produced is a reproduction nonetheless — and because four of the five
are exactly the failures the ACT forbids.

| # | The defect | How the live host showed it | The repair |
|---|---|---|---|
| 1 | the combined adapter's inherited stub shadowed the real implementation, so the arming raised `NotImplementedError` with an empty message | the transaction failed with `"error": ""` at the arming step | the implementation is resolved by the **class** attribute, skipping the base class's stubs; `test_the_real_implementations_are_reached` |
| 2 | the rollback request **replaced** the recovery contract, so the supervisor was left with a reason and no way to restore the incumbent | the host ended with **neither** engine running, and the supervisor exited with `2/INVALIDARGUMENT` | the contract is carried in **every** phase of the request file, and the supervisor falls back to its own armed record |
| 3 | the supervisor's contract lookup was **called but never defined** | `AttributeError: 'Supervisor' object has no attribute 'contract_of'` in the recovery's log | `contract_of()` is defined, and it reads the request and falls back to the armed record |
| 4 | the supervisor's restore was bounded at 1 800 s, shorter than the incumbent's real 25-minute restoration | the incumbent's status stayed `stopped` and the host was left with neither engine running | the restore bound is the host's real restoration time (3 600 s), and the supervisor waits for the status to become `running` |
| 5 | the supervisor treated the engine's **absence** as a failure, so it restored the incumbent **before the engine had ever started** | the arming failed: *"the recovery supervisor did not acknowledge the arming"*, and the supervisor had exited within one second | the supervisor watches for the engine to **become** active, and treats its disappearance as a failure only once it has been seen alive; `test_the_supervisor_waits_for_the_engine_to_start` reproduces the defect |

The second, fourth and fifth defects are exactly the failure modes the
ACT forbids, and they were found by the live cycle rather than by the
synthetic fixtures. They are recorded here as findings, not hidden.

The fifth defect's reproduction is worth stating precisely, because it
is subtle: the supervisor is armed **before** the engine is started, so
the engine is *not running* when the watch begins. A supervisor that
treats the absence of the engine as a failure restores the incumbent
before the engine has ever started — and the transaction then reports
that the recovery was never armed, which is the *correct* fail-closed
answer to a supervisor that has already restored the incumbent.
