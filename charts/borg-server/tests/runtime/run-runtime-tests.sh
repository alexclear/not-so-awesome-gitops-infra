#!/usr/bin/env bash
# borg-server chart runtime qualification.
#
# This is a real end-to-end test of the chart's *binary* contract
# using the system OpenSSH sshd and a locally installed Borg 1.4.x.
# It does NOT replace a live Kubernetes qualification (see README.md
# for what is and is not proven here).
set -euo pipefail

CHART_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
FIXTURES_DIR="$(cd "$(dirname "$0")/../fixtures" && pwd)"
MINIMAL_FIXTURE="$FIXTURES_DIR/minimal.yaml"

# The chart's production contract is that the repository volume is
# mounted at /repository. We honor that contract when rendering the
# chart — the schema's strict regex now requires /repository, not a
# host-writable path. To make the host-side runtime test work without
# weakening the production schema, we render with the minimal fixture
# (which leaves repositoryMountPath at its default of /repository) and
# then post-process the rendered forced command to point at a
# host-writable directory. This separation ensures the production
# schema and templates stay strict; only the test harness adapts.
#
# If you change this, the runtime test stops proving the chart's
# actual production behavior. Do not move the host path into a fixture.
# Locator for the Borg binary. Allow override; default to PATH.
BORG_BIN="${BORG_BIN:-$(command -v borg 2>/dev/null || true)}"
SSHD_BIN="${SSHD_BIN:-/usr/sbin/sshd}"
SSH_BIN="${SSH_BIN:-/usr/bin/ssh}"
SSHKEYGEN_BIN="${SSHKEYGEN_BIN:-/usr/bin/ssh-keygen}"

# The chart's container creates a `borg` user. On the host (this test
# environment) we use the current user. The forced command in
# authorized_keys does not care which Unix user invokes it; what matters
# is that sshd passes the SSH_ORIGINAL_COMMAND through to the forced
# command line. Since we are only validating the *forced-command*
# contract, the user identity is incidental.
TEST_USER="${TEST_USER:-$(id -un)}"

# Pick a high non-privileged port that is unique per run to avoid
# TIME_WAIT collisions with previous runs.
TEST_PORT="${TEST_PORT:-$(( ( RANDOM % 1000 ) + 30000 ))}"

# Workdir.
WORK="$(mktemp -d -t borg-server-runtime-XXXXXX)"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/repo" "$WORK/sshd" "$WORK/home-borg" "$WORK/run" "$WORK/cache"

# Repository mount path. Lives beneath $WORK so the trap on EXIT
# cleans it up. This makes the harness hermetic and idempotent:
# consecutive runs (without any manual /tmp wipe in between) each
# own a fresh repository tree, with a fresh passphrase generated
# below. The previous design used a fixed /tmp/borg-server-runtime/repo
# path that survived across runs, causing "A repository already exists"
# failures and stale-passphrase list errors.
REPO_MOUNT="$WORK/repo"

pass=0
fail=0
fail_msgs=()

ok()   { echo "  PASS $*"; pass=$((pass+1)); }
bad()  { echo "  FAIL $*"; fail=$((fail+1)); fail_msgs+=("$*"); }

# ----- preflight -----

echo "=== Pre-flight ==="
echo "  borg:  $BORG_BIN"
echo "  sshd:  $SSHD_BIN"
echo "  ssh:   $SSH_BIN"

if [ -z "$BORG_BIN" ] || [ ! -x "$BORG_BIN" ]; then
  bad "borg binary not found on PATH; install borgbackup (brew install borgbackup) and retry"
  echo "RESULT: preflight failed"
  exit 1
fi
borg_version="$("$BORG_BIN" --version 2>&1 || true)"
echo "  borg --version: $borg_version"
if ! echo "$borg_version" | grep -q "borg 1.4."; then
  bad "expected Borg 1.4.x; got: $borg_version"
  echo "RESULT: preflight failed"
  exit 1
fi
ok "Borg binary is 1.4.x"

if [ ! -x "$SSHD_BIN" ]; then
  bad "sshd binary not found at $SSHD_BIN"
  exit 1
fi
ok "sshd binary present"

# ----- 1. Generate host key + client key -----

echo
echo "=== Key generation ==="
"$SSHKEYGEN_BIN" -t ed25519 -N '' -C "borg-test-host" -f "$WORK/sshd/host_ed25519" >/dev/null
chmod 0600 "$WORK/sshd/host_ed25519"
ok "Generated Ed25519 host key (RSA intentionally absent)"

