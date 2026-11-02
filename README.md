# scb-atdd — SlopCodeBench × ATDD (subscription-only `claude -p`)

This is an experimental extension of [SlopCodeBench](https://github.com/SprocketLab/slop-code-bench). It compares a baseline agent (A) with a harness-enforced ATDD workflow (B) on the official SCBench problems, using **only** your Claude subscription through `claude -p`. It uses no API key and has no paid fallback.

**Status: milestones P0 (audit) and P1 (subscription backend + security) only.** `run`, `resume`, `eval` and `report` are placeholders (P2+).

- Audit of the upstream code and the integration decision: [`docs/architecture-audit.md`](docs/architecture-audit.md)
- Threat model and isolation layers: [`docs/security.md`](docs/security.md)
- Prompt protocol (shared preamble + arm blocks, hash lock): [`docs/protocol.md`](docs/protocol.md)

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

Then pin the CLI version and model in `configs/pilot.yaml` (`claude.cli_version`, `claude.model`). On Linux, install `bubblewrap` and `socat` for the Claude Code sandbox.

## Commands

| Command | Model call? |
|---|---|
| `uv run scb-atdd doctor` | **No.** Checks env, settings, auth status, CLI version/flags, sandbox prerequisites, toolchain, disk, upstream pins, and git hygiene. Exits 1 on any FAIL. |
| `uv run scb-atdd doctor --probe` | **Yes, 1 short call.** Connectivity and JSON-output check, then auth re-check. Only after your approval. |
| `uv run scb-atdd doctor --probe-isolation` | **Yes, 1 short call.** Canary test proving protected paths are unreadable. Only after your approval. |
| `uv run scb-atdd inspect --upstream --problems` | No. Shows pinned SHAs and the 36 problems / 196 checkpoints. |
| `uv run pytest` | No. 161 model-free tests using a fake `claude` executable. |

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
src/scb_atdd/workspace.py     deterministic digests and change sets
src/scb_atdd/doctor.py        preflight checks and opt-in probes
tests/fixtures/fake_claude.py fake CLI used by all tests
upstream/                     pinned clones (git-ignored)
runs/                         local artifacts (git-ignored)
```
