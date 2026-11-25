#!/bin/sh
# The **full** upstream verification of a Basalt model pack.
#
# The predecessor's `verify_pack.sh` claimed to verify the pack against its
# source but only ever *opened* the pack with `ModelFile` and compared the
# number of sections and their sizes. Equal sizes are not byte identity:
# a pack whose content changed in place keeps every size and fails every
# size comparison.
#
# This script runs the pinned upstream converter's own supported
# verification operation:
#
#     python3 tools/convert/convert.py --verify PACK.basalt --gguf SOURCE.gguf
#
# That operation, per the pinned upstream source (`tools/convert/verify_pack.py`),
# checks:
#
#   * every section's SHA-256 against its bytes;
#   * every source tensor found exactly once, where the pack's index says
#     (the dense index, the MTP dense index, the expert layouts and
#     `meta.tensors`);
#   * each tensor's type, shape and size as the pack records them;
#   * each tensor's bytes, by SHA-256, against the source's;
#   * that the pack's indexes contain nothing the source lacks;
#   * the section and tensor alignments;
#   * the tokenizer and the metadata the engine itself reads.
#
# It writes nothing and returns 0 only when everything agrees.
#
# The verification is memory-intensive. It is therefore run through the
# repository's memory guard (`memguard.py`), which checks the host's
# `MemAvailable`, runs the operation in a dedicated memory-limited cgroup
# and verifies that the limit was really applied.
#
# Usage: verify_pack_full.sh CONVERTER_DIR VENV PACK GGUF [REPORT_JSON]

set -eu

CONVERTER_DIR="$1"
VENV="$2"
PACK="$3"
GGUF="$4"
REPORT="${5:-}"

MEMGUARD="$(dirname "$0")/memguard.py"

if [ ! -f "$CONVERTER_DIR/tools/convert/convert.py" ]; then
    echo "the pinned converter is not at $CONVERTER_DIR/tools/convert/convert.py" >&2
    exit 2
fi
if [ ! -f "$PACK" ]; then
    echo "the model pack $PACK does not exist" >&2
    exit 2
fi
if [ ! -f "$GGUF" ]; then
    echo "the source GGUF $GGUF does not exist" >&2
    exit 2
fi

# The upstream verification compares the pack against the *first* shard; the
# second shard is checked separately by the caller, because the pack's
# index names the tensors of both.
set -- "$VENV/bin/python" "$CONVERTER_DIR/tools/convert/convert.py" \
    --verify "$PACK" --gguf "$GGUF"

if [ -n "$REPORT" ]; then
    "$MEMGUARD" --report "$REPORT" "$@"
else
    "$MEMGUARD" "$@"
fi