"$SSHKEYGEN_BIN" -t ed25519 -N '' -C "test-client" -f "$WORK/client" >/dev/null
chmod 0600 "$WORK/client"
chmod 0644 "$WORK/client.pub"
CLIENT_PUB="$(cat "$WORK/client.pub")"
ok "Generated Ed25519 client key"

# ----- 2. Render the chart and extract the rendered authorized_keys -----

echo
echo "=== Chart render + authorized_keys extraction ==="
# Render the chart with the production minimal fixture. The
# production schema is now strict, so this exercise also validates
# that minimal.yaml is itself a valid production values file.
RENDER="$(helm template borg-server "$CHART_DIR" -f "$MINIMAL_FIXTURE" --namespace backup 2>&1)"

# Verify the rendered forced command uses /repository as the
# chart's production contract asserts.
if ! echo "$RENDER" | grep -qF 'command="borg serve --restrict-to-repository /repository/macbook",restrict'; then
  bad "rendered authorized_keys does not match the production /repository contract"
  echo "expected: command=\"borg serve --restrict-to-repository /repository/macbook\",restrict <key>"
  echo "got (first forced-command line):"
  echo "$RENDER" | grep -o 'command="borg [^"]*"' | head -3
  exit 1
fi
ok "Rendered forced command uses production /repository path"

# Extract authorized_keys from the rendered Secret. Scope to the
# authorized-keys template's section so the awk doesn't leak into
# the next resource.
authorized_keys="$(echo "$RENDER" \
  | awk '
      /^# Source: borg-server\/templates\/authorized-keys.yaml/ { in_doc=1; next }
      in_doc && /^---$/ { in_doc=0; in_ak=0 }
      in_doc && /stringData:/ { in_sd=1; next }
      in_doc && in_sd && /authorized_keys:/ { in_ak=1; next }
      in_doc && in_ak { print }
    ' \
  | sed -e 's/^    //' -e '/^---$/d')"

if [ -z "$authorized_keys" ]; then
  bad "could not extract authorized_keys from rendered Secret"
  echo "--- rendered Secret for debug ---"
  echo "$RENDER" | awk '/^# Source: borg-server\/templates\/authorized-keys.yaml/,/^---$/' | head -30
  exit 1
fi

echo "  --- rendered authorized_keys ---"
echo "$authorized_keys" | sed 's/^/    /'
echo "  ------------------------------"

if ! echo "$authorized_keys" | grep -qF 'command="borg serve --restrict-to-repository /repository/macbook",restrict'; then
  bad "rendered authorized_keys does not contain the expected forced command"
  echo "expected: command=\"borg serve --restrict-to-repository /repository/macbook\",restrict <key>"
  echo "got:      $authorized_keys"
  exit 1
fi
ok "Rendered authorized_keys has the expected forced command for /repository/macbook"

printf '%s\n' "$authorized_keys" > "$WORK/authorized_keys"
chmod 0600 "$WORK/authorized_keys"
ok "Wrote authorized_keys to disk with mode 0600"

# CRITICAL: the chart's rendered authorized_keys contains the fixture's
# FAKE example public key, not the real one we just generated. For the
# SSH auth to succeed, we must rewrite the authorized_keys to use our
# real client key while preserving the chart's exact forced command
# prefix. The contract under test is: sshd's forced command line
# matches what the chart rendered, AND the real client key is
# accepted, AND the forced command runs borg serve.
# Extract the chart's forced-command prefix and re-attach it to the
# real key.
forced_prefix="$(echo "$authorized_keys" \
  | grep -oE '^command="[^"]*",restrict ' | head -1)"
if [ -z "$forced_prefix" ]; then
  bad "could not extract forced-command prefix from rendered authorized_keys"
  exit 1
fi

# Post-render patch 1: the chart's forced command uses /repository
# (the production contract). On the host we don't have a /repository
# directory; we use $REPO_MOUNT instead. This sed replaces the
# rendered path in the forced command with the host path. The
# production schema is left strict; only this test harness adapts.
forced_prefix_patched="$(echo "$forced_prefix" \
  | sed -E "s|--restrict-to-repository /repository|--restrict-to-repository $REPO_MOUNT|")"

# Post-render patch 2: the chart's forced command uses a bare `borg`
# invocation. In the chart's container image, borg is on the default
# PATH. In this host-side test, the login shell (zsh on macOS,
# Nix-managed) does not necessarily have borg in PATH. Substitute
# the absolute path of the local borg binary. The chart's actual
# image contract places borg in the default PATH; this is a
# test-environment adaptation only.
forced_prefix_abs="$(echo "$forced_prefix_patched" \
  | sed -E "s|command=\"borg |command=\"$BORG_BIN |")"

