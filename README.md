# scb-atdd — SlopCodeBench × ATDD (subscription-only `claude -p`)

This is an experimental extension of [SlopCodeBench](https://github.com/SprocketLab/slop-code-bench). It compares a baseline agent (A) with a harness-enforced ATDD workflow (B) on the official SCBench problems, using **only** your Claude subscription through `claude -p`. It uses no API key and has no paid fallback.

**Status: P0 (audit), P1 (subscription backend + security), P2 (checkpoint execution + official evaluation) and P3 (ATDD controller) done.** Both arms are runnable; `report` and quality metrics land in P4. No model call has been made yet; the first real run is a smoke test you launch yourself.

- Audit of the upstream code and the integration decision: [`docs/architecture-audit.md`](docs/architecture-audit.md)
- Threat model and isolation layers: [`docs/security.md`](docs/security.md)
- Protocol (prompts, execution and ATDD rules): [`docs/protocol.md`](docs/protocol.md)
- Plan §12 test requirements → tests: [`docs/test-matrix.md`](docs/test-matrix.md)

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
| `uv run scb-atdd inspect --upstream --problems` | No. Shows pinned SHAs and the 36 problems / 196 checkpoints. |
| `uv run scb-atdd run --dry-run` | No. Shows the schedule, planned call count, model and budget, then runs preflight. |
| `uv run scb-atdd run --yes` | **Yes.** Requires `--yes` **and** `safeguards.max_total_calls` > 0. Only after your approval. |
| `uv run scb-atdd resume --yes` | **Yes.** Continues a started study; completed checkpoints are never re-run. |
| `uv run scb-atdd eval` | No. Official evaluation of submitted-but-unevaluated snapshots. |
| `uv run pytest` | No. 226 model-free tests (fake `claude`; integration tests use the **real** official evaluator). |

The probes run only if every offline check passes. They use a separate ledger (`runs/_probes/ledger.json`, max 5 per day).

## Layout

```text
configs/pilot.yaml            study config (max_total_calls: 0 by default)
configs/upstream.lock.yaml    pinned runner/problems commits
configs/prompts/              preregistered templates + prompts.lock.json
src/scb_atdd/prompts.py       upstream-faithful spec preparation, rendering, hash lock
src/scb_atdd/auth.py          subscription-only guard (env allowlist, settings scan, auth status)
src/scb_atdd/claude_print.py  ClaudePrintSubscriptionAgent: claude -p wrapper
src/scb_atdd/sandbox.py       per-call permissions + OS sandbox settings, isolation checks
src/scb_atdd/telemetry.py     redaction, usage ledger / harness caps
src/scb_atdd/upstream.py      pinned clones, problem metadata, hidden-file enumeration
src/scb_atdd/doctor.py        preflight checks and opt-in probes
src/scb_atdd/workspace.py     upstream-faithful snapshots, assets, restore
src/scb_atdd/official_eval.py official SCBench evaluator (out of process) + normalization
src/scb_atdd/experiments.py   counterbalanced, seeded schedule
src/scb_atdd/trajectory.py    checkpoint state machine, resume policy, records
src/scb_atdd/study.py         plan/dry-run, preflight, run/resume, evaluation-only pass
src/scb_atdd/acceptance.py    ATDD: sandboxed agent-test runs, RED/GREEN verdicts, allowlist revert, anti-weakening
tests/fixtures/fake_claude.py fake CLI used by all tests
upstream/                     pinned clones (git-ignored)
runs/                         local artifacts (git-ignored)
```
