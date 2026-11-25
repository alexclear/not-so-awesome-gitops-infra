# 00 — the entry and the state of the repository

| | |
| --- | --- |
| ACT | `ACT-INFRA-BASALT-LIFECYCLE-CORR02` |
| predecessor | `ACT-INFRA-BASALT-OPERATIONAL-CLOSURE-01` |
| entry HEAD | `995d0c87d49d183561a773e1e1ae12c91e670f9a` |
| subject commit | `bbfa50a` (the implementation and the quiet build) |
| subject tree | `c09945e2fa8eaf838861eb07a0829d48d418b6c6` |
| risk | R3 |
| mode | SOURCE_ONLY / CONSERVATION |

The predecessor's evidence is preserved: `.factory/evidence/ACT-INFRA-BASALT-OPERATIONAL-CLOSURE-01`,
`.factory/evidence/ACT-INFRA-BASALT-STRATA-COMPARISON-CORR01`,
`docs/operations/basalt-operational-closure-01.md`,
`docs/operations/basalt-strata-comparison-corr01.md` and the review archive
`basalt-operational-closure-01-review.tar.gz` are untouched.

The predecessor's gate summary was regenerated for this ACT: the scope is
`ACT-INFRA-BASALT-LIFECYCLE-CORR02` and the scope status is `PARTIAL`.
The performance benchmark of the predecessor stays frozen and is not
re-measured.

The tree at the entry carried:

* `ansible/roles/basalt/files/basalt_transaction.py` — 1131 lines;
* `ansible/roles/basalt/files/basalt_recovery.py` — 331 lines;
* `ansible/roles/basalt/files/activate_basalt.sh` — 71 lines;
* `ansible/roles/basalt/templates/basalt_recovery.service.j2`;
* the Python qualification of the two deleted modules.

The tree at the subject carries none of them.
