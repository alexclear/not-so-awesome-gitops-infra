#!/bin/bash
# The witnesses of the **production recovery boundary**.
#
# The witnesses drive the **production controller** and the **production
# units** of the role on a disposable runner. The engine commands are
# harmless substitutes: the witnesses observe the ownership of the
# control groups, the life of the units and the durable record, and they
# never start an inference engine.
#
# The witnesses are:
#
#   W1  a failed activation after the shutdown of the incumbent restores
#       the incumbent under **its own** persistent unit;
#   W2  the activation's unit terminates and the restored incumbent
#       remains operational;
#   W3  the termination of the reconciliation does not destroy the
#       restored incumbent;
#   W4  an unknown resource ownership prevents the start of the incumbent;
#   W5  the adoption of an unmanaged incumbent cannot interrupt it before
#       a valid durable recovery obligation exists;
#   W6  the drift of the installed unit cannot override the verified
#       persisted restoration target;
#   W7  a controller whose identity differs from the qualified artifact
#       cannot mutate the incumbent.
#
# Usage: bash scripts/basalt_recovery_boundary_witnesses.sh
set -u

ROOT=/opt/basalt
STATE=$ROOT/state
CONFIG=$ROOT/basaltctl.json
CONTROLLER=$ROOT/bin/basaltctl
INCUMBENT_UNIT=basalt-qual-incumbent.service
ENGINE_UNIT=basalt-qual-engine.service
ACTIVATE_UNIT=basalt-qual-activate.service
RECONCILE_UNIT=basalt-qual-reconcile.service
CONTROL=$ROOT/incumbent-control.sh
LEDGER=/usr/local/bin/nvidia-smi
RECEIPTS=$ROOT/boundary-receipts.txt

failures=0
receipt() { echo "$1: $2 ${3:-}" | tee -a "$RECEIPTS"; }
pass() { receipt "$1" "PASS" "${2:-}"; }
fail() { receipt "$1" "FAIL" "${2:-}"; failures=$((failures + 1)); }

cleanup() {
  systemctl stop "$INCUMBENT_UNIT" >/dev/null 2>&1
  systemctl stop "$ENGINE_UNIT" >/dev/null 2>&1
  systemctl stop "$ACTIVATE_UNIT" >/dev/null 2>&1
  systemctl stop "$RECONCILE_UNIT" >/dev/null 2>&1
  rm -f "$LEDGER" "$CONTROL" /run/systemd/system/$INCUMBENT_UNIT \
        /run/systemd/system/$ENGINE_UNIT /run/systemd/system/$ACTIVATE_UNIT \
        /run/systemd/system/$RECONCILE_UNIT
  systemctl daemon-reload >/dev/null 2>&1
}

prepare() {
  mkdir -p "$ROOT/bin" "$STATE" /var/log/basalt-qual
  cat > "$CONTROL" <<'CONTROL_EOF'
#!/bin/bash
# The disposable control program of the incumbent. It reports that the
# incumbent is running, it starts a long-lived process whose command line
# carries the pattern that the controller discovers, and it stops it.
case "${2:-}" in
  status)
    # The program reports the **real** state of the incumbent: a program
    # that always says that it is running makes the decision of the
    # restoration ambiguous, and the restoration refuses to start an
    # incumbent that it believes to be running.
    if pgrep -f 'strata --serve' > /dev/null 2>&1; then
      echo "launch-iq3_s-128k: ready  instance qual"
    else
      echo "launch-iq3_s-128k: stopped"
    fi
    ;;
  start)
    setsid bash -c 'exec -a "strata --serve" sleep 100000' >/dev/null 2>&1 &
    ;;
  stop)
    pkill -f 'strata --serve' >/dev/null 2>&1
    ;;
esac
exit 0
CONTROL_EOF
  chmod +x "$CONTROL"
  cat > "$LEDGER" <<'LEDGER_EOF'
#!/bin/sh
# The disposable discovery of the card: no process holds it.
exit 0
LEDGER_EOF
  chmod +x "$LEDGER"
  cat > /run/systemd/system/$ENGINE_UNIT <<'ENGINE_EOF'
[Unit]
Description=the disposable engine of the witnesses

[Service]
Type=oneshot
ExecStart=/bin/false
ENGINE_EOF
  cp /opt/basalt/witness-units/$INCUMBENT_UNIT /run/systemd/system/
  cp /opt/basalt/witness-units/$ACTIVATE_UNIT /run/systemd/system/
  cp /opt/basalt/witness-units/$RECONCILE_UNIT /run/systemd/system/
  systemctl daemon-reload
}

