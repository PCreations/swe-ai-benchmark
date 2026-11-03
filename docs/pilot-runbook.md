# Running the pilot on your own machine

The cloud smoke test (`runs/cloud-smoke/`) stays in the hosted container. It is **not** resumed: it ran under waivers, with another evaluator environment, and is diagnostic only. The pilot starts fresh, as a new `study_id`, with no waiver.

## 0. Prerequisites

| | Linux (recommended) | macOS |
|---|---|---|
| Python ≥ 3.11, `uv`, `git` | required | required |
| Docker (daemon running) | required (official evaluator) | Docker Desktop |
| OS sandbox | `bubblewrap` + `socat` | built in (Seatbelt); **the macOS sandbox for agent-written tests was never exercised**, so prefer Linux, or check it first with step 6 |
| `claude` CLI | logged in with your **subscription** (`claude auth login`) | same |

Use a **normal terminal**, not one opened from Claude Code: the harness refuses to run inside a Claude Code session. Make sure `ANTHROPIC_API_KEY` and the other provider variables are **not** set in your shell profile.

## 1. Get the code and the pinned upstream

```bash
git clone https://github.com/PCreations/swe-ai-benchmark.git
```

```bash
cd swe-ai-benchmark && git checkout claude/affectionate-hamilton-8dnsmr
```

```bash
uv sync
```

```bash
scripts/fetch_upstream.sh
```

```bash
(cd upstream/slop-code-bench && uv sync)
```

On Debian/Ubuntu, if bubblewrap and socat are missing:

```bash
sudo apt-get install -y bubblewrap socat
```

## 2. Model-free sanity check (no quota)

```bash
uv run pytest
```

Expected: everything passes (≈2–3 min; the integration tests use the real evaluator).

## 3. Subscription login and version pin

```bash
claude auth login
```

```bash
claude auth status --text
```

```bash
claude --version
```

Keep the CLI version **fixed for the whole study**. Do not update Claude Code until the pilot is finished. `doctor` and every call refuse on a version mismatch.

## 4. Edit `configs/pilot.yaml` (choose BEFORE seeing any comparative result)

- `claude.cli_version`: the exact output of `claude --version`, e.g. `"2.1.316"`.
- `claude.model`: a full model id, never an alias. It is identical for both arms for the whole study.
- `design.problems`: 5–6 varied problems. Candidates from the audit (Easy, ≤ 5 checkpoints): `file_backup`, `code_search`, `etl_pipeline`, `env_manager`, `migrate_configs`, `xjq`, `l2m`. Adding 1–2 Medium problems gives variety. List everything with `uv run scb-atdd inspect --problems`.
- `design.repetitions`: 1 = feasibility only; 3 = what the plan aims for.
- `safeguards.max_total_calls`: the "planned calls" number from step 7. Optionally set `daily_call_limit` to spread the run over several days.
- `study_id`: e.g. `scb-atdd-pilot-01`.

## 5. Offline preflight (no quota)

```bash
uv run scb-atdd doctor
```

Every line must be PASS/WARN/INFO, and the result `OK`. The checks that most often fail on a personal machine:
- `claude.version` / `claude.model` not pinned;
- `ANTHROPIC_API_KEY` set;
- Docker daemon stopped;
- `bwrap` missing.

## 6. Two short probes (≈ 2 small calls)

```bash
uv run scb-atdd doctor --probe
```

```bash
uv run scb-atdd doctor --probe-isolation
```

The second must report `canary unreadable`. If it reports `ISOLATION BREACH`, stop here.

## 7. Review the plan (no quota)

```bash
uv run scb-atdd run --dry-run
```

It shows the schedule (A/B order, counterbalanced), the number of planned `claude -p` calls (baseline 1 per checkpoint, ATDD 2 per checkpoint), the model and the budget. Set `safeguards.max_total_calls` accordingly.

## 8. Launch, in a session that survives closing the terminal

```bash
tmux new -s pilot
```

```bash
uv run scb-atdd run --yes
```

`Ctrl-C` or a `kill` is safe: the current invocation is recorded as interrupted and is retried on resume.

## 9. Resume after a quota stop, an interruption or a reboot

A usage limit, an expired login or a crash makes the run stop cleanly (exit code 3). There is never an API fallback. Wait for the limit to reset, then:

```bash
uv run scb-atdd resume --yes
```

Completed checkpoints are never re-run. Changing the model, CLI version, prompts, config or upstream SHAs makes `resume` refuse; that is intentional.

## 10. Results (no quota)

```bash
uv run scb-atdd report
```

The output goes to `runs/<study_id>/report/`: `report.md`, `results.csv`, `trajectories.csv`, `stats.json` and `strict_by_checkpoint.svg`.

## Keep `runs/` private

`runs/` is git-ignored on purpose: it contains hidden-test names and expected outputs from the evaluator, the agents' code, and transcripts. Back it up to private storage only; never push it to a public repository. The SCBench data carries a "never in training corpora" canary.
