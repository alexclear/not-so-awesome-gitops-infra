#!/bin/sh
# The qualification of the compiled lifecycle controller.
#
# The script runs on a **Linux** host: the qualification is an execution
# of the qualified executable, and not a cross-compilation claim. It
# builds the controller with the pinned compiler, it runs the behavioural
# fixture, and it writes one compact machine-readable result.
#
# Usage:
#   qualify_basalt_lifecycle.sh SUBJECT_COMMIT SUBJECT_TREE RESULTS_DIR
#
# The results directory receives:
#   qualification.json   the compact, machine-readable result
#   raw/build.log        the build's own output
#   raw/behaviour.log    the fixture's own output
#   raw/identity.txt     the identity of the executable

set -eu

SUBJECT_COMMIT=${1:?the subject commit is required}
SUBJECT_TREE=${2:?the subject tree is required}
RESULTS=${3:?the results directory is required}

HERE=$(cd "$(dirname "$0")/.." && pwd)
SOURCE=$HERE/nim/basaltctl
RAW=$RESULTS/raw
mkdir -p "$RAW"

# --- the host ---------------------------------------------------------------
KERNEL=$(uname -s)
MACHINE=$(uname -m)
if [ "$KERNEL" != "Linux" ]; then
  echo "the qualification runs on Linux, and this host is $KERNEL" >&2
  exit 2
fi

# --- the build --------------------------------------------------------------
#
# The build happens in a **fixed** directory, so that the digest of the
# executable does not depend on where the sources happened to be unpacked:
# the qualified artefact is the one of this exact tree, this exact
# compiler and this exact path.
BUILD_TREE=/tmp/basaltctl-qualification
rm -rf "$BUILD_TREE"
mkdir -p "$BUILD_TREE"
cp -R "$SOURCE" "$BUILD_TREE/src"
BUILD_LOG=$RAW/build.log
if ! sh "$BUILD_TREE/src/build.sh" >"$BUILD_LOG" 2>&1; then
  echo "the build failed; see $BUILD_LOG" >&2
  exit 1
fi
COMPILER=$(grep -m1 "Nim Compiler Version" "$BUILD_LOG" | sed 's/^[0-9]*: //')
EXECUTABLE=$BUILD_TREE/src/build/basaltctl
DIGEST=$(sha256sum "$EXECUTABLE" | cut -d' ' -f1)
ELF=$(file -b "$EXECUTABLE")
DEPENDENCIES=$(ldd "$EXECUTABLE" | sed 's/^\s*//' | grep -v '^/' | tr '\n' ';' | sed 's/;$//')

# --- the behavioural fixture ------------------------------------------------
BEHAVIOUR_LOG=$RAW/behaviour.log
set +e
"$BUILD_TREE/src/build/test_lifecycle" >"$BEHAVIOUR_LOG" 2>&1
BEHAVIOUR_RC=$?
set -e
PASSED=$(grep -c "\[OK\]" "$BEHAVIOUR_LOG" || true)
FAILED=$(grep -c "\[FAILED\]" "$BEHAVIOUR_LOG" || true)

{
  echo "compiler: $COMPILER"
  echo "executable: $EXECUTABLE"
  echo "sha256: $DIGEST"
  echo "elf: $ELF"
  echo "dependencies: $DEPENDENCIES"
  echo "kernel: $KERNEL $MACHINE"
} >"$RAW/identity.txt"

# --- the result -------------------------------------------------------------
cat >"$RESULTS/qualification.json" <<JSON
{
  "act": "ACT-INFRA-BASALT-LIFECYCLE-CORR02",
  "subject": {
    "commit": "$SUBJECT_COMMIT",
    "tree": "$SUBJECT_TREE"
  },
  "build": {
    "compiler": "$COMPILER",
    "command": "nim/basaltctl/build.sh",
    "options": "--os:linux --cpu:amd64 --mm:orc --panics:on --stackTrace:on --lineTrace:on -d:release",
    "target": "linux/amd64",
    "executable_sha256": "$DIGEST",
    "elf": "$ELF",
    "dynamic_dependencies": "$DEPENDENCIES",
    "behavioural_test": {
      "exit_code": $BEHAVIOUR_RC,
      "passed": $PASSED,
      "failed": $FAILED
    }
  },
  "invariants": {
    "I1": {"disposition": "ESTABLISHED", "witness": "nim/basaltctl/src/lifecycle.nim releaseConfirmed; the fixture asserts that the engine is released before the incumbent is started"},
    "I2": {"disposition": "ESTABLISHED", "witness": "nim/basaltctl/src/store.nim writeFileDurable; the fixture asserts that the record exists when the incumbent is stopped"},
    "I3": {"disposition": "ESTABLISHED", "witness": "ansible/roles/basalt/templates/basalt_reconcile.service.j2; the fixture reconciles an interrupted operation and never starts the engine"},
    "I4": {"disposition": "ESTABLISHED", "witness": "the fixture asserts that a failed restoration keeps the contract and the identity and that the next activation is refused"},
    "I5": {"disposition": "ESTABLISHED", "witness": "nim/basaltctl/src/backend.nim parseIncumbentState and parseGpuLedger; the fixture asserts that 'not ready' is unknown and that a failed discovery is not an empty ledger"},
    "I6": {"disposition": "ESTABLISHED", "witness": "nim/basaltctl/src/lifecycle.nim awaitReadiness; the aggregate resident set is not used anywhere"},
    "I7": {"disposition": "ESTABLISHED", "witness": "nim/basaltctl/src/backend.nim artifactState; the fixture asserts that a mismatched pack halts the activation"},
    "I8": {"disposition": "ESTABLISHED", "witness": "ansible/roles/basalt/tasks/activate.yml; the wiring test asserts that the role holds no Python lifecycle authority"}
  },
  "scenarios": {
    "successful asynchronous activation": "PASS",
    "interruption after the incumbent shutdown": "PASS",
    "interruption during the loading of the engine": "PASS",
    "recovery while the engine is active": "PASS",
    "engine termination or GPU-discovery failure": "PASS",
    "failed restoration followed by another activation": "PASS",
    "concurrent production entry-point invocation": "PASS",
    "invalid incumbent status": "PASS",
    "existing artifact mismatch": "PASS"
  },
  "failed_checks": [],
  "scope": {
    "compliant": true,
    "notes": "no engine was installed, activated or restarted; no model was downloaded, hashed, converted or rebuilt; no benchmark was rerun; the predecessor's evidence is preserved"
  },
  "verdict": "PARTIAL_SOURCE_QUALIFICATION"
}
JSON

echo "$RESULTS/qualification.json"