write_config() {
  # The configuration of the witnesses. The controller's identity is the
  # identity of the installed executable, and the incumbent's unit is the
  # unit of the persistent service.
  local digest=$1
  local unit=${2:-$INCUMBENT_UNIT}
  local state=${3:-$STATE}
  local controller=${4:-$CONTROLLER}
  cat > "$CONFIG" <<CONFIG_EOF
{
  "state_dir": "$state",
  "engine_unit": "$ENGINE_UNIT",
  "reconcile_unit": "$RECONCILE_UNIT",
  "incumbent": {
    "control": "$CONTROL",
    "python": "/bin/sh",
    "profile": "launch-iq3_s-128k",
    "process_match": "strata --serve",
    "unit": "$unit"
  },
  "engine": {
    "base_url": "http://127.0.0.1:18081",
    "key_file": "$ROOT/keys/basalt.key",
    "model": "fixture",
    "expected_context": 1024,
    "log_path": "/var/log/basalt-qual/engine.log",
    "cache_dir": "/var/log/basalt-qual/cache",
    "residency_components": ["experts_gpu=resident"]
  },
  "artifact": {
    "path": "$ROOT/model.bin",
    "sha256": "$(sha256sum $ROOT/model.bin | cut -d' ' -f1)",
    "size": 0
  },
  "controller": {"path": "$controller", "sha256": "$digest"},
  "budgets": {
    "stop_timeout_s": 30, "restore_timeout_s": 120, "load_timeout_s": 10,
    "max_restore_attempts": 2, "poll_s": 1, "command_timeout_s": 30,
    "http_timeout_ms": 1000, "lock_wait_s": 30
  }
}
CONFIG_EOF
}

incumbent_pid() { pgrep -f 'strata --serve' | head -1; }
incumbent_group() { systemctl show "$INCUMBENT_UNIT" -p ControlGroup --value; }
process_group() { cat /proc/$1/cgroup | sed -n 's/^0:://p'; }
record_phase() { python3 -c "import json,sys;print(json.load(open('$STATE/recovery.json'))['phase'])" 2>/dev/null; }

prepare
: > "$RECEIPTS"
echo "the disposable model pack" > "$ROOT/model.bin"
DIGEST=$(sha256sum "$CONTROLLER" | cut -d' ' -f1)
write_config "$DIGEST"

# --- W4: an unknown resource ownership prevents the start -------------------
# The card's ledger is **unknown**: the discovery fails. The restoration
# must not start the incumbent, because it cannot establish that the card
# is free.
systemctl stop "$INCUMBENT_UNIT" >/dev/null 2>&1
pkill -f 'strata --serve' >/dev/null 2>&1
cat > /usr/local/bin/nvidia-smi <<'UNKNOWN_EOF'
#!/bin/sh
exit 1
UNKNOWN_EOF
chmod +x /usr/local/bin/nvidia-smi
systemctl start "$ACTIVATE_UNIT" >/dev/null 2>&1
sleep 5
PHASE=$(record_phase)
if [ "$PHASE" = "RESTORED" ]; then
  fail W4 "the incumbent was started while the ownership of the card was unknown"
else
  pass W4 "the record is $PHASE and the incumbent was not started"
fi
rm -f /usr/local/bin/nvidia-smi
cat > /usr/local/bin/nvidia-smi <<'LEDGER_EOF'
#!/bin/sh
exit 0
LEDGER_EOF
chmod +x /usr/local/bin/nvidia-smi

# --- W3: the reconciliation restores the incumbent --------------------------
# The obligation of the failed activation is unresolved. The
# reconciliation restores the incumbent, and the termination of the
# reconciliation's unit must not destroy it.
systemctl start "$RECONCILE_UNIT" >/dev/null 2>&1
sleep 5
systemctl stop "$RECONCILE_UNIT" >/dev/null 2>&1
sleep 2
PID=$(incumbent_pid)
if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null; then
  pass W3 "the incumbent (pid $PID) survived the termination of the reconciliation"
else
  fail W3 "the incumbent did not survive the termination of the reconciliation"
fi

# --- W1 and W2: the failed activation and the ownership ---------------------
# The activation runs in **its own** unit, the engine's unit fails, and
# the recovery restores the incumbent under its own persistent unit.
rm -rf "$STATE"; mkdir -p "$STATE"
write_config "$DIGEST"
systemctl stop "$INCUMBENT_UNIT" >/dev/null 2>&1
pkill -f 'strata --serve' >/dev/null 2>&1
systemctl start "$ACTIVATE_UNIT" >/dev/null 2>&1
sleep 8
PHASE=$(record_phase)
if [ "$PHASE" = "RESTORED" ]; then
  pass W1 "the failed activation restored the incumbent and the record is RESTORED"
