#!/bin/sh
# The qualified build of the lifecycle controller.
#
# The compiler is pinned: the build refuses to run with another version,
# because the qualified executable is the one of this exact compiler.
#
# Usage: build.sh [OUTPUT]
#
#   OUTPUT   the path of the executable (default: build/basaltctl)
#
# The script builds the controller and it builds the qualification
# fixture. It installs nothing and it touches nothing outside its own
# directory.

set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
OUTPUT=${1:-$HERE/build/basaltctl}
NIM_VERSION=2.2.4

nim_version() {
  nim --version 2>/dev/null | head -1 | awk '{print $4}'
}

if [ -x "$HERE/nim" ]; then
  NIM=$HERE/nim/bin/nim
elif command -v nim >/dev/null 2>&1; then
  NIM=$(command -v nim)
else
  echo "build.sh: the Nim compiler $NIM_VERSION is not available" >&2
  exit 2
fi

FOUND=$($NIM --version | head -1 | awk '{print $4}')
if [ "$FOUND" != "$NIM_VERSION" ]; then
  echo "build.sh: the pinned compiler is $NIM_VERSION and the available one is $FOUND" >&2
  exit 2
fi

mkdir -p "$HERE/build"
NIMCACHE=$HERE/build/nimcache

# The C compiler. It is the host's own by default, and it may be a cross
# compiler: the deployment target is linux/amd64, and a host that has no
# Linux toolchain can still produce the qualified executable with one.
#
#   BASALTCTL_CC=/path/to/cross-cc ./build.sh build/basaltctl
EXTRA=""
if [ -n "${BASALTCTL_CC:-}" ]; then
  EXTRA="--gcc.exe:$BASALTCTL_CC --gcc.linkerexe:$BASALTCTL_CC"
fi

# The controller. The target is stated explicitly, so that a build on
# another host cannot produce an executable for the wrong system.
"$NIM" c \
  --os:linux --cpu:amd64 \
  --hints:off \
  --nimcache:"$NIMCACHE" \
  $EXTRA \
  -d:release \
  -o:"$OUTPUT" \
  "$HERE/src/basaltctl.nim"

# The qualification fixture.
"$NIM" c \
  --os:linux --cpu:amd64 \
  --hints:off \
  --nimcache:"$NIMCACHE/tests" \
  $EXTRA \
  -d:release \
  -o:"$HERE/build/test_lifecycle" \
  "$HERE/tests/test_lifecycle.nim"

echo "build.sh: $OUTPUT"
"$NIM" --version | head -1
sha256sum "$OUTPUT"
