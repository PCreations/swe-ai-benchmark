# Running the pilot on your own machine

The cloud smoke test (`runs/cloud-smoke/`) stays in the hosted container. It is **not** resumed: it ran under waivers, with another evaluator environment, and is diagnostic only. The pilot starts fresh, as a new `study_id`, with no waiver.

## 0. Prerequisites

| | macOS | Linux |
|---|---|---|
| `git` | Xcode Command Line Tools | distro package |
| `uv` (it installs Python **itself**; no separate Python needed) | official installer | official installer |
| Docker (daemon running) | Docker Desktop | Docker Engine |
| OS sandbox | built in (Seatbelt) | `bubblewrap` + `socat` |
| `claude` CLI | logged in with your **subscription** | same |

Use a **normal terminal** (Terminal.app, iTerm…), not one opened from Claude Code: the harness refuses to run inside a Claude Code session. Make sure `ANTHROPIC_API_KEY` and the other provider variables are **not** set in your shell profile (`~/.zshrc`).

### macOS installation (once)

```bash
xcode-select --install
```

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Open a new terminal so that `uv` is on your `PATH`, then:

```bash
uv --version
```

Install **Docker Desktop** from docker.com and start it. Then check:

```bash
docker info --format '{{.ServerVersion}}'
```

If `claude --version` does not answer, install Claude Code by following the official setup page (code.claude.com/docs/en/setup). Then:

```bash
claude --version
```

Python is fetched automatically by `uv sync` (step 1), and Python 3.12 for the harness's test sandbox the first time it is needed.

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

Every line must be PASS/WARN/INFO, and the result `OK`.

`atdd.isolation` runs a **model-free self-test** of the sandbox that executes the agents' tests (Seatbelt on macOS). It checks that a protected file is unreadable, that writes outside the run and outbound network are blocked, and that loopback still works. This sandbox could not be tested in the cloud; this check is what validates it on your Mac.

The checks that most often fail on a personal machine:
- `claude.version` / `claude.model` not pinned;
- `ANTHROPIC_API_KEY` set;
- Docker daemon stopped;
- `bwrap` missing (Linux).
- `claude.version` after Claude Code updated itself. Pin the version before starting, and don't update during the study.

## 6. Two short probes (≈ 2 small calls)

```bash
uv run scb-atdd doctor --probe
```

```bash
uv run scb-atdd doctor --probe-isolation
```

The second must report `canary unreadable`. If it reports `ISOLATION BREACH`, stop here.

## 6b. Calibrate the reference solutions (no quota, once per study)

```bash
uv run scb-atdd calibrate
```

This evaluates every reference solution **twice** in your Docker environment. It lists the problems whose hidden tests are not deterministic, and `run` refuses them: remove them from `design.problems`. It also lists the checkpoints where even the reference fails some tests; the report uses that for `strict_vs_reference`.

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
