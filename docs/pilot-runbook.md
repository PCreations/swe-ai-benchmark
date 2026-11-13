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

`claude auth status --text` shows which account is logged in. The study freezes that account at its first call and refuses any call from another one (see docs/security.md, account pin); `doctor` shows it masked with its fingerprint.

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

## 11. Main study (all 36 problems, `configs/main.yaml`)

`configs/main.yaml` is a committed, complete config: protocol 0.3.0, `claude-opus-5-5`, CLI 2.1.317, the 36 problems, 2 repetitions, study `scb-atdd-main-01`. You no longer need to edit `configs/pilot.yaml`; if `git pull` refuses because of your local copy, discard it first with `git checkout configs/pilot.yaml`.

**Bench account, separate from your everyday one.** `configs/main.yaml` uses its own login directory, `~/.claude-scb`. Log the bench account in there once:

```bash
CLAUDE_CONFIG_DIR=~/.claude-scb claude auth login
```

Then check that the two logins are really separate: the first command must show the bench account, the second your everyday account.

```bash
CLAUDE_CONFIG_DIR=~/.claude-scb claude auth status --text
```

```bash
claude auth status --text
```

Keep Claude Code from updating itself during the study (`export DISABLE_AUTOUPDATER=1` in the shell that runs it), then:

```bash
uv run scb-atdd doctor --config configs/main.yaml
```

```bash
uv run scb-atdd calibrate --config configs/main.yaml --workers 4
```

Calibration evaluates 196 reference solutions twice in Docker (no quota). Running 4 evaluations at once can make timing-sensitive problems look non-deterministic, so recheck every flagged problem sequentially: delete its calibration records and calibrate again with one worker (the other checkpoints are skipped), e.g.

```bash
rm -rf runs/scb-atdd-main-01/calibration/pwd_manager
```

```bash
uv run scb-atdd calibrate --config configs/main.yaml --workers 1
```

Remove from `design.problems` only the problems that are still non-deterministic (or not evaluable) sequentially, before any model call.

```bash
uv run scb-atdd run --config configs/main.yaml --dry-run
```

Set `safeguards.max_total_calls` to the recommended value it prints (with every repair round), then launch in tmux:

```bash
uv run scb-atdd run --config configs/main.yaml --workers 3 --yes
```

`--workers 3` runs 3 trajectories at once: the subscription is used about 3 times faster, so expect more usage-limit stops; each stop is clean and `resume` continues. Resume with the same number of workers:

```bash
uv run scb-atdd resume --config configs/main.yaml --workers 3 --yes
```

## 12. QA study (protocol 0.4.0, `configs/qa.yaml`)

Same machine, login and problems as the main study. Reuse its calibration (same environment and pinned problems):

```bash
mkdir -p runs/scb-atdd-qa-01 && cp -R runs/scb-atdd-main-01/calibration runs/scb-atdd-qa-01/
```

```bash
uv run scb-atdd run --config configs/qa.yaml --dry-run
```

Protocol 0.5.0 continues B's session between TEST and IMPLEMENT. Check how your CLI version does it (two short calls, with your approval):

```bash
uv run scb-atdd doctor --config configs/qa.yaml --probe-resume
```

All three `probe.resume` lines must be PASS or INFO.

The dry-run's upper bound counts every repair and QA round and is far above what a run uses; set `safeguards.max_total_calls` in `configs/qa.yaml` to a cap you accept (the run stops cleanly at it and `resume` continues once raised), then:

```bash
uv run scb-atdd run --config configs/qa.yaml --workers 3 --yes
```

## Keep `runs/` private

`runs/` is git-ignored on purpose: it contains hidden-test names and expected outputs from the evaluator, the agents' code, and transcripts. Back it up to private storage only; never push it to a public repository. The SCBench data carries a "never in training corpora" canary.
