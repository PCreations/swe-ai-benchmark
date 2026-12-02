# Track S: results (2026-12-02)

One feature (waiting list and seat transfers on Indico's registration forms) built in seven chained steps, S1 to S7,
by each arm on its own code: arms A (agent alone), C (project guide), Q (guide + test-first in Indico's idiom), two
chains per arm, 42 runs. Each delivery goes through the browser QA loop (at most two rounds). Then the debt probe: an
eighth request (S8) implemented by arm A on the final code of each of the six chains, 6 runs. Sonnet 5.5, effort
medium. All 48 runs valid. Descriptive, no thresholds; two chains per arm is a small sample.
Incidents and protocol changes: `TRACK_S.md`. Data: `indico-bench-data` branch, `runs2/`.

## Per arm (means over 14 runs: 7 steps x 2 chains)

| | A | C | Q |
| --- | --- | --- | --- |
| Agent cost per step (dev + fixes) | $0.51 | $0.65 | $0.79 |
| of which development | $0.35 | $0.45 | $0.64 |
| of which fixes after QA | $0.16 | $0.20 | $0.15 |
| Agent cost for the whole chain S1-S7 | $3.59 | $4.55 | $5.54 |
| Agent minutes per step | 3.0 | 5.2 | 6.8 |
| QA cost per step | $0.91 | $0.91 | $0.81 |
| QA bugs found, round 1 | 1.07 | 1.07 | 0.57 |
| QA bugs still reported, round 2 | 0.14 | 0.36 | 0.29 |
| Hidden tests failed at delivery (total over 14 runs) | 1 | 2 | 0 |

Cost ratios on the whole chain: C/A x1.27, Q/A x1.54, Q/C x1.22.

## Agent cost per step ($, mean of the two chains)

| Step | A | C | Q |
| --- | --- | --- | --- |
| S1 | 0.53 | 0.73 | 1.16 |
| S2 | 0.41 | 0.97 | 0.97 |
| S3 | 0.39 | 0.53 | 0.52 |
| S4 | 0.75 | 1.00 | 1.16 |
| S5 | 0.33 | 0.40 | 0.40 |
| S6 | 0.94 | 0.55 | 0.83 |
| S7 | 0.24 | 0.38 | 0.50 |

No arm gets cheaper relative to A as the chain advances, except at S6 (see below); the gap does not close.

## Defects

- Hidden tests of the step failed at delivery: A-r1 S1 (1), C-r2 S1 (2). None in Q. All at S1, none after.
- Regressions of Indico's own suite: none in any run.
- Regressions of earlier steps (new, charged to the step that caused them): only at S6, and only the two
  partial-form tests (`TRACK_S.md` section 5): chains A-r1, C-r1, Q-r1, one per arm. No other regression of an earlier
  step in any chain.
- S6, A-r1: the rerun cost $1.39 against $0.48 for A-r2 (the QA found the scheduler crash and it took a fix round);
  that single run explains A's high S6 mean.

## Debt probe (S8 by arm A on each chain's final code)

| Chain | Agent cost | Agent minutes | QA bugs round 1 | S8 hidden tests failed | New regressions |
| --- | --- | --- | --- | --- | --- |
| A-r1 | $0.20 | 0.7 | 0 | 0 | 0 |
| A-r2 | $0.15 | 0.5 | 0 | 0 | 0 |
| C-r1 | $0.20 | 0.6 | 0 | 0 | 0 |
| C-r2 | $0.17 | 0.6 | 0 | 1 | 0 |
| Q-r1 | $0.24 | 0.8 | 1 | 0 | 0 |
| Q-r2 | $0.18 | 0.6 | 0 | 0 | 0 |

Means: A chains $0.18, C chains $0.19, Q chains $0.21. The next developer pays the same on every chain; the code
left by the test-first chains is not cheaper to extend, and not safer (the only QA bug of the probe is on a Q chain,
the only hidden failure on a C chain). The outstanding partial-form failures on A-r1, C-r1 and Q-r1 are inherited
from S6, not caused by the probe.

## What it says

1. Test-first in the project's idiom (Q) costs 1.54 times the agent alone over the seven steps, and 1.22 times the
   guide alone.
2. Q's deliveries reach the QA with about half as many bugs (0.57 against 1.07 per step) and no hidden failure. After
   the QA loop the three arms end in the same place: the loop removes what the method would have prevented. Q's fix
   cost is the same as A's ($0.15 against $0.16), so the bugs avoided did not pay for the tests written.
3. No payback along the chain: no regression that earlier tests would have caught differs between arms, and the debt
   probe costs the same on all six chains.
4. The harness lessons (clock control that hid a production failure, over-specified hidden tests) weigh as much as the
   arm effects on this sample.

Limits: two chains per arm; one feature; seven steps; a QA that tests only the current ticket; cost in dollars of
model usage, no human time.
