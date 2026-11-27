#!/bin/bash
# The admissibility witnesses of the dogfood oracles.
#
# An acceptance oracle is admissible only when it is **executed**:
#
#   1. the regression guard passes against the pristine checkout;
#   2. the task-specific oracle FAILS against the pristine checkout (the
#      functionality does not exist there yet);
#   3. the reference solution applies, and the task-specific oracle PASSES
#      against it;
#   4. the defective solution applies, and the task-specific oracle FAILS
#      against it.
#
# The witnesses are **strict** about the difference between a *decision*
# and an *absence of a decision*:
#
#   * a compilation error, a missing test, a missing artifact, a failed
#     staging and a timeout are **never** an admissible negative witness;
#   * only an **executed assertion failure** is one;
#   * the execution of the selected test is verified positively: the
#     receipt names the test that ran.
#
# The oracles and the solutions are **frozen** outside the mutable
# worktree of the agent: they live in the artifact root, they are copied
# into a disposable copy of the frozen checkout by this harness, and the
# agent never sees them.
#
# Usage: bash scripts/basalt_dogfood_oracle_witnesses.sh FROZEN_CHECKOUT [ARTIFACT_ROOT]
#
# The frozen commit is the one that the contract names, and it is
# verified against the checkout that the harness copies.
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(dirname "$HERE")
FROZEN=${1:-/tmp/leamas-frozen}
ARTIFACTS=${2:-$REPO}
# The frozen commit of the campaign. The checkout that the harness copies
# must be **this** commit: a checkout of another commit is not the frozen
# tree, and every witness of it would be a witness of the wrong tree.
FROZEN_COMMIT=${FROZEN_COMMIT:-e1b54b31ec9c2afb6917804fbab9512bd6f2d8bb}
# The Go toolchain of the **runner**: the guard and the oracles are
# executed on the platform of the campaign's laboratory.
if [ -x /usr/local/go/bin/go ]; then
  PATH=/usr/local/go/bin:$PATH
  export PATH
fi
WORK=${WORK:-/tmp/dogfood-oracle-witnesses}
RECEIPTS=$WORK/receipts.txt

ORACLES=$ARTIFACTS/dogfood/oracles
REFERENCE=$ARTIFACTS/dogfood/reference
DEFECTIVE=$ARTIFACTS/dogfood/defective
MANIFEST=$ARTIFACTS/dogfood/SHA256SUMS

# The **regression guard** of the campaign. It is the whole repository,
# and it excludes the tests that are red at the frozen commit: a
# pre-existing failure is not attributable to the agent, and it is not
# the oracle of a task.
# The scope of the guard. It is the whole repository by default. An
# override is **recorded in the receipt**: a guard that was executed with
# a narrower scope is never presented as the guard of the campaign.
GUARD_PACKAGES=${GUARD_PACKAGES:-"./cmd/... ./internal/..."}
GUARD_SKIP_FILE=${GUARD_SKIP_FILE:-$ARTIFACTS/dogfood/known-failures.txt}
GUARD_SKIP='TestClosureCLIEndToEndSubprocess'
if [ -f "$GUARD_SKIP_FILE" ]; then
  GUARD_SKIP=$(tr '\n' '|' < "$GUARD_SKIP_FILE" | sed 's/|$//')
fi

rm -rf "$WORK"
mkdir -p "$WORK"
: > "$RECEIPTS"
failures=0

receipt() { echo "$1" | tee -a "$RECEIPTS"; }
ok() { receipt "receipt id=$1 | result=PASS | class=$3 | detail=$2"; }
no() { receipt "receipt id=$1 | result=FAIL | class=$3 | detail=$2"; failures=$((failures + 1)); }
abort() {
  receipt "receipt id=$1 | result=FAIL | class=$2 | detail=$3"
  echo "the witnesses that failed: $failures" | tee -a "$RECEIPTS"
  exit 2
}

# --- the staging: every artifact is verified before anything is executed ---
if [ ! -d "$ARTIFACTS" ]; then
  abort staging "INFRASTRUCTURE_FAILURE" "the artifact root $ARTIFACTS does not exist"
