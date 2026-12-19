#!/bin/bash
# Run the AirScan bridge in the foreground. Do not install or open a scan.
set -euo pipefail
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
    echo "Usage: bash tools/run-local.sh SANE_CONFIG_DIRECTORY [AIRSCAN_EXECUTABLE]" >&2
    exit 2
fi
here=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
if [ ! -d "$1" ]; then
    echo "The SANE configuration directory does not exist." >&2
    exit 2
fi
config=$(cd -- "$1" && pwd -P)
if [ ! -f "$config/pixma.conf" ] || [ ! -r "$config/pixma.conf" ]; then
    echo "Expected a readable pixma.conf in the configuration directory." >&2
    exit 2
fi
bridge=${2:-"$here/airsaned"}
# A bare filename is relative to this directory, not a PATH lookup.
case "$bridge" in
    */*) ;;
    *) bridge="./$bridge" ;;
esac
if [ ! -f "$bridge" ] || [ ! -x "$bridge" ]; then
    echo "The AirScan executable is missing or not executable. Run compile.sh first." >&2
    exit 2
fi
export SANE_CONFIG_DIR="$config"
exec "$bridge" --interface=lo0 --listen-port=18612 --web-interface=false \
    --hotplug=false --network-hotplug=true --job-timeout=600 --disclose-version=false
