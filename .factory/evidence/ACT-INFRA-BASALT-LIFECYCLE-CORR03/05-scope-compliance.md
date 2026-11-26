# 05 — The scope

| The scope | The compliance |
| --------- | -------------- |
| the existing fixture and the qualification runner are reused | the Nim fixture was extended; no new test file and no new runner |
| only the necessary witnesses are added | eleven scenarios were added, all of them for a named counterexample |
| no repeated full-suite runs | the focused qualification was run repeatedly; the broader gate was run **once** at the closure |
| no benchmark reruns, no model downloads, no model hashing, no conversion, no live engine operations | none were performed; the compiler toolchain of the Linux build is a build dependency, not a model |
| no Factory infrastructure changes | the existing evidence hierarchy is reused: the qualification JSON and the reports of this ACT are updated in place |
| no upstream patch | the residency rules were derived from the pinned implementation as it is |
| the corrections of the first pass are preserved | every correction of the first pass is still in place and still witnessed |
# 05 (amendment) — The scope

| The scope | The compliance |
| --------- | -------------- |
| the existing fixture is reused | it was extended; no new test file and no new runner |
| only the affected behavioural checks are run | the focused run of the fixture, and the role's own tests |
| the final linux/amd64 executable is rebuilt with the pinned compiler | it is, through `build.sh` and a cross C compiler |
| no SSH to the inference host | none: the build and the checks are local |
| no live activation, model hashing, conversion, download or benchmark | none |
| no new framework, watchdog or broad refactoring | none: the corrections are inside the existing seams |
| no repeated full-suite campaign | the broad gate of the previous amendment stands |
| no another review bundle | the existing bundle and archive were updated in place |
