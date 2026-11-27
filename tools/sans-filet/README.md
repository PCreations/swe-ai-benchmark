# tools/sans-filet — base services and gate timings (work package A)

Scripts that bring up PostgreSQL and Kafka in this container and prove that the
existing F-PLATFORM-NET QA gate (`playPlatformNetControl`) runs here. No model
call anywhere.

## Commands

```bash
pnpm build                                   # once; the scripts import packages/*/dist
eval "$(tools/sans-filet/up.sh)"             # start PostgreSQL + Kafka, export PGHOST PGUSER KAFKA_BROKERS BENCH_HOME
node tools/sans-filet/porte-reference.mjs --period P1 --seed 42                      # gate vs reference model
node tools/sans-filet/porte-reference.mjs --period P12 --seed 42 --candidate fixture # gate vs fast fake candidate
node tools/sans-filet/mesures.mjs --candidate fixture --periods P12,P12,P12,P12 --out /path/x4.json  # 4 gates in parallel + machine sampling
tools/sans-filet/down.sh                     # stop Kafka then PostgreSQL (--keep-postgres: Kafka only)
```

- `up.sh` is idempotent and safe to re-run after a container restart. It starts
  the `16 main` cluster, creates a superuser role named after the system user
  (the gate connects over the unix socket with peer auth as `$PGUSER`),
  installs Kafka with `infra/bootstrap/45-kafka.sh` if missing (checksum checked
  against `docs/toolchain.json`), writes the KRaft config under
  `$BENCH_HOME/run/kafka` (same layout as `tools/svc.mjs`), starts the broker
  and waits until it answers a metadata request. Logs go to stderr, `export`
  lines to stdout.
- `porte-reference.mjs` provisions a throwaway trajectory service, builds a
  workspace whose `npm start` launches the candidate, runs the full gate and
  prints one JSON line: `verdict` (`green`/`red`/`error`), `scenarios`,
  `restarts`, `service_starts`, `requests`, `gate_wall_ms`, `probe_start_ms`,
  memory and load. Exit code 0 green, 1 red, 2 error. The trajectory (database,
  role, topics) is released at the end unless `--keep`. It has no signal
  handler: if killed, release the trajectory by calling
  `provisionTrajectoryService` then `releaseTrajectoryService` with the same id.
- `--candidate reference` (default): `bench platform-net serve --period Pn`,
  the expected model. `--candidate fixture`: the T94 fake candidate
  (`acceptance/fixtures/platform-net/candidat-net/server.mjs`, `postgres`
  variant) — same engine, one long-lived `psql`, **no Kafka events**.

## What was executed, and results

Container: root, 4 CPUs, 16 GB, no Docker. PostgreSQL 16.15, Kafka 4.3.2
(KRaft, Java 21, heap 1 GB). Seed `42` everywhere. Raw data in `mesures/`.

### The gate runs here and the reference is green

| Candidate | Period | Verdict | Scenarios | Restarts | Requests | Gate wall time | Conditions |
|---|---|---|---|---|---|---|---|
| reference | P1 | green | 26 | 2 | 10 563 | **653 s** | quiet (load ≈ 1.3) |

The reference was only run to completion at P1. Its P6–P24 runs were stopped on
request: they measure the reference server, not the gate. `servePlatformNet`
spawns one `psql` process (with a SCRAM login) per request, about 57 ms per
request, which is 95 % of the 653 s.

### Gate timings against a fast candidate (the useful sizing numbers)

| Period | Scenarios | Restarts | Requests | Solo, quiet machine | Solo, under external load | x4 parallel, under load | x6 parallel, under load |
|---|---|---|---|---|---|---|---|
| P1 | 26 | 2 | 10 563 | 30.1 s | 29.4 s | – | – |
| P6 | 56 | 1 | 12 990 | 51.8 s | 56.7 s | – | – |
| P12 | 87 | 3 | 17 492 | 78.0 s | 97.2 s | 145–149 s each (158 s for all 4) | 155–160 s each (173 s for all 6) |
| P18 | 122 | 1 | 19 596 | not measurable (see below) | | | |
| P24 | 155 | 1 | 23 808 | not measurable (see below) | | | |

