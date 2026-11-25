#!/bin/sh
# Build the Basalt model pack from a pinned source GGUF.
#
# The converter is pure Python and runs inside the release's own virtual
# environment, so nothing is installed into the system Python.
#
# The converter writes to `<out>.partial` and promotes it with an atomic
# rename, so an interrupted conversion cannot leave a usable model behind.
#
# Usage: build_pack.sh CONVERTER VENV OUT NAME GGUF [GGUF...] [--mmproj F]
#        [--mtp-source D] [--draft-vocab F]

set -eu

CONVERTER="$1"
VENV="$2"
OUT="$3"
NAME="$4"
shift 4

EXTRA=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --mmproj|--mtp-source|--draft-vocab)
            EXTRA="$EXTRA $1 $2"
            shift 2
            ;;
        *)
            EXTRA="$EXTRA --gguf $1"
            shift
            ;;
    esac
done

# The shell would split EXTRA into words; the converter needs them as
# separate arguments, which is what an unquoted expansion gives.
# shellcheck disable=SC2086
exec "$VENV/bin/python" "$CONVERTER" $EXTRA --out "$OUT" --name "$NAME" --force
