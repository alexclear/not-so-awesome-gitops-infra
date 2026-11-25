#!/bin/sh
# Verify a Basalt model pack against its source GGUF.
#
# The converter reads the pack back and checks every section's SHA-256
# and every source tensor's bytes at the place the pack's index and
# layout name. It writes nothing.
#
# Usage: verify_pack.sh CONVERTER VENV PACK GGUF

set -eu

CONVERTER="$1"
VENV="$2"
PACK="$3"
GGUF="$4"

exec "$VENV/bin/python" "$CONVERTER" --verify "$PACK" --gguf "$GGUF"