"Under external load" means other work packages were running Chromium
calibrations and a dry run in the same container at the same time (CPU busy
82–99 %, 1-min load 6–18 on 4 CPUs). Those figures are upper bounds, and the
x4/x6 slowdown cannot be attributed to the gates alone. Every gate was green in
every run, including x4 and x6.

Scenario, restart and request counts for P18/P24 come from
`platformNetControlPlan` and are exact; only the durations are missing.

Rough cost model from the quiet runs: about 0.45 s per service start (one per
scenario plus one per restart: `npm start` to `/health` 200, then stop and
database/topic reset) plus about 1.5–2 ms per request. A real candidate will be
slower on both terms, and `npm ci` / `npm run build` are not part of the gate.

### Machine observations

| Run | Available memory, minimum | Kafka RSS | PostgreSQL RSS (all backends) | PG connections, max |
|---|---|---|---|---|
| solo P12, quiet | 14.6 GB of 16 | 425 MB | 89 MB | 7 |
| x4 P12, under load | 12.8 GB | 524 MB | 260 MB | 13 |
| x6 P12, under load | 12.5 GB | 533 MB | 319 MB | 14 |

Memory figures include the other work packages' processes. Kafka and
PostgreSQL showed no error with 6 gates in parallel; `max_connections` is 100.
CPU is the limit, not memory: a single gate keeps about one core busy.

### Session isolation

`unshare --mount --propagation private` works in this container (root, full
capabilities). Tested with the real `PRIVATE_TMP_SCRIPT` extracted from
`packages/agents/dist/index.js` and a fake `claude` on `PATH`: exit 0, `/tmp`
replaced by the private directory, only the exposed entry visible, a file
written to `/tmp` inside the session landed in the private directory and not in
the host `/tmp`.

## Workarounds

- **PostgreSQL 16 instead of 18.** The gate, the trajectory provisioning and
  the reference server all run on 16.15. PostgreSQL 18 was not installed.
  The pgdg repository answered HTTP 200 through the proxy, so installation looks
  possible but was not attempted; `infra/bootstrap/20-postgres18.sh` would also
  move the 16 cluster to port 5434. `bench doctor` still reports `postgres18`
  absent.
- **`pnpm bench svc up` not used.** It insists on PostgreSQL 18, Garage and
  Temporal. `up.sh` starts only PostgreSQL and Kafka, reusing the Kafka paths of
  `tools/svc.mjs`.
- **Superuser role for root.** Created by `up.sh` (`CREATE ROLE root LOGIN
  SUPERUSER`), since peer auth maps the system user to a role of the same name.
- Nothing outside `tools/sans-filet/` was edited. Kafka lives under the
  git-ignored `.bench/home`; `docs/toolchain.json` was not changed (the pinned
  checksum matched).

## Remaining obstacles

- **No green fast candidate beyond P13.** The fixture publishes no Kafka event,
  so it is red from P14 (measured at P18: red on 25 clauses, 311 s, each missing
  event costing a 2 s wait). P24 was not run to completion. The only candidate
  that is green at P18/P24 is the slow reference server. Timing the gate there
  needs either a fixture that publishes events or a reference server that keeps
  one database connection.
- **Parallel measurements were taken under external load** and should be
  repeated on a quiet machine before fixing the number of simultaneous
  trajectories.
- **`down.sh` was not executed**, because other work packages were using the
  shared PostgreSQL and Kafka. `up.sh` was run several times, including once
  after a container restart with a stale PostgreSQL pidfile.
- The quiet-machine figures are in `mesures/calm-runs-transcribed.json`,
  transcribed from the runs' output: the original files were overwritten when
  the JSON keys were translated to English.
- PostgreSQL and Kafka are shared by everything in the container. Trajectories
  are isolated by database, role and topic prefix, but `down.sh` stops them for
  everyone.
