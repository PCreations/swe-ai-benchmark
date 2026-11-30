# Indico bench (`packages/indico-bench`)

Can a coding agent be left alone on a large codebase written by others, or does framing quality pay for itself?
Plan: `../no-net/INDICO_PLAN.md`. Phase records: `records/`.

Python, stdlib only for the bench itself (`python3 -m bench.<module>`); Indico runs in its own `.venv` per workspace.

## Layout

- `compose.yaml` — PostgreSQL 14 (as in Indico's CI) and Redis. `BENCH_ROOT=/srv/bench docker compose up -d`.
- `arms/` — frozen arm definitions: `arms.json` (instructions), `guide/CLAUDE.md` (project guide, arms B and C),
  `atdd-skills/` (the owner's skills, copied from `../no-net/arms/atdd-skills`, arm B).
- `bench/config.py` — paths, pinned commit, model, tools, deny list.
- `bench/workspace.py` — a ready workspace at any commit: `git archive` + fresh one-commit repo + `.venv`.
- `bench/services.py` — one empty database per run.
- `bench/suite.py`, `bench/baseline.py` — pytest runs, junit parsing, 3-run baseline with flaky exclusion.
- `bench/session.py` — one `claude -p` session (ported from `../no-net/src/sessions.ts`), with visibility, model,
  sandbox and private /tmp.
- `bench/isolation.py` — phase 0 proof of arm isolation.
- `bench/gh.py`, `bench/mine.py`, `bench/history.py`, `bench/link.py` — task mining (phase 1).

## Isolation of a session

- Workspace under `/srv/bench/ws/<run>`; config dir, HOME and /tmp fresh per session and deleted afterwards.
- Tools: Read, Grep, Glob, Edit, Write, Bash, Task (+ Skill in arm B). No web tools, no MCP.
- Bash runs in Claude Code's sandbox (bubblewrap) with no network domain allowed; PostgreSQL is reached by its Unix
  socket in `/srv/bench/pgsock`.
- `/home`, `/root`, `/run`, `/var/run`, the CLI's own install dirs are denied to every tool (sandbox `denyRead`,
  permission `deny` rules). Run outputs, the Indico clone and the hidden tests live under `/home/user`.

## Outside git

`/home/user/bench-data` (`BENCH_DATA`): mining output, baselines, transcripts, diffs, oracle outputs, `journal.csv`.
