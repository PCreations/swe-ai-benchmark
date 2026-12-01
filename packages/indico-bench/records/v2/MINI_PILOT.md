# v2 mini-pilot record (2026-12-01)

12 runs, all valid: Track L tasks L03 (paper file types) and L04 (restricted user search) x arms A, C, Q x 1
repetition, plus Track S steps S1 and S2 for each arm, one at a time, in shuffled order. Sonnet 5.5, effort medium.
Arm B dropped from v2; blind review dropped from the study (both owner's decisions of 2026-12-01).
Data: `indico-bench-data` branch (`runs2/`, `journal2.csv`); dashboard https://claude.ai/artifact/SKvT86hvxh155iG3sBne7p

## Runs

| Run | Agent $ (dev + fixes) | QA $ | Agent min | QA bugs round 1 | QA bugs round 2 | Hidden | Delivered defects |
| --- | --- | --- | --- | --- | --- | --- | --- |
| S1-C | 0.83 | 1.06 | 6.8 | 3 | 0 | 8/8 | 0 |
| L04-A | 0.66 | 1.37 | 2.5 | 2 | 0 | 8/8 | 0 |
| S1-Q | 1.41 | 0.93 | 10.7 | 1 | 1 | 8/8 | 0 |
| S1-A | 0.67 | 1.01 | 5.3 | 1 | 0 | 7/8 | 1 |
| S2-A | 0.30 | 0.52 | 2.6 | 0 | — | 7/7 | 0 |
| L03-Q | 1.87 | 2.48 | 15.6 | 2 | 0 | 9/9 | 0 |
| S2-C | 1.09 | 1.35 | 9.4 | 1 | 0 | 7/7 | 0 |
| L03-A | 1.39 | 1.78 | 4.8 | 2 | 1 | 9/9 | 0 |
| S2-Q | 1.11 | 1.74 | 10.3 | 2 | 0 | 7/7 | 0 |
| L04-C | 1.77 | 0.48 | 9.7 | 1 | 0 | 8/8 | 0 |
| L04-Q | 1.30 | 0.60 | 9.7 | 2 | 0 | 8/8 | 0 |
| L03-C | 2.06 | 1.94 | 12.1 | 1 | 1 | 9/9 | 0 |

No regression and no regression of an earlier step in any run.

## Per arm (means over 4 runs)

| | A | C | Q |
| --- | --- | --- | --- |
| Agent cost (dev + fixes) | $0.75 | $1.44 | $1.42 |
| QA cost | $1.17 | $1.21 | $1.44 |
| Agent minutes | 3.8 | 9.5 | 11.6 |
| QA bugs, round 1 | 1.25 | 1.50 | 1.75 |
| QA bugs still there in round 2 | 0.25 | 0.25 | 0.25 |
| Delivered defects | 0.25 | 0 | 0 |

## Cost and time

Total $29.71 at API prices (agent $14.46, QA $15.25). Per run: Track L $2.95, Track S $2.00 (agent + QA). About 45 min
of wall time per run (implementation, two deployments, two QA sessions, fix sessions, oracles).

Estimate for the full v2 (A, C, Q; 2 repetitions): Track L 60 runs x ~$3 = ~$180; Track S 42 runs x $2-3 (later steps
may cost more) = ~$85-125; debt probe 6 chains x ~$3 = ~$20. About $280-330, ~100 runs x ~45 min = ~75 h of
sequential run time, over several usage windows.

## Incidents and changes during the mini-pilot

- Config-driven features (L04 `ALLOW_PUBLIC_USER_SEARCH`, L08 `LOCAL_USERNAMES`) could not be QA'd: the QA instance now
  runs with the task's `qa_config` and the QA is told about it. L04-A was rerun with it.
- Blind review removed (owner's decision); runs recorded before keep it in their files, ignored everywhere.
- Status reports during the run gave wrong round-2 bug counts for several runs (the QA rounds column was read instead);
  the table above is right.

## What it shows

1. The loop works: the QA finds real, reproducible bugs in every arm (1 to 3 per delivery) and the agents fix almost
   all of them from the report alone.
2. Hidden tests are still at the ceiling after the loop (11 of 12 runs pass all of them): the QA loop itself removes
   most defects before the oracles. The defects that discriminate arms are now the QA findings (late defects, that a
   human tester would have to find) and, in Track S, what later steps cost and break.
3. On these 12 runs Q does not reduce QA findings (1.75 vs 1.50 for C and 1.25 for A) and costs about as much as C,
   twice A. Four runs per arm: an indication, not a result.
