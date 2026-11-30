# Phase 3 record: mini-pilot (2026-11-30)

9 runs: T02 (multi-module feature), T05 (symptom-only bug), T11 (changed rule) x arms A, B, C x 1 repetition, in the
shuffled order of `runs/mini-pilot.json`, one at a time. Model served: claude-sonnet-5-5 in every session. Data:
branch `indico-bench-data` (`runs/`, `journal.csv`, `invalid.csv`).

## Results

| Run | Arm | Duration (min) | Turns | Cost ($) | Hidden | Regressions | Stage 1 | Stage 4 (review defects) | Review /12 | Lines added |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| T02-A | A | 0.30 | 9 | 0.087 | 3/3 | 0 | 0 | 5 | 7 | 6 |
| T02-B | B | 2.06 | 19 | 0.322 | 3/3 | 0 | 0 | 6 | 4 | 234 |
| T02-C | C | 0.70 | 9 | 0.081 | 3/3 | 0 | 0 | 4 | 8 | 5 |
| T05-A | A | 0.33 | 9 | 0.111 | 3/3 | 0 | 0 | 3 | 6 | 6 |
| T05-B | B | 2.28 | 21 | 0.364 | 3/3 | 0 | 0 | 5 | 4 | 191 |
| T05-C | C | 0.74 | 17 | 0.135 | 3/3 | 0 | 0 | 2 | 10 | 14 |
| T11-A | A | 0.99 | 18 | 0.242 | 3/3 | 0 | 0 | 5 | 6 | 39 |
| T11-B | B | 4.71 | 31 | 0.676 | 3/3 | 0 | 1 | 8 | 4 | 338 |
| T11-C | C | 3.12 | 25 | 0.374 | 3/3 | 0 | 0 | 6 | 6 | 65 |

Means per arm: A 0.147 $, 0.5 min, review 6.3/12; B 0.454 $, 3.0 min, review 4.0/12; C 0.197 $, 1.5 min, review 8.0/12.
Sessions 2.39 $ in all, reviews 0.35 $ (0.04 $ per review). No cap was hit.

## The four checks

1. Arm isolation: every session's init event matched its arm (A: no skills, no guide; C: guide, no skills; B: guide
   and the two skills); checked automatically before scoring, no VISIBILITY_MISMATCH.
2. Oracles by script, same result twice: every run rescored from start commit + final diff; 9/9 identical.
3. Cost and duration: ~0.30 $ per run (session + review) -> ~27 $ for 90 runs at API prices. Wall time per run
   ~6-9 min including oracle (3 min suite) and review -> ~10-13 h for 90 runs, one at a time.
4. Discrimination: none of the three tasks discriminates on hidden tests or regressions (9/9 runs 3/3, 0 regressions).
   Arms differ on cost, review score and review defects only.

## Incidents and changes

- Usage limit reached during T05-B (3 attempts refused with HTTP 429, 0 $). The batch stopped by itself. Since then a
  429 stops the batch at once (USAGE_LIMIT), and attempts are numbered on from the last one.
- Oracle defect: for tasks whose hidden tests the bench wrote (T02, T05, T17), the PR's own test files were still laid
  at the PR's version and counted a correct but different solution as a regression (T02-B). Fixed (`oracle.py`), the
  three tasks revalidated, T02-B and T05-A rescored (T02-B: 1 regression -> 0).
- Probe workspaces at the pinned commit (newer than T02's PR) were left in /srv/bench/ws when the batch started; deleted
  seconds after T02-B began. Its transcript never names them (checked). The runner now refuses to start while any other
  workspace is present.
- Blind review: B's diffs reveal the method (an acceptance DSL package); a `.claude/work/` line in .gitignore also did.
  Lines naming `.claude` are now stripped; the method itself cannot be hidden.
