#!/bin/bash
# Starts (or resumes) the conductor for a manifest, detached from the calling shell. Idempotent: does nothing when a
# conductor for that manifest is already running. Usage: tools/no-net/run-detached.sh packages/no-net/manifests/pilot.json
set -u
cd "$(dirname "$0")/../.."
manifest="${1:?manifest}"
if pgrep -f "cli.js run --manifest $manifest" >/dev/null; then echo "already running"; exit 0; fi
eval "$(tools/no-net/up.sh 2>/dev/null | grep '^export ')"
mkdir -p .bench/logs
setsid nohup node packages/no-net/dist/cli.js run --manifest "$manifest" >> ".bench/logs/$(basename "$manifest" .json).out" 2>&1 < /dev/null &
echo "started"
