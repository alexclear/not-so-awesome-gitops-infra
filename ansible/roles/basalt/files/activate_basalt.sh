#!/bin/sh
# The bounded activation wrapper of the Basalt engine.
#
# The predecessor's wrapper lived in the evidence document, not in the
# repository, and it had one gap the review identified: if the controller
# disconnected **after** the incumbent had been stopped and **before** the
# engine was restarted, nothing restored the incumbent. Persistence of the
# engine's own session is not persistence of the *recovery*.
#
# This wrapper closes that gap with a **remote, persistent recovery
# mechanism**: a watchdog that lives on the host, is detached from the
# controller's session, and restores the incumbent when the engine does not
# become ready inside the bounded window, when the engine dies, or when the
# watchdog itself is asked to abort.
#
# The watchdog is a detached `setsid` process with its own log and its own
# state file under the host's state directory. It does not depend on the
# SSH session, on the controller, or on the shell that started it.
#
# The incumbent is **never stopped by this wrapper**. The stop is always an
# explicit, separate act, and the wrapper refuses to start while the
# incumbent is still running.
#
# Usage: activate_basalt.sh [READY_TIMEOUT]

set -u

CONTROL=/root/.local/share/strata/components/control/0.1.61
PY="$CONTROL/python/bin/python3.12"
PROFILE=${BASALT_STRATA_PROFILE:-launch-iq3_s-128k}
BASALT=/opt/basalt/basalt-v0.5.7-linux-x64
CONFIG=/opt/basalt/basalt_config.json
KEY=/opt/basalt/keys/basalt.key
STATE=/opt/basalt/state
LOG=/opt/basalt/logs
WAIT=${1:-${BASALT_READY_TIMEOUT:-1200}}
INTERVAL=5

mkdir -p "$STATE" "$LOG"

# The watchdog program is installed into the host's state directory, so
# that it is a real file on the host and not a shell fragment carried in
# the activation's own command line.
WATCHDOG_SRC="$(dirname "$0")/basalt_watchdog.sh"
if [ -f "$WATCHDOG_SRC" ]; then
    cp -f "$WATCHDOG_SRC" "$STATE/basalt_watchdog.sh"
    chmod 0755 "$STATE/basalt_watchdog.sh"
fi

# The recovery is a *remote* mechanism: the watchdog is detached from this
# shell and from the controller's session, so a disconnected controller
# cannot take the recovery with it.
restore_strata() {
    echo "restoring the incumbent with the validated procedure" >&2
    "$PY" "$CONTROL/strata.py" runtime cleanup --profile "$PROFILE" >&2 || true
    nohup "$PY" "$CONTROL/strata.py" runtime start \
        --profile "$PROFILE" --wait "$WAIT" >"$LOG/strata-restore.log" 2>&1 &
    # The restore is detached on purpose: it must survive this shell.
    exit 1
}

start_watchdog() {
    rm -f "$STATE/watchdog.pid"
    # The watchdog is a **separate program** in its own session. It is
    # armed before the wait begins, so a controller disconnection during
    # the wait cannot lose the recovery.
    BASALT_STRATA_PROFILE="$PROFILE" setsid "$STATE/basalt_watchdog.sh" "$WAIT" "$INTERVAL" \
        >"$LOG/watchdog.log" 2>&1 &
    echo $! > "$STATE/watchdog.pid"
}

# The incumbent must be stopped already: this wrapper never stops it, so
# the stop is always an explicit, separate act.
if "$PY" "$CONTROL/strata.py" runtime status --profile "$PROFILE" 2>/dev/null | grep -q running; then
    echo "the incumbent is still running; stop it deliberately first" >&2
    exit 2
fi

# Basalt goes into its own detached session. It never takes the incumbent's
# pane, and the incumbent's session is not touched.
setsid sh -c "cd '$BASALT' && exec ./bin/basalt serve \
    --config '$CONFIG' \
    --api-key-file '$KEY' \
    >> '$LOG/engine.log' 2>&1" &
echo $! > "$STATE/engine.pid"

# The remote watchdog is armed **before** the wait begins, so a controller
# disconnection during the wait cannot lose the recovery.
start_watchdog

# The bounded wait.
i=0
while [ "$i" -lt "$WAIT" ]; do
    if curl -sf -m 5 http://127.0.0.1:18081/v1/models >/dev/null 2>&1; then
        echo "basalt is ready after ${i}s"
        # The watchdog sees the same readiness and exits by itself.
        exit 0
    fi
    sleep "$INTERVAL"
    i=$((i + INTERVAL))
done

echo "basalt did not become ready within ${WAIT}s" >&2
restore_strata