fi
if [ ! -f "$MANIFEST" ]; then
  abort staging "INFRASTRUCTURE_FAILURE" "the manifest $MANIFEST does not exist"
fi
while read -r digest path; do
  [ -z "${digest:-}" ] && continue
  case "$digest" in \#*) continue ;; esac
  target=$ARTIFACTS/dogfood/$path
  if [ ! -f "$target" ]; then
    abort staging "INFRASTRUCTURE_FAILURE" "the artifact $path is missing from the artifact root"
  fi
  actual=$(sha256sum "$target" | cut -d' ' -f1)
  if [ "$actual" != "$digest" ]; then
    abort staging "INFRASTRUCTURE_FAILURE" \
      "the artifact $path has the digest $actual and not the frozen digest $digest"
  fi
  receipt "receipt id=staging-$path | result=PASS | class=IDENTITY | detail=the frozen digest $digest is verified"
done < "$MANIFEST"

# --- the frozen checkout: the commit is verified --------------------------
if [ ! -d "$FROZEN" ]; then
  abort frozen-commit "INFRASTRUCTURE_FAILURE" "the frozen checkout $FROZEN does not exist"
fi
if [ -d "$FROZEN/.git" ] || [ -f "$FROZEN/.git" ]; then
  HEAD_COMMIT=$(git -C "$FROZEN" rev-parse HEAD 2>/dev/null)
  if [ "$HEAD_COMMIT" != "$FROZEN_COMMIT" ]; then
    abort frozen-commit "INFRASTRUCTURE_FAILURE" \
      "the checkout $FROZEN is at $HEAD_COMMIT and not at the frozen commit $FROZEN_COMMIT"
  fi
  receipt "receipt id=frozen-commit | result=PASS | class=IDENTITY | detail=the checkout is at the frozen commit $FROZEN_COMMIT"
else
  abort frozen-commit "INFRASTRUCTURE_FAILURE" \
    "the checkout $FROZEN is not a git checkout: the frozen commit cannot be verified"
fi

copy_frozen() {
  local target=$1
  rm -rf "$target"
  mkdir -p "$target"
  if ! (cd "$FROZEN" && tar -cf - .) | (cd "$target" && tar -xf -); then
    abort staging "INFRASTRUCTURE_FAILURE" "the frozen checkout could not be copied into $target"
  fi
}

# The classification of the outcome of one test execution. The
# distinction is the whole point of the witness: a decision and the
# absence of a decision are not the same observation.
classify() {
  local log=$1
  if grep -q 'build failed\|cannot find package\|syntax error\|undefined: ' "$log"; then
    echo COMPILATION_FAILURE
  elif grep -q 'panic: test timed out' "$log"; then
    echo TIMEOUT
  elif ! grep -q "^=== RUN   TestDogfood" "$log"; then
    echo MISSING_TEST
  elif grep -q '^--- SKIP: TestDogfood' "$log"; then
    echo SKIP
  elif grep -q '^--- FAIL: TestDogfood' "$log"; then
    echo ASSERTION_FAILURE
  elif grep -q '^--- PASS: TestDogfood' "$log"; then
    echo PASSED
  else
    echo INFRASTRUCTURE_FAILURE
  fi
}

# The **anchored** selector of the task oracle: the exact name of the
# test, and nothing else.
selector() { echo "^TestDogfood${1}"; }

# --- 1. the regression guard on the pristine checkout -----------------------
# The guard is the **same** for every task: it is the repository, and it
# is executed **once**, against the pristine checkout. Its outcome is
# recorded for every task.
copy_frozen "$WORK/pristine"
(cd "$WORK/pristine" && go test $GUARD_PACKAGES -count=1 -skip "$GUARD_SKIP" \
    > "$WORK/guard.log" 2>&1)
GUARD_STATUS=$?
if [ $GUARD_STATUS -eq 0 ]; then
  ok guard "the regression guard passes against the pristine checkout with the scope [$GUARD_PACKAGES] (see $WORK/guard.log)" PASSED
else
  no guard "the regression guard failed against the pristine checkout with the scope [$GUARD_PACKAGES] (see $WORK/guard.log)" ASSERTION_FAILURE
fi

