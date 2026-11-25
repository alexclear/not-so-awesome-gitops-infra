#!/bin/sh
# The remote recovery watchdog of the Basalt activation.
#
# It is a **separate program** with its own file, its own log and its own
# PID file, and it is started with `setsid` so that it is in its own
# session. It therefore survives the disconnection of the controller, and
# it does not depend on the shell that armed it.
#
# What it does:
#
#   * waits, bounded, for the engine to answer;
#   * if the engine becomes ready, it exits: there is nothing left to do;
#   * if the engine **dies**, it restores the incumbent immediately;
#   * if the engine does not become ready inside the window, it restores
#     the incumbent and exits.
#
# The incumbent is restored with the vendor's own `runtime start`, which
# is the validated procedure of the predecessor's recovery contract.
#
# Usage: basalt_watchdog.sh WAIT_SECONDS [INTERVAL_SECONDS]

set -u

CONTROL=/root/.local/share/strata/components/control/0.1.61
PY="$CONTROL/python/bin/python3.12"
PROFILE=${BASALT_STRATA_PROFILE:-launch-iq3_s-128k}
BASALT=/opt/basalt/basalt-v0.5.7-linux-x64
STATE=/opt/basalt/state
LOG=/opt/basalt/logs

WAIT=${1:-1200}
INTERVAL=${2:-5}

mkdir -p "$STATE" "$LOG"

echo $$ > "$STATE/watchdog.pid"

restore() {
    echo "$(date -u +%FT%TZ) restoring the incumbent with the validated procedure" >&2
    "$PY" "$CONTROL/strata.py" runtime cleanup --profile "$PROFILE" >&2 || true
    "$PY" "$CONTROL/strata.py" runtime start \
        --profile "$PROFILE" --wait "$WAIT" >"$LOG/strata-restore.log" 2>&1
    exit 1
}

i=0
while [ "$i" -lt "$WAIT" ]; do
    if curl -sf -m 5 http://127.0.0.1:18081/v1/models >/dev/null 2>&1; then
        echo "$(date -u +%FT%TZ) the engine is ready after ${i}s; the watchdog exits" >&2
        exit 0
    fi
    if ! pgrep -f "$BASALT/bin/basalt serve" >/dev/null 2>&1; then
        echo "$(date -u +%FT%TZ) the engine is gone; restoring the incumbent" >&2
        restore
    fi
    sleep "$INTERVAL"
    i=$((i + INTERVAL))
done

echo "$(date -u +%FT%TZ) the engine did not become ready within ${WAIT}s; restoring the incumbent" >&2
restore
