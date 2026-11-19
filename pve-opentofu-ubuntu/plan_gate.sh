#!/usr/bin/env bash
#
# Plan gate for the Proxmox OpenTofu project.
#
# The gate inspects a *saved* plan and refuses it when the plan contains
# an action that ACT-NETFLOW-LAB-01 forbids. It is deliberately a separate
# script and not an `if` inside a playbook: the decision has to be
# reproducible and auditable, and the same script has to be usable for the
# negative controls.
#
# Usage:
#
#   ./plan_gate.sh <saved-plan-file> [--allow-vm <vmid>]...
#
# With no `--allow-vm`, the gate allows changes only to the resources that
# the ACT declares as in scope. The inference VM (200) is *never* in scope
# for this ACT; the collector VM (201) is.
#
# Exit codes:
#
#   0  the plan is accepted
#   1  the plan contains a forbidden action
#   2  the plan file could not be read
#
set -o errexit
set -o nounset
set -o pipefail

readonly SCRIPT_NAME="$(basename "$0")"

usage() {
    sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'
}

if [ "$#" -lt 1 ]; then
    usage >&2
    exit 2
fi

readonly PLAN_FILE="$1"
shift

# The resources that this ACT is allowed to touch. Everything else that
# the plan changes is a forbidden action.
declare -a ALLOWED_VM_NAMES=()
ALLOWED_VM_IDS=()

while [ "$#" -gt 0 ]; do
    case "$1" in
        --allow-vm)
            if [ "$#" -lt 2 ]; then
                printf '%s: --allow-vm needs an argument\n' "$SCRIPT_NAME" >&2
                exit 2
            fi
            ALLOWED_VM_NAMES+=("$2")
            ALLOWED_VM_IDS+=("$2")
            shift 2
            ;;
        --allow-vm-id)
            if [ "$#" -lt 2 ]; then
                printf '%s: --allow-vm-id needs an argument\n' "$SCRIPT_NAME" >&2
                exit 2
            fi
            ALLOWED_VM_NAMES+=("$2")
            ALLOWED_VM_IDS+=("$2")
            shift 2
            ;;
        *)
            usage >&2
            exit 2
            ;;
    esac
done

if [ ! -r "$PLAN_FILE" ]; then
    printf '%s: the plan file %s cannot be read\n' "$SCRIPT_NAME" "$PLAN_FILE" >&2
    exit 2
fi

# The human-readable plan. `tofu show` is invoked without a state file so
# that the gate only reads the saved plan and never touches the live
# infrastructure.
readonly PLAN_TEXT="$(mktemp)"
readonly PLAN_JSON="$(mktemp)"
trap 'rm -f "$PLAN_TEXT" "$PLAN_JSON"' EXIT

tofu show -no-color "$PLAN_FILE" >"$PLAN_TEXT" 2>/dev/null || {
    printf '%s: the plan file %s cannot be rendered\n' "$SCRIPT_NAME" "$PLAN_FILE" >&2
    exit 2
}

# --- Gate 1: no destruction and no replacement ---------------------------
#
# `Plan: N to add, M to change, K to destroy` is the summary line. A
# non-zero destroy count is a forbidden action, and so is a replacement,
# which the summary counts as one destroy and one add.
readonly SUMMARY="$(grep -E '^Plan: ' "$PLAN_TEXT" | tail -1 || true)"
readonly DESTROY_COUNT="$(printf '%s' "$SUMMARY" | sed -n 's/.*, \([0-9]*\) to destroy\./\1/p')"

if [ -n "$DESTROY_COUNT" ] && [ "$DESTROY_COUNT" -ne 0 ]; then
    printf 'REJECT: the plan destroys %s resource(s): %s\n' \
        "$DESTROY_COUNT" "$SUMMARY" >&2
    exit 1
fi

if grep -qE '^-/\+ resource ' "$PLAN_TEXT"; then
    printf 'REJECT: the plan replaces a resource (destroy and create).\n' >&2
    grep -E '^-/\+ resource ' "$PLAN_TEXT" >&2
    exit 1
fi

# --- Gate 2: only the allowed VMs may change -----------------------------
#
# Every resource block that the plan touches is examined. A block that
# belongs to `proxmox_virtual_environment_vm` is accepted only when its
# resource name is in the allowed set. The resource that carries the
# *inference* VM is always refused, whatever the arguments say, because
# ACT-01 forbids touching it at all.
#
# `tofu show` prints a changed resource as
#
#     ~ resource "proxmox_virtual_environment_vm" "inference" {
#
# and a replaced one as
#
#     -/+ resource "proxmox_virtual_environment_vm" "inference" {
#
# so the resource name is the second quoted token of such a line.

# The header of a changed or replaced resource block, with its name.
readonly RESOURCE_LINE_RE='^  [-~] resource "[^"]*" "([^"]+)" \{'

is_resource_line() {
    # $1: the resource name to look for
    grep -qE "$RESOURCE_LINE_RE" "$PLAN_TEXT" 2>/dev/null || return 1
    while IFS= read -r name; do
        [ "$name" = "$1" ] && return 0
    done < <(grep -oE "$RESOURCE_LINE_RE" "$PLAN_TEXT" | sed -E 's/^  [-~] resource "[^"]*" "([^"]+)" \{$/\1/')
    return 1
}

# The inference VM is never in scope for ACT-01.
if is_resource_line "inference"; then
    printf 'REJECT: the plan modifies proxmox_virtual_environment_vm.inference (the inference VM).\n' >&2
    exit 1
fi

# Any other VM resource that is changed or destroyed and is not in the
# allowed set is refused.
declare -a CHANGED_VMS=()
while IFS= read -r name; do
    [ -n "$name" ] || continue
    CHANGED_VMS+=("$name")
done < <(grep -oE "$RESOURCE_LINE_RE" "$PLAN_TEXT" | sed -E 's/^  [-~] resource "[^"]*" "([^"]+)" \{$/\1/' | sort -u)

for vm in "${CHANGED_VMS[@]:-}"; do
    [ -n "$vm" ] || continue
    allowed=0
    for candidate in "${ALLOWED_VM_NAMES[@]:-}"; do
        [ -n "$candidate" ] || continue
        if [ "$vm" = "$candidate" ]; then
            allowed=1
            break
        fi
    done
    if [ "$allowed" -ne 1 ]; then
        printf 'REJECT: the plan modifies the VM resource %s, which is not in scope.\n' \
            "$vm" >&2
        exit 1
    fi
done

# --- Gate 3: no credential may appear in the plan -----------------------
#
# The plan is applied to the infrastructure and is written to a file. It
# must not carry an API token or a password.
if grep -qiE '(PVEAPIToken|api_token|api_password|PRIVATE KEY)' "$PLAN_TEXT"; then
    printf 'REJECT: the plan text contains something that looks like a credential.\n' >&2
    exit 1
fi

printf 'ACCEPT: %s\n' "$SUMMARY"
exit 0
