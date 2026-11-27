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
# The **lock** of the lifecycle controller. The emergency restoration is
# out of band, but it is **not** a second lifecycle authority: it must
# not run while the controller is mutating the incumbent. The lock is
# the controller's own exclusive ownership, and the emergency path
# refuses to start the incumbent while it is held.
LOCK=/opt/basalt/state/lifecycle.lock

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
  # The **discovery** of the card is **checked**: a failed discovery is
  # **not** an empty ledger. The predecessor ignored the exit status of
  # nvidia-smi, and a discovery that failed looked exactly like a card
  # that nobody held: the emergency restoration then started the
  # incumbent while the engine still held the card.
  allocations=$(nvidia-smi --query-compute-apps=pid --format=csv,noheader 2>>"$LOG")
  status=$?
  if [ "$status" -ne 0 ]; then
    echo "the discovery of the card failed with the status $status" >>"$LOG"
    return 1
  fi
  if [ -n "$allocations" ]; then
    echo "the card is still held by: $allocations" >>"$LOG"
    return 1
  fi
  echo "the engine is positively absent" >>"$LOG"
  return 0
}

# The **concurrent lifecycle mutation** is excluded: the controller's
# own lock is taken for the duration of the emergency restoration, and
# the restoration is refused while the controller holds it.
#
# The lock is the **same lock** that the controller takes, and it is
# taken with the **same primitive**: the controller holds an advisory
# whole-file lock with ``lockf`` (an fcntl lock), and this path holds it
# with an fcntl lock as well. The shell's ``flock`` is a **different**
# lock on Linux -- a flock(2) lock does not exclude an fcntl lock -- and
# it is therefore not used here: a lock that does not exclude the
# controller's lock is not an exclusion.
#
# The lock belongs to the process that holds it, and it survives an
# ``exec``. The helper therefore takes the lock and **execs** this
# script: the restoration runs under the lock of the controller, and it
# is refused while that lock is held.
SCRIPT=$(cd "$(dirname "$0")" && pwd)/$(basename "$0")
mkdir -p "$(dirname "$LOCK")" 2>>"$LOG" || true
if [ "${1:-}" != "--locked" ]; then
  "$PY" - "$LOCK" "$SCRIPT" "$@" <<'PYTHON_EOF' 2>>"$LOG"
import fcntl, os, sys

lock, script = sys.argv[1], sys.argv[2]
descriptor = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
try:
    fcntl.lockf(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    # The lifecycle controller holds the lock: the emergency
    # restoration is refused, and it starts nothing.
    sys.exit(75)
os.execv(script, [script] + sys.argv[3:] + ["--locked"])
PYTHON_EOF
  status=$?
  if [ "$status" -eq 75 ]; then
    echo "the lifecycle controller holds the lock; the emergency restoration is refused" >>"$LOG"
    echo RESTORE_EXHAUSTED
    exit 1
  fi
  exit $status
fi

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
