#!/bin/bash
# Blocks until the pilot has closed a step that .bench/dashboard/steps.json does not hold yet (or a probe finished,
# or every trajectory ended), then prints one line and exits. Meant to run in the background: its exit wakes the session.
cd "$(dirname "$0")/../.."
db="${1:-sf_pilot}"
export PGHOST="${PGHOST:-/var/run/postgresql}" PGUSER="${PGUSER:-root}"
sig() { psql -d "$db" -AtXc "select (select count(*) from sf_steps where closed_at is not null) || '/' || (select count(*) from sf_probes where status is not null) || '/' || (select count(*) from sf_measure_runs where status = 'done')" 2>/dev/null; }
have="$(cat .bench/dashboard/last-signature 2>/dev/null)"
while :; do
  now="$(sig)"
  if [ -n "$now" ] && [ "$now" != "$have" ]; then echo "pilot changed: $have -> $now (closed steps/probes/measures)"; exit 0; fi
  if ! pgrep -f "cli.js run --manifest packages/no-net/manifests/pilot.json" >/dev/null; then echo "conductor not running (signature $now)"; exit 0; fi
  sleep 20
done
