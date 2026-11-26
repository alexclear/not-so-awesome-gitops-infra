# 04 — The build and the qualification

* The final executable was built with the **pinned** compiler, in a
  Linux environment, for the deployment target:

  | | |
  | --- | --- |
  | the compiler | Nim Compiler Version 2.2.4 [Linux: amd64] |
  | the options | `--os:linux --cpu:amd64 --hints:off -d:release` |
  | the executable | `cc8e053ef6c8391653cc60a0e75ddbe1c302da202a92baf19169c3edc7c22753` |
  | the fixture | `120fcf383987407083af882850b5a43ba5b80a790528eef9cf467c83deb5083d` |
  | the ELF | 64-bit LSB pie, x86-64, dynamically linked against `libc.so.6` only |

* The **binding**: the digests of the ten built sources are identical to
  the digests of the reviewed tree, and the focused fixture was executed
  against that exact source on that target (thirty scenarios, thirty
  passes).
* The systemd qualification used **disposable** units in an isolated
  systemd instance: the `OnFailure` trigger, the successful case that
  triggers nothing, and the lock race with and without the ordering.
* The ansible qualification of the role: 229 tests, no failure.

**Limitation.** The production units were not installed in the system
manager of the host, and the residency evidence was not exercised against
a live engine: the preserved start-up log of the pinned release and
synthetic generations are the reference of the parsing rules.
# 04 (amendment) — The build and the focused qualification

* The final **linux/amd64** executable was rebuilt with the pinned
  compiler 2.2.4 through `nim/basaltctl/build.sh` and a cross C
  compiler (`zig cc -target x86_64-linux-gnu`):

  | | |
  | --- | --- |
  | the executable | `cffb949a3cb38e0579461514d8396d145f2396dec279b6951999c7188870d7a5` |
  | the ELF | 64-bit LSB pie, x86-64, dynamically linked against the Linux loader |

* The **focused** behavioural checks were run against the identical
  source: thirty-four scenarios, thirty-four passes. The linux/amd64
  binary was built here and was **not** executed here: no SSH to the
  inference host is permitted in this amendment.
* The role's ansible tests: 234 tests, no failure. The broad gate was
  not repeated.