if [ "$forced_prefix_abs" = "$forced_prefix" ]; then
  bad "post-render patch did not change the forced command; cannot adapt to host"
  exit 1
fi
ok "Post-render patches applied: /repository -> $REPO_MOUNT, bare 'borg' -> $BORG_BIN"

printf '%s%s %s\n' "$forced_prefix_abs" "$CLIENT_PUB" "test-client" > "$WORK/authorized_keys"
chmod 0600 "$WORK/authorized_keys"
ok "Wrote patched authorized_keys to disk with mode 0600"

# ----- 3. Render the chart's sshd_config -----

echo
echo "=== sshd_config extraction ==="
sshd_config="$(echo "$RENDER" \
  | awk '
      /^# Source: borg-server\/templates\/sshd-config.yaml/ { in_doc=1; next }
      in_doc && /^---$/ { in_doc=0; in_cfg=0 }
      in_doc && /^data:/ { in_data=1; next }
      in_doc && in_data && /sshd_config:/ { in_cfg=1; next }
      in_doc && in_cfg { print }
    ' \
  | sed -e 's/^    //' -e '/^---$/d')"

if [ -z "$sshd_config" ]; then
  bad "could not extract sshd_config from rendered ConfigMap"
  exit 1
fi

sshd_config_path="$WORK/sshd_config"
# Strip the chart's Port line — we'll inject our own runtime port
# at the top. Substitute host-key / authorized_keys paths to point
# at our $WORK directory.
printf '%s\n' "$sshd_config" \
  | sed \
      -e '/^Port /d' \
      -e "s|/etc/ssh/keys/ssh_host_ed25519_key|$WORK/sshd/host_ed25519|g" \
      -e "s|/home/borg/.ssh/authorized_keys|$WORK/authorized_keys|g" \
  > "$sshd_config_path"

{
  echo "Port $TEST_PORT"
  echo "PidFile $WORK/sshd/sshd.pid"
  echo "HostKey $WORK/sshd/host_ed25519"
  echo "AuthorizedKeysFile $WORK/authorized_keys"
  echo "UseDNS no"
  cat "$sshd_config_path"
} > "$WORK/sshd_config_final"
mv "$WORK/sshd_config_final" "$sshd_config_path"
chmod 0600 "$sshd_config_path"

if "$SSHD_BIN" -t -f "$sshd_config_path" >/dev/null 2>&1; then
  ok "sshd -t validates the chart-rendered sshd_config"
else
  bad "sshd -t rejects the chart-rendered sshd_config"
  "$SSHD_BIN" -t -f "$sshd_config_path" || true
  echo "--- sshd_config for debug ---"
  cat "$sshd_config_path"
  exit 1
fi

# ----- 4. Start sshd in the background -----

echo
echo "=== sshd startup ==="
# Kill any lingering sshd from a previous test run.
pkill -f "sshd -f $sshd_config_path" 2>/dev/null || true
sleep 0.2
"$SSHD_BIN" -f "$sshd_config_path" -E "$WORK/sshd/sshd.log" -e
sleep 0.5
if pgrep -f "sshd -f $sshd_config_path" >/dev/null; then
  ok "sshd started successfully on port $TEST_PORT"
else
  bad "sshd did not start; log:"
  cat "$WORK/sshd/sshd.log" || true
  exit 1
fi

SSHD_PID="$(pgrep -f "sshd -f $sshd_config_path" | head -1)"
trap 'kill "$SSHD_PID" 2>/dev/null || true; rm -rf "$WORK"' EXIT

# Diagnostic: if any test fails, dump diagnostic info but DO NOT exit
# the script. Let the summary report the failures.
dump_diagnostics() {
  if [ -f "$WORK/sshd/sshd.log" ]; then
    echo
    echo "--- sshd log (for diagnosis) ---"
    cat "$WORK/sshd/sshd.log"
  fi
}

# ----- 5. SSH public-key auth succeeds and forces borg serve -----

echo
echo "=== SSH forced-command execution ==="
REPO_DIR="$REPO_MOUNT"
chown -R "$(id -u):$(id -g)" "$REPO_DIR"

export BORG_PASSPHRASE="qualification-test-passphrase"

# borg client URL: the repository path is the absolute path on the
# server (which is what the chart's forced command restricted to).
# Using `./macbook` would be relative to the forced command's
# working directory, which is the restricted repo path itself, so
# `./` would resolve to the repository, not to a parent directory.
# We use the absolute path explicitly.
BORG_REPO_URL="ssh://${TEST_USER}@127.0.0.1:${TEST_PORT}${REPO_MOUNT}/macbook"
BORG_RSH_CMD="ssh -i $WORK/client -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null"