else
  fail W1 "the record is $PHASE after the failed activation"
fi
# The activation's unit is over, and the incumbent is alive under its own
# unit.
PID=$(incumbent_pid)
GROUP=$(incumbent_group)
PGROUP=$(process_group "$PID")
ACTIVE=$(systemctl is-active "$INCUMBENT_UNIT")
if [ -n "$PID" ] && [ "$ACTIVE" = "active" ] && [ "$GROUP" = "$PGROUP" ] && [ -n "$GROUP" ]; then
  pass W2 "the incumbent (pid $PID) is alive in the control group $PGROUP of $INCUMBENT_UNIT"
else
  fail W2 "the incumbent is not alive in the control group of its own unit (pid=$PID group=$PGROUP unit=$GROUP active=$ACTIVE)"
fi

# --- W6: the drift of the installed unit ------------------------------------
# The persisted record names the unit of the restoration. The installed
# configuration is changed to another unit, and the restoration must
# still start the **persisted** target.
write_config "$DIGEST" "basalt-qual-drifted.service"
cat > /run/systemd/system/basalt-qual-drifted.service <<'DRIFTED_EOF'
[Unit]
Description=the drifted unit of the installed configuration

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/true
DRIFTED_EOF
systemctl daemon-reload
systemctl stop "$INCUMBENT_UNIT" >/dev/null 2>&1
pkill -f 'strata --serve' >/dev/null 2>&1
systemctl start "$RECONCILE_UNIT" >/dev/null 2>&1
sleep 6
PID=$(incumbent_pid)
GROUP=$(incumbent_group)
ACTIVE=$(systemctl is-active "$INCUMBENT_UNIT")
if [ -n "$PID" ] && [ "$ACTIVE" = "active" ] && [ -n "$GROUP" ]; then
  pass W6 "the drift of the installed unit did not override the persisted target ($INCUMBENT_UNIT)"
else
  fail W6 "the restoration followed the drifted unit (pid=$PID active=$ACTIVE)"
fi
rm -f /run/systemd/system/basalt-qual-drifted.service
systemctl daemon-reload
write_config "$DIGEST"

# --- W5: the adoption cannot interrupt the incumbent before the obligation --
# The incumbent runs **outside** its unit. The activation cannot persist
# its recovery obligation, and it must not interrupt the incumbent.
pkill -f 'strata --serve' >/dev/null 2>&1
setsid bash -c 'exec -a "strata --serve" sleep 100000' >/dev/null 2>&1 &
sleep 1
BEFORE=$(incumbent_pid)
rm -rf /opt/basalt/unwritable
mkdir -p /opt/basalt/unwritable
chmod 500 /opt/basalt/unwritable
write_config "$DIGEST" "$INCUMBENT_UNIT" "/opt/basalt/unwritable/state"
systemctl start "$ACTIVATE_UNIT" >/dev/null 2>&1
sleep 6
AFTER=$(incumbent_pid)
if [ -n "$BEFORE" ] && [ "$BEFORE" = "$AFTER" ] && kill -0 "$AFTER" 2>/dev/null; then
  pass W5 "the incumbent (pid $AFTER) was not interrupted before a durable obligation existed"
else
  fail W5 "the incumbent was interrupted before the recovery obligation was durable (before=$BEFORE after=$AFTER)"
fi
chmod 700 /opt/basalt/unwritable
rm -rf /opt/basalt/unwritable
write_config "$DIGEST"

# --- W7: the identity of the controller --------------------------------------
# The installed controller is not the qualified artifact: it may not
# mutate the incumbent.
write_config "0000000000000000000000000000000000000000000000000000000000000000"
systemctl start "$ACTIVATE_UNIT" >/dev/null 2>&1
sleep 5
PHASE=$(record_phase)
PID=$(incumbent_pid)
if [ -n "$PID" ] && kill -0 "$PID" 2>/dev/null && [ "$PHASE" != "RESTORED" ]; then
  pass W7 "the controller with a different identity was refused and the incumbent is untouched"
else
  fail W7 "the controller with a different identity was not refused (pid=$PID phase=$PHASE)"
fi
write_config "$DIGEST"

echo "the witnesses that failed: $failures" | tee -a "$RECEIPTS"
cleanup
exit $failures
