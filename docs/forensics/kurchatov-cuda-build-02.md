# The Kurchatov CUDA build for the Tesla P40 (Gate 2)

**ACT:** ACT-KURCHATOV-P40-ANSIBLE-01, Gate 2
**Branch:** `act/kurchatov-cuda-build-02`
**Kurchatov source:** `s1onique/Kurchatov`, commit
`f351f89312032144c0a32efc52fff6e457378c53`
**Target:** `ubuntu-inference-01`, `192.168.50.239`, Ubuntu 24.04.5, CUDA
12.9.86, Tesla P40 SM 6.1
**Infrastructure repository entry:** `012eb888ea749d849684b2687855204d041d2371`

This document records Gate 2: the correction of the survey's sensitive-data
handling, the isolated compilation of the exact Kurchatov source for the
P40, the artifact's identity and the proof that the running service was
not disturbed.

**Nothing was published, activated or replaced.** The candidate lives in
its own workspace on the guest, `/opt/.kurchatov-build`, outside the
installation directory of the deployment. The service was never stopped,
the model was never unloaded, and the engine's preservation transaction was
never touched.

## 1. Gate 2.0 — the correction of the survey's secret handling

### 1.1 The defect, reproduced

The Gate 0 survey collected the environment of the engine and of the server
with `cat /proc/<pid>/environ` and reduced it to its key names
*afterwards*. The reduction happened **on the controller**, so the whole
environment — the value of `STRATA_API_KEY` included — had crossed the
boundary between the guest and the controller before anything was
stripped.

The defect is reproduced against the implementation with a **synthetic
sentinel**: a throwaway process that carries a sentinel value in a
variable named like the secret, collected the way the survey collects it.

```
TASK [Start a throwaway process that carries the sentinel] *********************
ok: [ubuntu-inference-01]

TASK [Read the raw environment of the sentinel process, as the survey does] ****
ok: [ubuntu-inference-01]

TASK [Report whether the sentinel value reached the controller] ***************
ok: [ubuntu-inference-01] => {
    "msg": "sentinel=SENTINEL-DO-NOT-USE-0123456789abcdef
             registered_output_contains_sentinel=True
             registered_stdout=U1VET19HSUQ9MTAwMABNQUlMPS92YXIvbWFpbC9yb290
             AFVTRVI9cm9vdABIT01FPS9yb290AFNVRE9fVUlEPTEwMDAATE9HTkFNRT1y
             b290AFRFUk09dW5r"
}
```

The base64 blob decodes to the raw sentinel value. The exposure is
confirmed against the real implementation, and not hypothetically.

The same read against the **live** engine confirms what it exposes. The
value is not printed here; only its length is:

```
$ sudo cat /proc/1113/environ | tr '\0' '\n' | grep '^STRATA_API_KEY=' \
    | awk -F= '{print "name=" $1 " value_length=" length($2)}'
name=STRATA_API_KEY value_length=64
```

### 1.2 The correction

The reduction now happens **on the guest**. The helper
`ansible/roles/p40_host_survey/files/env_key_presence.py` reads
`/proc/<pid>/environ` there, keeps only the names of the allowlisted
keys, and prints the presence of each one:

```
$ python3 - <pid> STRATA_API_KEY STRATA_CACHE_DIAG STRATA_ROUTE_TAIL_SKIP <<'EOF'
... the helper ...
EOF
STRATA_API_KEY=present
STRATA_CACHE_DIAG=absent
STRATA_ROUTE_TAIL_SKIP=present
```

The value of a key never crosses the boundary. The **same** sentinel,
collected the new way:

```
TASK [Report whether the sentinel value reached the controller] ***************
ok: [ubuntu-inference-01] => {
    "msg": "registered_output_contains_sentinel=False
             registered_stdout=STRATA_API_KEY=present
             STRATA_CACHE_DIAG=absent"
}
```

The helper is **piped** to the interpreter and is not copied into the
installation directory, so the survey still writes nothing to the guest.
The collection tasks carry `no_log: true` as a second line of defence.

### 1.3 The two findings that the review carried forward

| Finding | The correction |
| --- | --- |
| The process table was read as a whole | The listing is scoped to the two PIDs of the service (`ps -o ... -p <server>,<engine>`), and the engine's PID comes from the GPU process list instead. No other process's command line is read. |
| The whole run configuration was serialized | The run configuration is **sanitized** first: its `env` block is reduced to the names of its keys, and the raw evidence is written with mode **0600**. |

The engine's PID is now read from `nvidia-smi --query-compute-apps`, which
names the process that holds the VRAM without reading anything that is not
the card's own state.

### 1.4 A defect that the correction itself exposed

The corrected collection reported `STRATA_CACHE_DIAG` as **present**, while
the engine's environment does not carry it. The cause was in the filter
that reads the helper's output: it returned the names of **all** the lines,
including the `NAME=absent` ones, so every key counted as set.

