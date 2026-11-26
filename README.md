# scb-atdd — SlopCodeBench × ATDD (subscription-only `claude -p`)

This is an experimental extension of [SlopCodeBench](https://github.com/SprocketLab/slop-code-bench). It compares a baseline agent (A) with a harness-enforced ATDD workflow (B) on the official SCBench problems, using **only** your Claude subscription through `claude -p`. It uses no API key and has no paid fallback.

**Status: P0–P4 done** (audit, subscription backend + security, checkpoint execution + official evaluation, ATDD controller, metrics + report). A real smoke test (8 calls) passed on 2026-11-02 inside the hosted session, under recorded waivers: see [`docs/smoke-test-2026-11-02.md`](docs/smoke-test-2026-11-02.md). Two pilots followed (6 problems × 3 repetitions each); protocol 0.3.0 adds per-test time limits after the second. Next: the main study on all 36 problems (`configs/main.yaml`).

- Audit of the upstream code and the integration decision: [`docs/architecture-audit.md`](docs/architecture-audit.md)
- Threat model and isolation layers: [`docs/security.md`](docs/security.md)
- Protocol (prompts, execution and ATDD rules): [`docs/protocol.md`](docs/protocol.md)
- Plan §12 test requirements → tests: [`docs/test-matrix.md`](docs/test-matrix.md)
- **Running the pilot on your machine: [`docs/pilot-runbook.md`](docs/pilot-runbook.md)** (§11: the main study, `configs/main.yaml`)
- Pilot analyses: [`docs/pilot-01-analysis.md`](docs/pilot-01-analysis.md), [`docs/check-02-analysis.md`](docs/check-02-analysis.md); main study: [`docs/main-study-analysis.md`](docs/main-study-analysis.md); QA study: [`docs/qa-study-analysis.md`](docs/qa-study-analysis.md); QA mini study: [`docs/qa-mini-analysis.md`](docs/qa-mini-analysis.md)

## Setup (on your own machine, in a normal terminal — not inside Claude Code)

```bash
uv sync
```

```bash
scripts/fetch_upstream.sh
```

```bash
claude auth login
```

```bash
(cd upstream/slop-code-bench && uv sync)
```

Then pin the CLI version and model in `configs/pilot.yaml` (`claude.cli_version`, `claude.model`). On Linux, install `bubblewrap` and `socat`: they are needed for the Claude Code sandbox, and bubblewrap also sandboxes the harness's runs of agent-written tests.

## Commands

| Command | Model call? |
|---|---|
| `uv run scb-atdd doctor` | **No.** Checks env, settings, auth status, CLI version/flags, sandbox prerequisites, toolchain, disk, upstream pins, and git hygiene. Exits 1 on any FAIL. |
| `uv run scb-atdd doctor --probe` | **Yes, 1 short call.** Connectivity and JSON-output check, then auth re-check. Only after your approval. |
| `uv run scb-atdd doctor --probe-isolation` | **Yes, 1 short call.** Canary test proving protected paths are unreadable. Only after your approval. |
| `uv run scb-atdd doctor --probe-resume` | **Yes, 2 short calls.** How the CLI continues a session (protocol 0.5.0): same id, context kept, turn limit per call, per-call usage. Only after your approval. |
| `uv run scb-atdd repin --reason "..." [--yes]` | No. Moves a started study to the account now logged in to the bench's config dir, recorded in `account.json` and in the report (without `--yes`: preview only). |
| `uv run scb-atdd inspect --upstream --problems` | No. Shows pinned SHAs and the 36 problems / 196 checkpoints. |
| `uv run scb-atdd run --dry-run` | No. Shows the schedule, planned call count, model and budget, then runs preflight. |
| `uv run scb-atdd run --yes [--workers N]` | **Yes.** Requires `--yes` **and** `safeguards.max_total_calls` > 0. Only after your approval. `--workers N` runs N trajectories at once in separate, mutually protected workspaces. |
| `uv run scb-atdd resume --yes [--workers N]` | **Yes.** Continues a started study; completed checkpoints are never re-run. |
| `uv run scb-atdd calibrate [--workers N]` | No. Runs each reference solution twice in the evaluator; `run` refuses non-deterministic or uncalibrated problems. |
| `uv run scb-atdd lock-problems --config <cfg>` | No. Pins the in-repository problem root (`paths.problems_dir`) by content; preflight refuses a tree that differs from the lock. |
| `uv run scb-atdd eval` | No. Official evaluation of submitted-but-unevaluated snapshots. |
| `uv run scb-atdd report` | No. Production-only scb-check, problem-paired statistics, `report.md`/CSV/SVG in `runs/<study>/report/`. |
| `uv run scb-atdd tokens` | No. Where tokens, cost and time go, per activity (Read, Write, Edit, thinking, Bash split into test/run/edit/explore/install...), per phase and per checkpoint: `token_breakdown.csv`, `token_summary.json`, `tokens.md` in `runs/<study>/report/` (also produced by `report`). Per-call totals are exact; the split is an estimate. |
| `uv run pytest` | No. 378 model-free tests (fake `claude`; integration tests use the **real** official evaluator). |

The probes run only if every offline check passes. They use a separate ledger (`runs/_probes/ledger.json`, max 5 per day).

## Layout

```text
configs/pilot.yaml            pilot config (max_total_calls: 0 by default)
configs/main.yaml             main study: 35 problems, protocol 0.3.0 (max_total_calls: 0 by default)
configs/qa.yaml               QA study: protocol 0.4.0, hidden tests as QA with fix rounds
configs/qa-mini.yaml          QA mini study: protocol 0.6.0 (expected/obtained lines in bug reports), 4 problems
configs/qa-agent-mini.yaml    QA agent mini study: protocol 0.7.1 (LLM QA engineer writes the bug reports, leak checks in audit mode), 5 problems
configs/upstream.lock.yaml    pinned runner/problems commits
configs/long-horizon-pilot.yaml  long-horizon pilot: protocol 0.8.0, cfgpipe extended to 25 chained tickets (max_total_calls: 0 by default)
configs/long.lock.yaml        content pin of problems/long (written by `scb-atdd lock-problems`)
problems/long/                extended problems: specifications, HIDDEN tests and reference solutions (keep the repository private)
scripts/long_check.py         per-ticket checks of an extended problem: size band, green, red, retired tests (no model call)
docs/long/                    authoring guide and per-problem ticket contracts
configs/prompts/              preregistered templates + prompts.lock.json
src/scb_atdd/prompts.py       upstream-faithful spec preparation, rendering, hash lock
src/scb_atdd/auth.py          subscription-only guard (env allowlist, settings scan, auth status)
src/scb_atdd/claude_print.py  ClaudePrintSubscriptionAgent: claude -p wrapper
src/scb_atdd/sandbox.py       per-call permissions + OS sandbox settings, isolation checks
src/scb_atdd/telemetry.py     redaction, usage ledger / harness caps
src/scb_atdd/longhorizon.py   long-horizon outcomes: matched tickets, B/A cost ratio slope with problem fixed effects, decision rule
src/scb_atdd/upstream.py      pinned clones, problem metadata, hidden-file enumeration
src/scb_atdd/doctor.py        preflight checks and opt-in probes
src/scb_atdd/workspace.py     upstream-faithful snapshots, assets, restore
src/scb_atdd/official_eval.py official SCBench evaluator (out of process) + normalization
src/scb_atdd/experiments.py   counterbalanced, seeded schedule
src/scb_atdd/trajectory.py    checkpoint state machine, resume policy, records
src/scb_atdd/study.py         plan/dry-run, preflight, run/resume (parallel workers), evaluation-only pass
src/scb_atdd/tokens.py        per-activity token/cost/time breakdown from the stream-json logs
src/scb_atdd/qa_agent.py      protocols 0.7.0/0.7.1: QA engineer workspace, report checks (reject / audit) and rendering
src/scb_atdd/qa.py            QA verdict and bug report from the official evaluation (protocol 0.4.0)
src/scb_atdd/cancel.py        cooperative cancellation of running calls across workers
src/scb_atdd/acceptance.py    ATDD: sandboxed agent-test runs, RED/GREEN verdicts, allowlist revert, anti-weakening
src/scb_atdd/metrics.py       production-only scb-check metrics (test files stripped, both arms)
src/scb_atdd/statistics.py    trajectory outcomes, problem-paired deltas, problem bootstrap
src/scb_atdd/report.py        report.md / CSV / stats / SVG from frozen artifacts
configs/cloud-smoke.yaml      diagnostic config with explicit, recorded waivers (not for the study)
tests/fixtures/fake_claude.py fake CLI used by all tests
upstream/                     pinned clones (git-ignored)
runs/                         local artifacts (git-ignored)
```
