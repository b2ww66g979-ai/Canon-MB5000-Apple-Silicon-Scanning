#!/bin/bash
# Read-only companion for Image Capture. It never starts a scan.
set -eu
here=$(cd -- "$(dirname -- "$0")" && pwd -P)
exec /usr/bin/python3 -B "$here/scan-diagnose.py" "$@"
