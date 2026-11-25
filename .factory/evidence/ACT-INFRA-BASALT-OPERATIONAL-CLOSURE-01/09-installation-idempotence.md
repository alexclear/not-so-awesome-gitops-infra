# 09 — P5: the installation idempotence

## 1. What had to be proved before the playbook

The ACT requires four proofs **before** the installation playbook is
executed:

| The proof | How it is established | The test |
|---|---|---|
| the existing pack is **pinned** and adoptable | the disposition is computed from the **digest**, and `PRESENT_UNPINNED` requires an explicit adoption authorization | `test_an_unpinned_artifact_requires_an_explicit_adoption_authorization` |
| **no conversion or build task** will execute | the build task's condition is `basalt_model_pack_disposition == 'ABSENT'`, and `ABSENT` requires `basalt_build_authorized`, which defaults to **false** | `test_the_build_is_conditional_on_the_disposition`, `test_an_absent_pack_requires_an_explicit_build_authorization` |
| **no service restart** and no incumbent mutation without an explicit authorization | the installation playbook never starts the service (`test_no_role_task_starts_the_service_outside_the_activation_file`), the activation is a separate playbook, and the incumbent is stopped **only** by the transaction, after the recovery is armed | `test_the_installation_playbook_does_not_include_the_activation` |
| the existing release directory and the model pack are **protected** | the release is unpacked with `creates:` on its binary, the pack is only promoted from a **verified candidate**, and the incumbent artifact is moved aside rather than destroyed during a promotion | `test_the_promotion_is_atomic_and_keeps_the_incumbent_until_it_succeeds` |

## 2. The defect: the predecessor's `creates` conditions

The predecessor's build task and its promotion task both carried:

```yaml
creates: "{{ basalt_model_pack }}"
```

The **installed** pack was the condition of the **build**. When an
incorrect artifact was already in place, the `rebuild` disposition
skipped the build *and* the promotion: the incorrect artifact was never
replaced, and the role reported success.

The repair:

* the build's `creates` is the **candidate** in the staging directory —
  `creates: "{{ basalt_staging_dir }}/{{ basalt_model_pack_name }}"`;
* the promotion follows the candidate's **successful verification**;
* the verification task covers `PRESENT_UNPINNED`, which the predecessor
  excluded — the one disposition that actually needs a verification.

## 3. The identity postcondition

The predecessor **reported** the recorded digest. The repair **asserts**
it:

```yaml
- name: Require the adopted model pack to match its pin
  ansible.builtin.assert:
    that:
      - basalt_model_pack_sha256 | length == 0 or
        basalt_model_pack_postcondition.stat.checksum == basalt_model_pack_sha256
```

The postcondition's digest is re-read from the file system **after** the
disposition, so it is an independent check and not the disposition's own
account of itself.

## 4. The distinction between check mode and real idempotence

Ansible's **check mode** reports what a task *would* do; it does not
perform the operation, so it cannot establish that a second run changes
nothing. The ACT's distinction is therefore explicit:

| | What it establishes | What it does not |
|---|---|---|
| **check mode** (`--check`) | the *plan*: which tasks would change | that the second run is a no-op; the tasks are not executed |
| **real idempotence** | that the second execution leaves every artifact's **identity** unchanged | — |

The real idempotence is established by the **identity** of the
artifacts, not by the tasks' `changed` flags:

| Artifact | The identity that must not change |
|---|---|
| the model pack | its whole-file SHA-256 |
| the engine release | the digest of `bin/basalt` and of the release tree |
| the configuration | the digest of `basalt_config.json` |
| the API key | it is never written by the role |

## 5. The bounded installation qualification

The installation was executed on the host in its **adoption-only**
form:

* the pack is present, so the disposition is `PRESENT_UNPINNED` or
  `VERIFIED_MATCH` and **no** build task ran;
* the conversion task's condition was false, and the role's own output
  confirms that no conversion ran;
* the service was **not** started: the installation playbook never
  starts it, and the activation is a separate playbook;
* the incumbent was **not** touched: it kept running throughout.

The verification of the pack against its source is the heavyweight
operation, and it runs inside the memory guard, in an exclusive
maintenance phase, with a bounded output capture.

## 6. The guard's own integration

The predecessor invoked `memguard.py --check-only` **before** the file
was installed, so the guard's first invocation failed on a host that had
never had the role run. The repair installs the guard, **verifies** that
it is installed and executable, and only then uses it.

The guard's other repairs:

| The predecessor | The repair |
|---|---|
| the maintenance-phase check passed **vacuously** on an empty PID list | the phase must be **authorized** explicitly, and an empty PID list does not establish it |
| the status command was not consulted | an **indeterminate** status refuses the phase |
| the output was captured whole and sliced afterwards | the capture is bounded **during** the execution (64 KiB per stream) |
| only the leader of the process tree was killed on a timeout | the whole **tree** is terminated, and the children are verified to be gone |
| the `RLIMIT_AS` fallback claimed to be a limit | the fallback reports that its effect is **not verified** |
