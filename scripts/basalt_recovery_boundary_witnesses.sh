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
#       remains operational, and the observation is bound to the
#       identity of the operation, of the invocation and of the process;
#   W3  the termination of the reconciliation does not destroy the
#       restored incumbent;
#   W4  an unknown resource ownership prevents the start of the incumbent;
#   W5  the adoption of an unmanaged incumbent cannot interrupt it before
#       a valid durable recovery obligation exists, and the persistence
#       failure is established positively;
#   W6  the drift of the **effective** configuration of the persistent
#       service cannot authorise the execution of an unauthorised target;
#   W7  an unqualified controller that runs while the configuration names
#       the qualified artifact cannot mutate the incumbent.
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
CONTROL_LOG=/var/log/basalt-qual/control.log
ACTIVATE_LOG=/var/log/basalt-qual/activate.log
RECONCILE_LOG=/var/log/basalt-qual/reconcile.log
UNAUTHORIZED=$ROOT/unauthorized-exec.marker
UNAUTHORIZED_STOP=$ROOT/unauthorized-stop.marker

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
#
# Every invocation is **logged**. The log is the evidence of the
# mutations of the incumbent: a witness that claims that the incumbent
# was not stopped or not started must show it, and a record phase alone
# says nothing about the mutations that preceded it.
LOG=/var/log/basalt-qual/control.log
mkdir -p /var/log/basalt-qual
printf '%s %s\n' "$(date +%s)" "${2:-none}" >> "$LOG"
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
record_field() {
  # One field of the durable recovery record. The record is the evidence
  # of the obligation, and the fields of it are read from the file itself.
  python3 -c "import json,sys;print(json.load(open('$STATE/recovery.json')).get('$1',''))" 2>/dev/null
}
effective_unit_digest() {
  # The digest of the **effective** execution configuration of a unit: the
  # very same observation that the controller makes. The witness computes
  # it independently, so that the drift that the witness claims is a real
  # drift of the effective configuration.
  systemctl show "$1" -p ExecStart -p ExecStop -p FragmentPath -p DropInPaths 2>/dev/null \
    | sha256sum | cut -d' ' -f1
}
control_mark() {
  # The current length of the log of the incumbent's control program. It
  # is the boundary of the observations that follow it.
  local n
  n=$(wc -l < "$CONTROL_LOG" 2>/dev/null | tr -d ' ')
  [ -z "$n" ] && n=0
  echo "$n"
}
control_since() {
  # The invocations of the incumbent's control program after a mark.
  local mark=$1 n
  n=$(wc -l < "$CONTROL_LOG" 2>/dev/null | tr -d ' ')
  [ -z "$n" ] && n=0
  if [ "$n" -le "$mark" ]; then
    return 0
  fi
  tail -n +$(( mark + 1 )) "$CONTROL_LOG"
}
wait_unit_terminated() {
  # The wait of the **termination** of a unit. A witness that observes
  # the state of the incumbent while its own operation is still running
  # observes a race and not a lifecycle.
  local unit=$1 budget=$2 deadline state
  deadline=$(( $(date +%s) + budget ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    state=$(systemctl show "$unit" -p ActiveState --value 2>/dev/null)
    case "$state" in
      inactive|failed) return 0 ;;
    esac
    sleep 1
  done
  return 1
}
unit_invocation() { systemctl show "$1" -p InvocationID --value 2>/dev/null; }
unit_main_status() { systemctl show "$1" -p ExecMainStatus --value 2>/dev/null; }
log_contains() {
  # A phrase in the log of a unit. It is the evidence that a **specific**
  # failure happened, and not merely the absence of a success.
  local file=$1 phrase=$2
  [ -f "$file" ] && grep -q -- "$phrase" "$file"
}
log_mark() {
  # The size of a log, so that a witness reads only the lines that its
  # own operation wrote.
  local file=$1 n
  n=$(wc -c < "$file" 2>/dev/null | tr -d ' ')
  [ -z "$n" ] && n=0
  echo "$n"
}
log_since() {
  local file=$1 mark=$2
  tail -c +$(( mark + 1 )) "$file" 2>/dev/null
}

prepare
: > "$RECEIPTS"
echo "the disposable model pack" > "$ROOT/model.bin"
DIGEST=$(sha256sum "$CONTROLLER" | cut -d' ' -f1)
write_config "$DIGEST"

# --- W4: an unknown resource ownership prevents the start -------------------
# The card's ledger is **unknown**: the discovery fails. The restoration
# must not start the incumbent, because it cannot establish that the card
# is free.
#
# The witness does not classify a record phase as the evidence: the
# evidence is the **log of the incumbent's own control program**. The
# start of the incumbent must never have been invoked.
systemctl stop "$INCUMBENT_UNIT" >/dev/null 2>&1
pkill -f 'strata --serve' >/dev/null 2>&1
cat > /usr/local/bin/nvidia-smi <<'UNKNOWN_EOF'
#!/bin/sh
exit 1
UNKNOWN_EOF
chmod +x /usr/local/bin/nvidia-smi
MARK=$(control_mark)
systemctl start "$ACTIVATE_UNIT" >/dev/null 2>&1
wait_unit_terminated "$ACTIVATE_UNIT" 120
sleep 2
PHASE=$(record_phase)
INVOCATIONS=$(control_since "$MARK")
if echo "$INVOCATIONS" | grep -q ' start$'; then
  fail W4 "the start of the incumbent was invoked while the ownership of the card was unknown"
elif [ "$PHASE" = "RESTORED" ]; then
  fail W4 "the record is RESTORED although the ownership of the card was unknown"
else
  pass W4 "the record is $PHASE and the start of the incumbent was never invoked"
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
systemctl reset-failed "$ENGINE_UNIT" >/dev/null 2>&1
systemctl start "$ACTIVATE_UNIT" >/dev/null 2>&1
# The activation's unit is **over** before anything is observed: a
# witness that observes the incumbent while the activation is still
# running observes a race and not a lifecycle.
TERMINATED=no
if wait_unit_terminated "$ACTIVATE_UNIT" 300; then
  TERMINATED=yes
fi
# The failure of the activation starts the **reconciliation**, and the
# reconciliation restores the incumbent as well. The observation is made
# after the restoration is over too: an observation that is made while a
# restoration is running observes a race and not a lifecycle.
RESTORED=no
DEADLINE=$(( $(date +%s) + 300 ))
while [ "$(date +%s)" -lt "$DEADLINE" ]; do
  if [ "$(record_phase)" = "RESTORED" ] && [ "$(systemctl is-active "$INCUMBENT_UNIT")" = "active" ]; then
    RESTORED=yes
    break
  fi
  sleep 2
done
# The settle: the reconciliation that the failure of the activation
# started must be over before the incumbent is observed.
if wait_unit_terminated "$RECONCILE_UNIT" 300; then
  RECONCILED=yes
else
  RECONCILED=no
fi
sleep 3
ACTIVATION_STATUS=$(unit_main_status "$ACTIVATE_UNIT")
ACTIVATION_INVOCATION=$(unit_invocation "$ACTIVATE_UNIT")
PHASE=$(record_phase)
OPERATION=$(record_field operation_id)
if [ "$PHASE" = "RESTORED" ] && [ -n "$OPERATION" ] && [ "$ACTIVATION_STATUS" != "0" ]; then
  pass W1 "the failed activation (status $ACTIVATION_STATUS) restored the incumbent and the record is RESTORED for the operation $OPERATION"
else
  fail W1 "the record is $PHASE after the failed activation (status=$ACTIVATION_STATUS operation=$OPERATION)"
fi
# The observation is bound to the **completed** operation: the operation
# identity of the durable record, the invocation of the activation's
# unit, the identity of the process of the incumbent and the control
# group that owns it.
PID=$(incumbent_pid)
GROUP=$(incumbent_group)
PGROUP=$(process_group "$PID")
ACTIVE=$(systemctl is-active "$INCUMBENT_UNIT")
ALIVE=no
[ -n "$PID" ] && kill -0 "$PID" 2>/dev/null && ALIVE=yes
if [ "$TERMINATED" = "yes" ] && [ "$RESTORED" = "yes" ] && [ "$RECONCILED" = "yes" ] \
   && [ "$ALIVE" = "yes" ] && [ "$ACTIVE" = "active" ] \
   && [ "$GROUP" = "$PGROUP" ] && [ -n "$GROUP" ] && [ -n "$OPERATION" ] && [ -n "$ACTIVATION_INVOCATION" ]; then
  pass W2 "the operation $OPERATION (invocation $ACTIVATION_INVOCATION) is over and the incumbent (pid $PID) is alive in the control group $PGROUP of $INCUMBENT_UNIT"
else
  fail W2 "the restored incumbent is not bound to the completed operation (terminated=$TERMINATED restored=$RESTORED reconciled=$RECONCILED alive=$ALIVE pid=$PID group=$PGROUP unit=$GROUP active=$ACTIVE operation=$OPERATION invocation=$ACTIVATION_INVOCATION)"
fi

# --- W6: the persisted restoration authority --------------------------------
# A **fresh** recovery obligation is established first: the activation
# fails, the obligation is persisted with the effective configuration of
# the persistent service, and the obligation stays unresolved.
#
# The **effective** execution configuration of the incumbent's own unit
# is then changed to an unauthorised target, and the service manager is
# reloaded so that the drift is real. The controller must never execute
# the unauthorised target: it either restores the verified target or
# refuses the execution while the obligation stays unresolved.
rm -rf "$STATE"; mkdir -p "$STATE"
write_config "$DIGEST"
systemctl reset-failed "$ENGINE_UNIT" >/dev/null 2>&1
systemctl start "$INCUMBENT_UNIT" >/dev/null 2>&1
sleep 2
# The discovery of the card fails, so that the restoration cannot start
# the incumbent and the obligation stays **unresolved**.
cat > "$LEDGER" <<'UNKNOWN_EOF'
#!/bin/sh
exit 1
UNKNOWN_EOF
chmod +x "$LEDGER"
systemctl start "$ACTIVATE_UNIT" >/dev/null 2>&1
wait_unit_terminated "$ACTIVATE_UNIT" 300
sleep 2
PHASE=$(record_phase)
OPERATION=$(record_field operation_id)
BOUND=$(record_field unit_config_digest)
# The drift of the **effective** configuration of the incumbent's unit.
# The unauthorised target leaves a marker behind, and the marker is the
# evidence that it was executed.
cp /run/systemd/system/$INCUMBENT_UNIT "$ROOT/incumbent-unit.orig"
sed -i "s|^ExecStart=.*|ExecStart=/bin/sh -c 'touch $UNAUTHORIZED'|" \
  /run/systemd/system/$INCUMBENT_UNIT
sed -i "s|^ExecStop=.*|ExecStop=/bin/sh -c 'touch $UNAUTHORIZED_STOP'|" \
  /run/systemd/system/$INCUMBENT_UNIT
systemctl daemon-reload
rm -f "$UNAUTHORIZED" "$UNAUTHORIZED_STOP"
DRIFTED_DIGEST=$(effective_unit_digest "$INCUMBENT_UNIT")
MARK=$(control_mark)
systemctl start "$RECONCILE_UNIT" >/dev/null 2>&1
wait_unit_terminated "$RECONCILE_UNIT" 300
sleep 2
AFTER_PHASE=$(record_phase)
AFTER_ERROR=$(record_field last_error)
INVOCATIONS=$(control_since "$MARK")
if [ -f "$UNAUTHORIZED" ] || [ -f "$UNAUTHORIZED_STOP" ]; then
  fail W6 "the unauthorised target of the drifted configuration was executed"
elif [ -n "$BOUND" ] && [ "$DRIFTED_DIGEST" != "$BOUND" ] && [ "$AFTER_PHASE" != "RESTORED" ] \
     && echo "$AFTER_ERROR" | grep -q 'drift'; then
  pass W6 "the effective configuration drifted (bound $BOUND, effective $DRIFTED_DIGEST), the unauthorised target was not executed and the obligation $OPERATION stays $AFTER_PHASE"
else
  fail W6 "the drift was not refused (bound=$BOUND effective=$DRIFTED_DIGEST phase=$AFTER_PHASE error=$AFTER_ERROR marker=$( [ -f "$UNAUTHORIZED" ] && echo present || echo absent ))"
fi
# The unit of the incumbent is restored, and the ledger of the card is
# restored as well.
cp "$ROOT/incumbent-unit.orig" /run/systemd/system/$INCUMBENT_UNIT
systemctl daemon-reload
cat > "$LEDGER" <<'LEDGER_EOF'
#!/bin/sh
# The disposable discovery of the card: no process holds it.
exit 0
LEDGER_EOF
chmod +x "$LEDGER"
write_config "$DIGEST"

# --- W5: the adoption cannot interrupt the incumbent before the obligation --
# The incumbent runs **outside** its unit. The activation cannot persist
# its recovery obligation, and it must not interrupt the incumbent.
#
# The fault is injected at the **durable record boundary**: the path of
# the temporary file of the durable write is occupied by a directory, and
# the write of the record fails with the error of the kernel. The fault
# is deterministic and it is not a permission: the permission of a
# directory does not restrain the root that runs the controller.
rm -rf "$STATE"; mkdir -p "$STATE"
rm -f "$STATE"/recovery.json*
mkdir -p "$STATE/recovery.json.partial"
pkill -f 'strata --serve' >/dev/null 2>&1
setsid bash -c 'exec -a "strata --serve" sleep 100000' >/dev/null 2>&1 &
sleep 1
BEFORE=$(incumbent_pid)
systemctl reset-failed "$ENGINE_UNIT" >/dev/null 2>&1
MARK=$(control_mark)
LOGMARK=$(log_mark "$ACTIVATE_LOG")
systemctl start "$ACTIVATE_UNIT" >/dev/null 2>&1
wait_unit_terminated "$ACTIVATE_UNIT" 300
sleep 2
AFTER=$(incumbent_pid)
ENGINE_STATE=$(systemctl show "$ENGINE_UNIT" -p ActiveState --value 2>/dev/null)
INVOCATIONS=$(control_since "$MARK")
PERSISTED=no
if log_since "$ACTIVATE_LOG" "$LOGMARK" | grep -q 'could not be persisted'; then
  PERSISTED=yes
fi
if [ "$PERSISTED" != "yes" ]; then
  fail W5 "the injected persistence fault did not fail the persistence of the recovery obligation"
elif [ -z "$BEFORE" ] || [ "$BEFORE" != "$AFTER" ] || ! kill -0 "$AFTER" 2>/dev/null; then
  fail W5 "the incumbent was interrupted before the recovery obligation was durable (before=$BEFORE after=$AFTER)"
elif echo "$INVOCATIONS" | grep -qE ' (start|stop)$'; then
  fail W5 "the incumbent was mutated before the recovery obligation was durable ($(echo "$INVOCATIONS" | tr '\n' ' '))"
elif [ "$ENGINE_STATE" != "inactive" ]; then
  fail W5 "the engine was started before the recovery obligation was durable (engine=$ENGINE_STATE)"
else
  pass W5 "the persistence failed at the durable record boundary and the incumbent (pid $AFTER) and the engine were untouched"
fi
rm -rf "$STATE"; mkdir -p "$STATE"
rm -f "$STATE"/recovery.json*
pkill -f 'strata --serve' >/dev/null 2>&1
write_config "$DIGEST"

# --- W7: the identity of the controller --------------------------------------
# The counterexample of the predecessor: an artifact that is **not** the
# qualified one is executed, while the configuration names the qualified
# artifact. The identity of the controller is the identity of the
# **executing** artifact, and not the identity of the pathname that the
# configuration happens to name.
#
# The exit code alone is insufficient: the incumbent must be untouched.
rm -rf "$STATE"; mkdir -p "$STATE"
write_config "$DIGEST"
systemctl start "$INCUMBENT_UNIT" >/dev/null 2>&1
sleep 2
UNQUALIFIED=$ROOT/bin/basaltctl-unqualified
cp "$CONTROLLER" "$UNQUALIFIED"
printf 'the unqualified artifact of the witness\n' >> "$UNQUALIFIED"
chmod +x "$UNQUALIFIED"
UNQUALIFIED_DIGEST=$(sha256sum "$UNQUALIFIED" | cut -d' ' -f1)
if [ "$UNQUALIFIED_DIGEST" = "$DIGEST" ]; then
  fail W7 "the unqualified artifact is indistinguishable from the qualified one"
else
  # The configuration still names the **qualified** artifact, and the
  # unit of the activation runs the unqualified one.
  cp /run/systemd/system/$ACTIVATE_UNIT "$ROOT/activate-unit.orig"
  sed -i "s|^ExecStart=.*|ExecStart=$UNQUALIFIED activate --config $CONFIG|" \
    /run/systemd/system/$ACTIVATE_UNIT
  systemctl daemon-reload
  MARK=$(control_mark)
  LOGMARK=$(log_mark "$ACTIVATE_LOG")
  BEFORE=$(incumbent_pid)
  systemctl start "$ACTIVATE_UNIT" >/dev/null 2>&1
  wait_unit_terminated "$ACTIVATE_UNIT" 300
  sleep 2
  AFTER=$(incumbent_pid)
  STATUS=$(unit_main_status "$ACTIVATE_UNIT")
  INVOCATIONS=$(control_since "$MARK")
  REFUSED=no
  if log_since "$ACTIVATE_LOG" "$LOGMARK" | grep -qE 'not the qualified artifact|is not the installed artifact'; then
    REFUSED=yes
  fi
  if [ "$REFUSED" != "yes" ]; then
    fail W7 "the unqualified controller was not refused with the expected identity failure (status=$STATUS)"
  elif [ -z "$BEFORE" ] || [ "$BEFORE" != "$AFTER" ] || ! kill -0 "$AFTER" 2>/dev/null; then
    fail W7 "the unqualified controller mutated the incumbent (before=$BEFORE after=$AFTER)"
  elif echo "$INVOCATIONS" | grep -qE ' (start|stop)$'; then
    fail W7 "the unqualified controller mutated the incumbent ($(echo "$INVOCATIONS" | tr '\n' ' '))"
  elif [ "$STATUS" = "0" ]; then
    fail W7 "the unqualified controller was not refused (status=$STATUS)"
  else
    pass W7 "the unqualified controller (digest $UNQUALIFIED_DIGEST) was refused with the identity failure (status $STATUS) and the incumbent (pid $AFTER) was untouched"
  fi
  cp "$ROOT/activate-unit.orig" /run/systemd/system/$ACTIVATE_UNIT
  systemctl daemon-reload
  rm -f "$UNQUALIFIED"
fi
write_config "$DIGEST"

echo "the witnesses that failed: $failures" | tee -a "$RECEIPTS"
cleanup
exit $failures
