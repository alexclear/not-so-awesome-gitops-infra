# 04 — the build qualification

The qualification was performed on a **Linux** host, and the qualified
executable was **executed** there. The result is not a cross-compilation
claim.

| | |
| --- | --- |
| compiler | `Nim Compiler Version 2.2.4 [Linux: amd64]` |
| build command | `nim/basaltctl/build.sh` |
| options | `--os:linux --cpu:amd64 --mm:orc --panics:on --stackTrace:on --lineTrace:on -d:release` |
| target | Linux amd64 |
| executable SHA-256 | `abba2d9e465907fe6bb8ec5429faf9babf80f39e132f9b58dfbfe7864461085e` |
| ELF identity | 64-bit LSB pie executable, x86-64, dynamically linked, interpreter `/lib64/ld-linux-x86-64.so.2` |
| dynamic dependencies | `linux-vdso.so.1`, `libc.so.6`, `/lib64/ld-linux-x86-64.so.2` |
| behavioural test | 12 passed, 0 failed, exit code 0 |

The compiler is pinned: `build.sh` refuses to run with another version,
and it states the target explicitly, so that a build on another host
cannot produce an executable for the wrong system.

The build happens in a fixed directory (`/tmp/basaltctl-qualification`),
so that the digest of the executable does not depend on where the
sources happened to be unpacked.

The runtime checks are **not** disabled: the bounds are on, the panics
are on, the stack traces are on and the memory manager is the reference
counting one with the cycle collector.

The fixture's own output is in `raw/behaviour.log`, the build's own
output is in `raw/build.log`, the identity of the executable is in
`raw/identity.txt`, and the compact machine-readable result is in
`results/qualification.json`.

## The toolchain on the build host

The build host did not carry a compiler. The Nim 2.2.4 Linux
distribution was fetched into a temporary directory of the operator's
home, it was used for the build and for the fixture, and it was removed
afterwards. **No compiler was installed on the inference host**, and no
service, no engine and no unit was touched.