# (a) Initialize the assigned repository.
if BORG_REPO="$BORG_REPO_URL" \
   BORG_RSH="$BORG_RSH_CMD" \
   "$BORG_BIN" init --encryption=repokey-blake2 \
   2>"$WORK/a.init.err" 1>"$WORK/a.init.out"; then
  ok "borg init SUCCEEDED for assigned repository (macbook) — forced command + restrict are honored"
else
  bad "borg init FAILED for assigned repository (macbook) — see $WORK/a.init.err"
  cat "$WORK/a.init.err" || true
  dump_diagnostics
fi

if [ -d "$REPO_DIR/macbook" ]; then
  ok "Borg repository created on disk at $REPO_DIR/macbook"
else
  bad "Borg repository was NOT created on disk"
  ls -la "$REPO_DIR" || true
fi

# (b) Try to init a sibling repository the forced command does NOT allow.
if BORG_REPO="ssh://${TEST_USER}@127.0.0.1:${TEST_PORT}${REPO_MOUNT}/SIBLING" \
   BORG_RSH="$BORG_RSH_CMD" \
   "$BORG_BIN" init --encryption=repokey-blake2 \
   2>"$WORK/b.init.err" 1>"$WORK/b.init.out"; then
  bad "borg init SUCCEEDED for a sibling repository — repository restriction FAILED"
else
  ok "borg init correctly REJECTED for sibling repository (--restrict-to-repository enforced)"
fi

# ----- 6. borg create + borg list on the assigned repository -----

echo
echo "=== borg create + borg list ==="
mkdir -p "$WORK/src"
echo "qualification $(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$WORK/src/test.txt"

if BORG_REPO="$BORG_REPO_URL" \
   BORG_RSH="$BORG_RSH_CMD" \
   "$BORG_BIN" create "::qualify-$(date -u +%Y%m%dT%H%M%SZ)" "$WORK/src/test.txt" \
   2>"$WORK/c.create.err" 1>"$WORK/c.create.out"; then
  ok "borg create SUCCEEDED on assigned repository"
else
  bad "borg create FAILED on assigned repository:"
  cat "$WORK/c.create.err" || true
  dump_diagnostics
fi

if BORG_REPO="$BORG_REPO_URL" \
   BORG_RSH="$BORG_RSH_CMD" \
   "$BORG_BIN" list \
   2>"$WORK/d.list.err" 1>"$WORK/d.list.out"; then
  ok "borg list SUCCEEDED on assigned repository"
  echo "  --- borg list output ---"
  sed 's/^/    /' "$WORK/d.list.out"
  echo "  -----------------------"
else
  bad "borg list FAILED on assigned repository:"
  cat "$WORK/d.list.err" || true
  dump_diagnostics
fi

# ----- summary -----

echo
echo "=== Summary ==="
echo "PASS: $pass"
echo "FAIL: $fail"
if [ "$fail" -gt 0 ]; then
  echo
  echo "--- failure details ---"
  for m in "${fail_msgs[@]}"; do
    echo "  $m"
  done
  exit 1
fi
echo
echo "ALL RUNTIME TESTS PASSED"
echo
echo "VERDICT:"
echo "  HOST_NON_ROOT_RUNTIME=PROVEN            (test runs as the current host user,"
echo "                                          not as the chart's container UID 1000)"
echo "  BORG_FORCED_COMMAND_RUNTIME=PROVEN      (real sshd invoked the chart-rendered"
echo "                                          forced command; bare borg replaced with"
echo "                                          absolute path only for PATH resolution;"
echo "                                          see runtime/README.md)"
echo "  REPOSITORY_RESTRICTION_RUNTIME=PROVEN  (--restrict-to-repository enforced;"
echo "                                          borg init rejected for sibling repo)"
echo "  BORG_INIT_CREATE_LIST_RUNTIME=PROVEN   (real borg 1.4.5 client operations)"
echo
echo "  NON_ROOT_CONTAINER_RUNTIME=NOT_PROVEN  (requires the actual built image running"
echo "                                          as UID 1000 with the chart's security"
echo "                                          context; not exercised by this harness)"
echo "  KUBERNETES_SECRET_PERMISSION_RUNTIME=NOT_PROVEN"
echo "  KUBERNETES_READONLY_ROOT_FS_RUNTIME=NOT_PROVEN"
echo "  KUBERNETES_SECCOMP_RUNTIME=NOT_PROVEN"
exit 0
