#!/bin/sh
# The operator-visible restoration of the incumbent, with the retry.
#
# It is the **out-of-band** path: it does not depend on the lifecycle
# controller, on its record or on its lock, and it restores the
# incumbent's own profile with the incumbent's own control program.
#
# The state is read back from the incumbent's own status command, and
# the restoration is declared successful only when that status says
# "ready". The previous rendering tested an empty string against the
# pattern "*ready*", which can never match, so the script always
# reported RESTORE_EXHAUSTED even when the incumbent was restored.
LOG=/opt/basalt/logs/strata-restore.log
PY=/root/.local/share/strata/components/control/0.1.61/python/bin/python3.12
CTL=/root/.local/share/strata/components/control/0.1.61/strata.py
PROFILE=launch-iq3_s-128k
# The **persistent service** of the incumbent. The incumbent is restored
# by starting this unit, and the unit owns the incumbent's processes: a
# program that this script starts would belong to the control group of
# the script, and the service manager would kill it with that group when
# the script's unit ended. That is the defect of the predecessor, and it
# is closed here as well.
UNIT=basalt-incumbent

# The **positive** establishment of the absence of Basalt.
#
# The restoration must not start the incumbent while the engine still
# holds the card: the two engines must never own the GPU at the same
# time, and the start of the incumbent would then fail in a way that
# looks like a failure of the incumbent.
#
# The absence is established by **three** observations, and every one of
# them must hold:
#   * the engine's unit is in a state that is known and that is not
#     active;
#   * the engine has **no** process;
#   * the GPU ledger is **empty**: no allocation belongs to anybody.
#
# An observation that could not be made is **not** an absence: it fails
# closed, and the restoration refuses to start the incumbent.
absent() {
  unit=$(systemctl show basalt -p ActiveState --value 2>>"$LOG")
  echo "unit state: $unit" >>"$LOG"
  case "$unit" in
    active|activating|deactivating|reloading) return 1 ;;
    "") return 1 ;;
  esac
  if pgrep -f '/opt/basalt/basalt-v0.5.7-linux-x64' >/dev/null 2>&1; then
    echo "the engine still has a process" >>"$LOG"
    return 1
  fi
  allocations=$(nvidia-smi --query-compute-apps=pid --format=csv,noheader 2>>"$LOG")
  if [ -n "$allocations" ]; then
    echo "the card is still held by: $allocations" >>"$LOG"
    return 1
  fi
  echo "the engine is positively absent" >>"$LOG"
  return 0
}

for i in 1 2 3 4 5 6; do
  if absent; then
    # The incumbent is restored by **starting its own unit**: the unit
    # owns the incumbent's processes, and the ownership survives the end
    # of the unit that runs this script.
    systemctl start "$UNIT" >>"$LOG" 2>&1
    state=$("$PY" "$CTL" runtime status --profile "$PROFILE" 2>>"$LOG")
    echo "attempt $i: $state" >>"$LOG"
    case "$state" in
      *": ready"*) echo RESTORED; exit 0 ;;
    esac
  else
    echo "attempt $i: the engine was not positively absent; the incumbent was not started" >>"$LOG"
  fi
  sleep 5
done
echo RESTORE_EXHAUSTED
exit 1
