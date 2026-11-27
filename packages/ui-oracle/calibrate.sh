#!/usr/bin/env bash
# Runs the calibration of the UI oracle against the reference UI and writes one JSON file per run under
# calibration/results/. Prerequisites: `pnpm build` at the repository root, `./build.sh` here (oracle and
# reference UI), and for the `net` backend PostgreSQL and Kafka (`eval "$(tools/sans-filet/up.sh)"`).
#
#   ./calibrate.sh green-r0 [first] [last]   reference green, revision R0, real reference service (default P1..P24)
#   ./calibrate.sh revisions                 reference green for R1 (P6..P12), R2 (P12..P19), R3 (P19..P24)
#   ./calibrate.sh mutants                   model deprived of one clause: two clauses per period, P1..P24
#   ./calibrate.sh defects                   injected UI defects, in four (period, revision) pairs
#   ./calibrate.sh determinism               two runs, same verdicts
#   ./calibrate.sh summary                   table of what is in calibration/results/
#
# JOBS (default 4) runs that many periods at once.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
JOBS="${JOBS:-4}"
CAL="node dist/calibration/calibrate.js"
mkdir -p calibration/results calibration/logs
many() { xargs -P "$JOBS" -I{} sh -c "$1"; }
case "${1:-}" in
  green-r0)
    seq "${2:-1}" "${3:-24}" | many "$CAL green --period {} --revision 0 --backend net --out calibration/results/green-R0-P{}.json > calibration/logs/green-R0-P{}.log 2>&1; echo \"R0 P{}: exit \$?\"" ;;
  revisions)
    # R1..R3 on the periods where the default path uses them; same model served from memory.
    { for p in $(seq 6 12); do echo "1 $p"; done; for p in $(seq 12 19); do echo "2 $p"; done; for p in $(seq 19 24); do echo "3 $p"; done; } |
      xargs -P "$JOBS" -L1 sh -c "$CAL green --period \$1 --revision \$0 --backend memory ${PER_CLAUSE:+--per-clause $PER_CLAUSE} --out calibration/results/green-R\$0-P\$1.json > calibration/logs/green-R\$0-P\$1.log 2>&1; echo \"R\$0 P\$1: exit \$?\"" ;;
  mutants)
    seq 1 24 | many "$CAL mutants --period {} --revision 0 --count 2 --out calibration/results/mutants-R0-P{}.json > calibration/logs/mutants-R0-P{}.log 2>&1; echo \"mutants P{}: exit \$?\"" ;;
  defects)
    printf '0 12\n1 9\n2 16\n3 22\n' | xargs -P "$JOBS" -L1 sh -c "$CAL defects --period \$1 --revision \$0 --out calibration/results/defects-R\$0-P\$1.json > calibration/logs/defects-R\$0-P\$1.log 2>&1; echo \"defects R\$0 P\$1: exit \$?\"" ;;
  determinism)
    printf '0 8\n2 14\n' | xargs -P "$JOBS" -L1 sh -c "$CAL determinism --period \$1 --revision \$0 --out calibration/results/determinism-R\$0-P\$1.json > calibration/logs/determinism-R\$0-P\$1.log 2>&1; echo \"determinism R\$0 P\$1: exit \$?\"" ;;
  summary)
    node dist/calibration/summary.js calibration/results ;;
  *)
    sed -n '2,14p' "$0"; exit 2 ;;
esac
