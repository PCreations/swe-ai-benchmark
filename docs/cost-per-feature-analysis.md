# Cost per feature, normalized by ticket size (exploratory, 2026-11-24)

Question: once costs are normalized by the size of each ticket, does B's cost per feature flatten (an asymptote) or
fall below A's, as the code base grows? Post hoc analysis of the existing data, no new model call. Exploratory: not
preregistered.

## Method

- **Ticket size**, per (problem, checkpoint), from benchmark material only:
  - `ref_churn`: non-blank, non-comment lines changed between the reference solutions of checkpoints N−1 and N
    (all of solution 1 for N = 1);
  - `spec_words`: words of the checkpoint's specification;
  - `new_tests`: hidden tests introduced by the checkpoint (core + functionality + error).
  The three give the same conclusions; figures below use `ref_churn`.
- **Cost**: API-equivalent dollars of one checkpoint, averaged over repetitions, matched by (problem, checkpoint).
  "First delivery" = the delivery before any QA feedback; "total" = until QA acceptance (or 3 fix rounds).
- **Growth**: OLS slope of log(cost / size) on the checkpoint index, with problem fixed effects (each problem compared
  with itself, so the long problems that alone reach checkpoints 6–8 do not bias the curve). 95 % CIs: problem
  bootstrap.
- Normalizing does not change the B/A comparison of one checkpoint (both arms get the same ticket); it changes the
  growth over checkpoints. B/A ratios are therefore computed on matched checkpoints, without size.

## Results

### 1. No asymptote, in either arm

Cost per changed line keeps rising from one checkpoint to the next:

| study, cost | A | B |
|---|---|---|
| main-01 (no QA), delivery | +16.7 %/checkpoint [+8.5, +25.0] | +14.2 % [+6.6, +23.0] |
| qa-01, first delivery | +17.5 % [+9.9, +26.1] | +12.4 % [+4.8, +21.7] |
| qa-01, until acceptance | +35.2 % [+22.8, +49.4] | +25.6 % [+15.6, +36.9] |
| qa-agent-02 (5 problems), until acceptance | +13.4 % [+6.4, +23.4] | +6.8 % [+0.9, +11.8] |

B's normalized cost grows less fast in relative terms, but it still grows: no plateau within 8 checkpoints.
(In dollars, B's slope is steeper, as reported in the QA study: B starts 2–3 times higher, so a smaller relative
growth is still more dollars per checkpoint.)

### 2. B's overhead narrows, mostly because its fixed part gets diluted

B/A cost ratio on matched checkpoints, by checkpoint index:

| checkpoint | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| problems | 35 | 35 | 35 | 32 | 26 | 13 | 7 | 5 |
| qa-01, until acceptance | 3.35 | 2.83 | 2.87 | 2.44 | 2.49 | 2.71 | 2.58 | 1.77 |
| main-01, B's IMPLEMENT phase / A | 1.08 | 1.12 | 1.15 | 1.07 | 1.07 | 1.12 | 1.00 | 1.09 |
| main-01, B's TEST phase / A | 0.98 | 0.97 | 1.00 | 0.79 | 0.89 | 0.87 | 0.92 | 0.68 |

- qa-01 (until acceptance): the ratio falls by 5.5 % per checkpoint [−9.4, −0.9]; first delivery −4.1 % [−7.1, −1.4];
  main-01 −2.2 % [−5.2, +0.9].
- The cleanest design is main-01 (separate TEST and IMPLEMENT sessions, no QA). There, **B's implementation costs what
  A's whole delivery costs, at every checkpoint** (ratio 1.0–1.15, trend −0.7 % [−3.1, +2.0]): the code written under
  ATDD does not make the next feature cheaper to implement. What narrows is the TEST phase, whose cost grows more slowly
  than the features (−4.1 %/checkpoint relative to A).
- QA fix rounds: both arms need more of them as the code base grows (+0.20 and +0.23 rounds per checkpoint), and as
  many in B as in A; a B round costs about twice an A round. B's fewer true regressions (1.6 vs 4.1 per trajectory)
  do not turn into fewer fix rounds.

### 3. Crossover: outside the benchmark

Extrapolating the qa-01 trend (log-linear, problem fixed effects), B's total cost would equal A's around checkpoint
21, 95 % CI [13, 120]. SCBench problems stop at 8 checkpoints in these data, so a crossover is not observed and the
extrapolation is speculative.

## Conclusion

Normalized by ticket size, no arm reaches an asymptote: a feature costs more per changed line as the code base grows,
in both arms. B's extra cost shrinks in relative terms (×3.3 at checkpoint 1, ×1.8 at checkpoint 8 in the QA study),
but mainly because writing the tests is a roughly fixed cost that the growing features dilute. The implementation
itself is not cheaper on ATDD code, and fix rounds are as frequent. B's quality gains (fewer regressions, less erosion)
are real but do not pay back in cost within 8 checkpoints. Testing "quality pays back eventually" needs longer
horizons (20+ features on one code base) than SCBench offers.