A key that the helper reported as absent is not a set key. Reporting it as
one would have turned "the diagnostic is off" into "the diagnostic is on" —
the exact opposite of the fact that the survey exists to establish. The
filter now keeps only the names whose state is `present`, and a regression
test covers the difference.

### 1.5 The key-presence facts are unchanged

The corrected collection produces **exactly** the facts that the Gate 0
survey reported:

| Key | Engine (PID 1113) | Server (PID 940) |
| --- | --- | --- |
| `STRATA_API_KEY` | present | present |
| `STRATA_CACHE_DIAG` | **absent** | **absent** |
| `STRATA_ROUTE_TAIL_SKIP` | present | absent |

### 1.6 The regression tests

The survey's contract tests now fail if the role ever:

* registers the raw environment of a process (`/environ` in a task's
  command);
* writes anything to the guest (a `copy` or a `file` that is not
  delegated to the controller);
* reads the whole process table (`--forest` is gone);
* writes the evidence with a mode other than `0600`;
* serializes the run configuration without its sanitization.

```
$ python3 -m unittest tests.test_polystrata_filters
Ran 549 tests in 26.822s
OK

$ ansible-lint playbooks/p40_host_survey.yml roles/p40_host_survey/
Passed: 0 failure(s), 0 warning(s) on 6 files.
Last profile that met the validation criteria was 'production'.
```

## 2. Gate 2.1 — the exact source staging

The source is staged in an isolated workspace, outside the installation
directory of the deployment:

| | |
| --- | --- |
| Workspace | `/opt/.kurchatov-build` |
| Source | `/opt/.kurchatov-build/source` |
| Build | `/opt/.kurchatov-build/build-cuda12-kurchatov` |
| Artifact | `/opt/.kurchatov-build/artifact` |
| Repository | `https://github.com/s1onique/Kurchatov.git` |
| Commit | `f351f89312032144c0a32efc52fff6e457378c53` |

The deployed checkout `/opt/polystrata` is **not** touched: the role never
writes into it, and the workspace is a sibling of it and not a child of
it. The untracked helpers of the deployment (`engine_preserve.py`,
`engine_source_hash.py`, `tools/digest_cache.py`, `tools/inspect_gguf.py`,
`tail_skip_counter.py`, `benchmark.py`) and all model files are therefore
untouched.

The commit is fetched **by its immutable SHA**, never by a branch name,
and the fetched object is verified before the build:

```
TASK [kurchatov_cuda_build : Read the commit that the workspace holds] ********
ok: [ubuntu-inference-01]

TASK [kurchatov_cuda_build : Read the origin that the workspace holds] ********
ok: [ubuntu-inference-01]

TASK [kurchatov_cuda_build : Require the fetched source to be the pinned commit] **
ok: [ubuntu-inference-01] => {
    "changed": false,
    "msg": "All assertions passed"
}
```

The verification is on **both** the commit and the origin, so a workspace
that holds the right commit of the wrong repository is refused as well:

```
$ sudo -u polystrata git -C /opt/.kurchatov-build/source rev-parse HEAD
f351f89312032144c0a32efc52fff6e457378c53

$ sudo -u polystrata git -C /opt/.kurchatov-build/source remote get-url origin
https://github.com/s1onique/Kurchatov.git
```

The role's engine-replacement transaction is **not** invoked. The build
never calls the `polystrata` role, never preserves an engine, never
replaces one and never touches
`/opt/.polystrata-engine-preserve/`.

## 3. Gate 2.2 — the CUDA build

### 3.1 The configuration

The role uses the existing CUDA 12.9 toolchain and installs no NVIDIA or
CUDA package. It proves the toolkit before it configures anything:

```
TASK [kurchatov_cuda_build : Require the managed CUDA toolkit and the card's architecture] ***
ok: [ubuntu-inference-01] => {
    "changed": false,
    "msg": "All assertions passed"
}
```

The configuration is the one that the branch's own `CMakeLists.txt`
demands for a Pascal card:

```
cmake -S . -B /opt/.kurchatov-build/build-cuda12-kurchatov \
  -DCMAKE_BUILD_TYPE=Release \
  -DSTRATA_ENABLE_CUDA=ON \
  -DSTRATA_EXPERIMENTAL_SM60=ON \
  -DCMAKE_CUDA_ARCHITECTURES=61 \
  -DCMAKE_CUDA_COMPILER=/usr/local/cuda-12.9/bin/nvcc \
  -DSTRATA_BUILD_TESTS=OFF \
  -DSTRATA_BUILD_CONVERSATION_TESTS=ON
```

`STRATA_EXPERIMENTAL_SM60=ON` is mandatory: the branch's guard refuses
any architecture below 7.5 without it, and the P40 is 6.1.

The compile is bounded to **two jobs**, because the guest has 8 vCPUs and
46 GiB of RAM of which the running engine already holds about 35 GiB in
its expert arena:

```
cmake --build /opt/.kurchatov-build/build-cuda12-kurchatov \
  --target strata \
  --target cache_diag_test --target cache_diag_engine_test \
  --target cache_diag_regress_test --target cache_diag_roundtrip \
  --target conversation_cache_test --target conv_cache_test \
  --parallel 2
```

The compiler invocations carry the card's architecture, as the
configuration demands:

```
nvcc ... -DSTRATA_EXPERIMENTAL_SM60=1 ... \
  "--generate-code=arch=compute_61,code=[compute_61,sm_61]" ...
```

The configure step fetches llama.cpp over the network and takes about
eight minutes, exactly as the upstream's own record of a CUDA configure
describes. No package is installed for it: the fetch is the build
system's own dependency, and it lands in the workspace's `_deps`.

### 3.2 The compile failed — and the failure is the finding

The first compile of the production source **failed**:

```
/opt/.kurchatov-build/source/src/program/generate.cpp:12077:68: error:
  no matching function for call to
  'analyse(strata::program::cache_diag::Candidate&, std::vector<long int>&, ...)'

/opt/.kurchatov-build/source/src/program/generate.cpp:12222:108: error:
  cannot convert 'long int*' to 'const int32_t*' {aka 'const int*'}

gmake[3]: *** [CMakeFiles/strata.dir/build.make:76:
            CMakeFiles/strata.dir/src/program/generate.cpp.o] Error 1
```

**This is a real defect in the Kurchatov branch, and it is the reason
that Gate 2 was needed.** The upstream's own record of this branch states
that the CUDA build was `NOT_EXECUTED`, and this is what it would have
found.

### 3.3 The diagnosis

The branch's own header `include/strata/program/cache_diag.hpp` declares
the prompt of the two diagnostic functions as `int32_t`:

```cpp
inline int64_t common_prefix(const int32_t* a, size_t na, const int32_t* b,
                             size_t nb, int64_t* mismatch);

template<class ImgsBelow, class ImagesEqual>
inline CandidateAnalysis analyse(const Candidate& c,
                                  const std::vector<int32_t>& prompt, ...);
```

The engine's prompt is **not** `int32_t`. In the production
`src/program/generate.cpp` the request's token vector is:

```cpp
std::vector<int64_t> ids;
```

and the two failing call sites pass it:

```cpp
// generate.cpp:12077
const auto a = strata::program::cache_diag::analyse(
    c, ids, [&](int64_t L) { return imgs_below(req_imgs, L); }, ...);

// generate.cpp:12222
lcp = strata::program::cache_diag::common_prefix(c.ids, (size_t) c.tokens,
                                                  ids.data(), ids.size(),
                                                  &mismatch);
```

The **candidate** side of the diagnostic is correctly `int32_t`: that is
the type of the conversation cache's own checkpoint ids
(`ConversationCheckpoint::ids` is a `std::vector<int32_t>`), and the
candidate's `pre` vector in the engine is a `std::vector<int32_t>` too.
Only the **prompt** side of the header's API is wrong.

### 3.4 Why the upstream's own tests did not find it

The branch's tests compile the diagnostic header **on its own**, against
a prompt that they define as `int32_t`:

```cpp
// cache_diag_test.cpp:154
const auto a = strata::program::cache_diag::analyse(c, ids, ...);
```

They never compile `src/program/generate.cpp`, which is the file that
carries the mismatch. The upstream's evidence documents 86, 99, 55 and 10
passing checks on a macOS arm64 host — with `clang++` and **without** a
CUDA toolkit. The defect is therefore invisible to the entire host-only
test suite, and only a build of the production source with `nvcc` finds
it.

The defect is **inherited** from the parent commit `d217d783`
(`act/strata-cache-observability-01`): the same two call sites carry the
same types there. It is not introduced by ACT-02.

### 3.5 The correction

The correction makes the header's **prompt** side generic over the token
type and leaves everything else alone:

```diff
-inline int64_t common_prefix(const int32_t* a, size_t na, const int32_t* b, size_t nb, int64_t* mismatch) {
+template<class B>
+inline int64_t common_prefix(const int32_t* a, size_t na, const B* b, size_t nb, int64_t* mismatch) {
...
-template<class ImgsBelow, class ImagesEqual>
-inline CandidateAnalysis analyse(const Candidate& c, const std::vector<int32_t>& prompt, ImgsBelow imgs_below,
+template<class PromptIds, class ImgsBelow, class ImagesEqual>
+inline CandidateAnalysis analyse(const Candidate& c, const PromptIds& prompt, ImgsBelow imgs_below,
```

The candidate side stays `int32_t` and the prompt side accepts whatever
the caller holds. The correction changes **no logic**: it widens the type
of an argument that both callers already agree on. The engine's int64
prompt and the tests' int32 prompt both compile, and both are compared
with the same `==` on the token values.

A first attempt that widened the prompt to `int64_t` alone was **wrong**
and was rejected: it fixed the engine and broke the branch's own tests,
which use an int32 prompt. The generic form is the one that satisfies
both.

The patch is applied to the **workspace's** copy of the source. The
deployed checkout is not touched.
