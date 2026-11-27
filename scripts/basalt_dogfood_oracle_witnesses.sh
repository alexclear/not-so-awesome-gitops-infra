#!/bin/bash
# The admissibility witnesses of the dogfood oracles.
#
# An acceptance oracle is admissible only when it is **executed**:
#
#   1. the regression guard passes against the pristine checkout;
#   2. the task-specific oracle FAILS against the pristine checkout (the
#      functionality does not exist there yet);
#   3. the task-specific oracle PASSES against the known-good reference
#      solution;
#   4. the task-specific oracle FAILS against a deliberately defective
#      solution.
#
# The oracles and the solutions are **frozen** outside the mutable
# worktree of the agent: they live in this repository, they are copied
# into a disposable copy of the frozen checkout by this harness, and the
# agent never sees them.
#
# Usage: bash scripts/basalt_dogfood_oracle_witnesses.sh FROZEN_CHECKOUT
set -u

HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(dirname "$HERE")
ORACLES=$REPO/dogfood/oracles
REFERENCE=$REPO/dogfood/reference
DEFECTIVE=$REPO/dogfood/defective
FROZEN=${1:-/tmp/leamas-frozen}
# The Go toolchain of the **runner**: the guard and the oracles are
# executed on the platform of the campaign's laboratory.
if [ -x /usr/local/go/bin/go ]; then
  PATH=/usr/local/go/bin:$PATH
  export PATH
fi
WORK=${WORK:-/tmp/dogfood-oracle-witnesses}
RECEIPTS=$WORK/receipts.txt

# The **regression guard** of the campaign. It is the whole repository,
# and it excludes the one test that is red at the frozen commit: a
# pre-existing failure is not attributable to the agent, and it is not
# the oracle of a task.
GUARD_PACKAGES="./cmd/... ./internal/..."
# The **pre-existing failures** of the frozen commit. They are excluded
# from the guard, and they are excluded **by name**: a failure that is
# red at the frozen commit is not attributable to the agent, and the
# exclusion is recorded in the receipt. The list is the one that the
# laboratory measured; it is read from the file of the laboratory when
# the file is there, and the failure of the predecessor is always in it.
GUARD_SKIP_FILE=${GUARD_SKIP_FILE:-$REPO/dogfood/known-failures.txt}
GUARD_SKIP='TestClosureCLIEndToEndSubprocess'
if [ -f "$GUARD_SKIP_FILE" ]; then
  GUARD_SKIP=$(tr '\n' '|' < "$GUARD_SKIP_FILE" | sed 's/|$//')
fi

rm -rf "$WORK"
mkdir -p "$WORK"
: > "$RECEIPTS"
failures=0

receipt() { echo "$1" | tee -a "$RECEIPTS"; }
ok() { receipt "$1: PASS $2"; }
no() { receipt "$1: FAIL $2"; failures=$((failures + 1)); }

copy_frozen() {
  local target=$1
  rm -rf "$target"
  mkdir -p "$target"
  (cd "$FROZEN" && tar -cf - .) | (cd "$target" && tar -xf -)
}

# --- 1. the regression guard on the pristine checkout -----------------------
# The guard is the **same** for every task: it is the repository, and it
# is executed **once**, against the pristine checkout. Its outcome is
# recorded for every task.
copy_frozen "$WORK/pristine"
(cd "$WORK/pristine" && go test $GUARD_PACKAGES -count=1 -skip "$GUARD_SKIP" \
    > "$WORK/guard.log" 2>&1)
GUARD_STATUS=$?
if [ $GUARD_STATUS -eq 0 ]; then
  ok "guard" "the regression guard passes against the pristine checkout (see $WORK/guard.log)"
else
  no "guard" "the regression guard failed against the pristine checkout (see $WORK/guard.log)"
fi

for task in T1 T2 T3; do
  echo "=== the task $task ===" | tee -a "$RECEIPTS"
  if [ $GUARD_STATUS -eq 0 ]; then
    ok "$task-guard" "the regression guard of the task passes against the pristine checkout"
  else
    no "$task-guard" "the regression guard of the task failed against the pristine checkout"
  fi
  copy_frozen "$WORK/$task-pristine"

  # --- 2. the task oracle on the pristine checkout -------------------------
  cp "$ORACLES/${task}_acceptance_test.go" "$WORK/$task-pristine/cmd/leamas/"
  (cd "$WORK/$task-pristine" && go test ./cmd/leamas/ -count=1 -run "TestDogfood${task}" \
      > "$WORK/$task-oracle-pristine.log" 2>&1)
  oracle=$?
  if [ $oracle -ne 0 ]; then
    ok "$task-oracle-pristine" "the task oracle fails against the pristine checkout, as it must"
  else
    no "$task-oracle-pristine" "the task oracle passes against the pristine checkout: it cannot decide"
  fi

  # --- 3. the task oracle against the reference solution -------------------
  copy_frozen "$WORK/$task-reference"
  (cd "$WORK/$task-reference" && patch -p1 --batch < "$REFERENCE/$task.patch" \
      > "$WORK/$task-reference-apply.log" 2>&1)
  apply=$?
  if [ $apply -ne 0 ]; then
    no "$task-reference-apply" "the reference solution does not apply to the frozen checkout"
  else
    cp "$ORACLES/${task}_acceptance_test.go" "$WORK/$task-reference/cmd/leamas/"
    (cd "$WORK/$task-reference" && go test ./cmd/leamas/ -count=1 -run "TestDogfood${task}" \
        > "$WORK/$task-oracle-reference.log" 2>&1)
    if [ $? -eq 0 ]; then
      ok "$task-oracle-reference" "the task oracle passes against the known-good reference solution"
    else
      no "$task-oracle-reference" "the task oracle fails against the known-good reference solution (see $WORK/$task-oracle-reference.log)"
    fi
  fi

  # --- 4. the task oracle against the defective solution -------------------
  copy_frozen "$WORK/$task-defective"
  (cd "$WORK/$task-defective" && patch -p1 --batch < "$DEFECTIVE/$task.patch" \
      > "$WORK/$task-defective-apply.log" 2>&1)
  apply=$?
  if [ $apply -ne 0 ]; then
    no "$task-defective-apply" "the defective solution does not apply to the frozen checkout"
  else
    cp "$ORACLES/${task}_acceptance_test.go" "$WORK/$task-defective/cmd/leamas/"
    (cd "$WORK/$task-defective" && go test ./cmd/leamas/ -count=1 -run "TestDogfood${task}" \
        > "$WORK/$task-oracle-defective.log" 2>&1)
    if [ $? -ne 0 ]; then
      ok "$task-oracle-defective" "the task oracle fails against the deliberately defective solution, as it must"
    else
      no "$task-oracle-defective" "the task oracle passes against the deliberately defective solution: it cannot decide"
    fi
  fi
done

echo "the witnesses that failed: $failures" | tee -a "$RECEIPTS"
exit $failures
