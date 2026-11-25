#!/bin/sh
# The activation wrapper of the Basalt engine.
#
# This wrapper is **not** an activation mechanism any more. It is a thin,
# argument-translating front end of the single activation authority of the
# role, `basalt_transaction.py`.
#
# The predecessor's wrapper had two owners: it armed a detached watchdog
# (`basalt_watchdog.sh`) *and* it could restore the incumbent itself on the
# timeout path. Two owners of one restore race, the watchdog was armed
# after the incumbent was already stopped in the Ansible path, and a failed
# status command could be read as "the incumbent is stopped". The ACT
# forbids all of that.
#
# Everything is now the transaction's:
#
#   * the exclusive activation lock;
#   * the persistent transaction identity and state;
#   * the validated incumbent recovery contract;
#   * the positive acknowledgement that the recovery is armed;
#   * the fail-closed discovery of the incumbent's state;
#   * the incumbent's shutdown only after that acknowledgement;
#   * the verification that the incumbent's processes and GPU allocations
#     are released;
#   * the engine's startup under one identified supervisor;
#   * the verification of the model identity, the context, an authenticated
#     inference and the residency;
#   * the single rollback owner;
#   * the bounded, idempotent rollback;
#   * the verification that the engine stopped before the incumbent is
#     restored;
#   * the full verification of the incumbent's restoration;
#   * the explicit commit.
#
# Usage: activate_basalt.sh [READY_TIMEOUT]

set -eu

STATE=${BASALT_STATE_DIR:-/opt/basalt/state}
TRANSACTION=${BASALT_TRANSACTION:-$STATE/basalt_transaction.py}
RECOVERY=${BASALT_RECOVERY:-$STATE/basalt_recovery.py}
UNIT=${BASALT_SERVICE_NAME:-basalt}
RECOVERY_UNIT=${BASALT_RECOVERY_UNIT:-basalt-recovery}
RELEASE=${BASALT_RELEASE_DIR:-/opt/basalt/basalt-v0.5.7-linux-x64}
BASE_URL=${BASALT_BASE_URL:-http://127.0.0.1:18081}
KEY=${BASALT_API_KEY_FILE:-/opt/basalt/keys/basalt.key}
MODEL=${BASALT_MODEL_ALIAS:-qwen3.8-flash-next-iq3_s}
CONTROL=${BASALT_STRATA_CONTROL:-/root/.local/share/strata/components/control/0.1.61}
PY=${BASALT_STRATA_PYTHON:-$CONTROL/python/bin/python3.12}
PROFILE=${BASALT_STRATA_PROFILE:-launch-iq3_s-128k}
CONTEXT=${BASALT_MAX_CONTEXT:-131072}
WAIT=${1:-${BASALT_READY_TIMEOUT:-1200}}

if [ ! -f "$TRANSACTION" ]; then
    echo "the activation transaction $TRANSACTION is not installed" >&2
    exit 2
fi

exec "$PY" "$TRANSACTION" \
    --state-dir "$STATE" \
    --profile "$PROFILE" \
    --control "$CONTROL/strata.py" \
    --python "$PY" \
    --unit "$UNIT" \
    --recovery-unit "$RECOVERY_UNIT" \
    --release-dir "$RELEASE" \
    --base-url "$BASE_URL" \
    --key-file "$KEY" \
    --model "$MODEL" \
    --expected-context "$CONTEXT" \
    --restore-timeout "$WAIT"