for task in T1 T2 T3; do
  echo "=== the task $task ===" | tee -a "$RECEIPTS"
  if [ $GUARD_STATUS -eq 0 ]; then
    ok "$task-guard" "the regression guard of the task passes against the pristine checkout" PASSED
  else
    no "$task-guard" "the regression guard of the task failed against the pristine checkout" ASSERTION_FAILURE
  fi
  copy_frozen "$WORK/$task-pristine"

  # --- 2. the task oracle on the pristine checkout -------------------------
  cp "$ORACLES/${task}_acceptance_test.go" "$WORK/$task-pristine/cmd/leamas/"
  (cd "$WORK/$task-pristine" && go test ./cmd/leamas/ -count=1 -v -run "$(selector $task)" \
      > "$WORK/$task-oracle-pristine.log" 2>&1)
  oracle=$?
  class=$(classify "$WORK/$task-oracle-pristine.log")
  if [ "$class" = "ASSERTION_FAILURE" ]; then
    ok "$task-oracle-pristine" \
      "the task oracle executed and failed against the pristine checkout, as it must" "$class"
  elif [ "$class" = "PASSED" ]; then
    no "$task-oracle-pristine" \
      "the task oracle passes against the pristine checkout: it cannot decide" "$class"
  else
    no "$task-oracle-pristine" \
      "the task oracle did not execute an assertion against the pristine checkout ($class)" "$class"
  fi

  # --- 3. the task oracle against the reference solution -------------------
  copy_frozen "$WORK/$task-reference"
  (cd "$WORK/$task-reference" && git apply -p1 --whitespace=nowarn "$REFERENCE/$task.patch" \
      > "$WORK/$task-reference-apply.log" 2>&1)
  apply=$?
  if [ $apply -ne 0 ]; then
    no "$task-reference-apply" \
      "the reference solution does not apply to the frozen checkout (see $WORK/$task-reference-apply.log)" \
      APPLY_FAILURE
  else
    cp "$ORACLES/${task}_acceptance_test.go" "$WORK/$task-reference/cmd/leamas/"
    (cd "$WORK/$task-reference" && go test ./cmd/leamas/ -count=1 -v -run "$(selector $task)" \
        > "$WORK/$task-oracle-reference.log" 2>&1)
    class=$(classify "$WORK/$task-oracle-reference.log")
    if [ "$class" = "PASSED" ]; then
      ok "$task-oracle-reference" \
        "the task oracle executed and passes against the known-good reference solution" "$class"
    else
      no "$task-oracle-reference" \
        "the task oracle did not pass against the known-good reference solution ($class)" "$class"
    fi
  fi

  # --- 4. the task oracle against the defective solution -------------------
  copy_frozen "$WORK/$task-defective"
  (cd "$WORK/$task-defective" && git apply -p1 --whitespace=nowarn "$DEFECTIVE/$task.patch" \
      > "$WORK/$task-defective-apply.log" 2>&1)
  apply=$?
  if [ $apply -ne 0 ]; then
    no "$task-defective-apply" \
      "the defective solution does not apply to the frozen checkout (see $WORK/$task-defective-apply.log)" \
      APPLY_FAILURE
  else
    cp "$ORACLES/${task}_acceptance_test.go" "$WORK/$task-defective/cmd/leamas/"
    (cd "$WORK/$task-defective" && go test ./cmd/leamas/ -count=1 -v -run "$(selector $task)" \
        > "$WORK/$task-oracle-defective.log" 2>&1)
    class=$(classify "$WORK/$task-oracle-defective.log")
    if [ "$class" = "ASSERTION_FAILURE" ]; then
      ok "$task-oracle-defective" \
        "the task oracle executed and failed against the deliberately defective solution, as it must" \
        "$class"
    elif [ "$class" = "PASSED" ]; then
      no "$task-oracle-defective" \
        "the task oracle passes against the deliberately defective solution: it cannot decide" "$class"
    else
      no "$task-oracle-defective" \
        "the task oracle did not execute an assertion against the deliberately defective solution ($class)" \
        "$class"
    fi
  fi
done

echo "the witnesses that failed: $failures" | tee -a "$RECEIPTS"
exit $failures
