#!/bin/bash
# Validate the standalone executable without installing or running it.
set -euo pipefail
if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
  echo "Usage: bash tools/check-build.sh path/to/airsaned" >&2
  exit 2
fi
bin=$1
arch=$(lipo -archs "$bin")
if [ "$arch" != arm64 ]; then
  echo "Expected standalone arm64 build; found $arch" >&2
  exit 1
fi
imports=$(nm -u "$bin")
if grep -Eq '[[:space:]]_(pipe2|eventfd)$' <<< "$imports"; then
  echo "Found a runtime symbol unavailable on some supported macOS versions." >&2
  exit 1
fi
linked=$(otool -L "$bin")
if ! awk 'NR > 1 && $1 !~ /^\/usr\/lib\// && $1 !~ /^\/System\/Library\// {
  print "Unexpected non-system dependency: " $1 > "/dev/stderr"; bad=1
} END {exit bad}' <<< "$linked"; then
  exit 1
fi
printf '%s\n' "$linked"
echo "PASS: arm64; system libraries only; no pipe2 or eventfd imports"
