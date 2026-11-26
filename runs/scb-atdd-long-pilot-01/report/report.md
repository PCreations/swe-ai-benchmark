# scb-atdd report — `scb-atdd-long-pilot-01`

## Method
- Protocol 0.8.0, model `claude-opus-5-5`, CLI 2.1.317, effort medium, subscription-only `claude -p`.
- Runner `af5a9cbc3116`, problems `9cd9ca3a51c3`, prompt set `1a03a03f593f`, config `30c61a3e3e3d`.
- Unit = trajectory (problem, arm, repetition). Primary outcome (preregistered): `mean_qa_rounds`. Rates are over **planned** checkpoints (censored/unreached = not passed).


## Flow
- Trajectories: 2; evaluated checkpoints: 50; censored or unreached checkpoints: {'atdd': 0, 'baseline': 0}.
- Trajectory status: cfgpipe/atdd/rep-01=complete, cfgpipe/baseline/rep-01=complete

## Primary result (B − A, `mean_qa_rounds`)
- Δ_global = **0.000** over 1 problem(s) with both arms; 95% problem-bootstrap CI: not estimable (fewer than 2 problems).
- No statistical significance claim is made; a non-significant difference does not show equivalence.

| problem | Δ `mean_qa_rounds` |
|---|---|
| cfgpipe | 0.000 |

## Long-horizon outcomes (matched tickets, developer cost, QA engineer excluded)

- Tickets with a cost in both arms: 25 of 25 (0 left out: cost unknown in an arm).
- **Decision rule: not decidable: the preregistered interval needs at least two problems.**
- The problem-bootstrap interval is the preregistered one (needs at least two problems). The ticket-bootstrap interval treats the tickets of a problem as independent: descriptive only.
- Crossover (ticket where the fitted B/A line reaches 1, extrapolated): none (the ratio does not fall).

| outcome | tickets | estimate | 95 % CI (problems) | 95 % CI (tickets, descriptive) |
|---|---|---|---|---|
| H1 (primary): change of the B/A cost ratio per ticket | 25 | +0.5% | — | [-1.2%, +2.2%] |
| H2: B/A cost ratio over the last third of the tickets | 9 | 4.40 | — | [3.52, 5.56] |
| H3: change per ticket of (B outside its TEST phase) / A | 25 | +0.3% | — | [-1.5%, +2.4%] |
| H3 on change requests only | 5 | +0.7% | — | [+0.1%, +4.0%] |
| B/A cost ratio, all tickets | 25 | 4.14 | — | [3.75, 4.59] |
| B/A cost ratio, tickets of type CR | 5 | 4.40 | — | [3.93, 4.84] |
| B/A cost ratio, tickets of type F | 15 | 4.02 | — | [3.58, 4.55] |
| B/A cost ratio, tickets of type INC | 2 | 3.43 | — | [2.75, 4.27] |
| B/A cost ratio, tickets of type NF | 3 | 4.88 | — | [3.71, 7.95] |
| change per ticket of cost per changed reference line, arm baseline | 25 | +4.4% | — | [+2.2%, +6.7%] |
| change per ticket of cost per changed reference line, arm atdd | 25 | +4.9% | — | [+2.1%, +7.7%] |


## Trajectories

| problem | arm | rep | strict ITT | all strict | earlier-test failures | breakages | est. API-equiv. USD | turns | mean erosion | mean verbosity | RED valid | GREEN | violations | weakened |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| cfgpipe | atdd | 1 | 100.0% | yes | 0 | 0 | 61.672 | 789 | 0.640 | 0.512 | 100.0% | 100.0% | 0 | 7 |
| cfgpipe | baseline | 1 | 100.0% | yes | 0 | 0 | 14.990 | 359 | 0.589 | 0.340 | — | — | — | — |

## Checkpoints

| problem | arm | rep | cp | strict | isolated | core | earlier-test failures | breakages | agent status | RED | GREEN | tokens out | est. USD | erosion | verbosity |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| cfgpipe | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17174 | 1.348 | 0.376 | 0.373 |
| cfgpipe | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22219 | 1.930 | 0.504 | 0.500 |
| cfgpipe | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 20303 | 1.866 | 0.494 | 0.489 |
| cfgpipe | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 33277 | 2.166 | 0.467 | 0.454 |
| cfgpipe | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27749 | 2.533 | 0.411 | 0.432 |
| cfgpipe | atdd | 1 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27886 | 2.862 | 0.469 | 0.409 |
| cfgpipe | atdd | 1 | 7 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18880 | 1.611 | 0.508 | 0.532 |
| cfgpipe | atdd | 1 | 8 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 26190 | 2.380 | 0.546 | 0.554 |
| cfgpipe | atdd | 1 | 9 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27743 | 2.251 | 0.570 | 0.574 |
| cfgpipe | atdd | 1 | 10 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23233 | 2.195 | 0.696 | 0.618 |
| cfgpipe | atdd | 1 | 11 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 15024 | 1.544 | 0.706 | 0.615 |
| cfgpipe | atdd | 1 | 12 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 25971 | 2.360 | 0.710 | 0.591 |
| cfgpipe | atdd | 1 | 13 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 31672 | 2.537 | 0.710 | 0.565 |
| cfgpipe | atdd | 1 | 14 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 33441 | 2.787 | 0.732 | 0.547 |
| cfgpipe | atdd | 1 | 15 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17015 | 2.268 | 0.681 | 0.536 |
| cfgpipe | atdd | 1 | 16 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 43963 | 3.704 | 0.690 | 0.530 |
| cfgpipe | atdd | 1 | 17 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27725 | 2.809 | 0.699 | 0.524 |
| cfgpipe | atdd | 1 | 18 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21638 | 1.879 | 0.722 | 0.516 |
| cfgpipe | atdd | 1 | 19 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 32027 | 3.158 | 0.722 | 0.502 |
| cfgpipe | atdd | 1 | 20 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 29246 | 2.265 | 0.753 | 0.517 |
| cfgpipe | atdd | 1 | 21 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 5089 | 2.021 | 0.756 | 0.509 |
| cfgpipe | atdd | 1 | 22 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 44192 | 3.416 | 0.770 | 0.493 |
| cfgpipe | atdd | 1 | 23 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27110 | 2.376 | 0.769 | 0.492 |
| cfgpipe | atdd | 1 | 24 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 32154 | 2.341 | 0.771 | 0.461 |
| cfgpipe | atdd | 1 | 25 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 35786 | 5.062 | 0.766 | 0.463 |
| cfgpipe | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 9100 | 0.422 | 0.247 | 0.312 |
| cfgpipe | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 10344 | 0.461 | 0.537 | 0.446 |
| cfgpipe | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 6936 | 0.402 | 0.469 | 0.393 |
| cfgpipe | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 19944 | 0.795 | 0.430 | 0.335 |
| cfgpipe | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 11286 | 0.538 | 0.484 | 0.372 |
| cfgpipe | baseline | 1 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 11889 | 0.603 | 0.493 | 0.357 |
| cfgpipe | baseline | 1 | 7 | yes | yes | yes | 0 | 0 | success | — | — | 4629 | 0.327 | 0.528 | 0.424 |
| cfgpipe | baseline | 1 | 8 | yes | yes | yes | 0 | 0 | success | — | — | 9296 | 0.531 | 0.535 | 0.406 |
| cfgpipe | baseline | 1 | 9 | yes | yes | yes | 0 | 0 | success | — | — | 9829 | 0.522 | 0.540 | 0.401 |
| cfgpipe | baseline | 1 | 10 | yes | yes | yes | 0 | 0 | success | — | — | 12613 | 0.657 | 0.620 | 0.393 |
| cfgpipe | baseline | 1 | 11 | yes | yes | yes | 0 | 0 | success | — | — | 5005 | 0.420 | 0.628 | 0.388 |
| cfgpipe | baseline | 1 | 12 | yes | yes | yes | 0 | 0 | success | — | — | 10936 | 0.599 | 0.634 | 0.316 |
| cfgpipe | baseline | 1 | 13 | yes | yes | yes | 0 | 0 | success | — | — | 12969 | 0.704 | 0.618 | 0.297 |
| cfgpipe | baseline | 1 | 14 | yes | yes | yes | 0 | 0 | success | — | — | 10594 | 0.653 | 0.631 | 0.289 |
| cfgpipe | baseline | 1 | 15 | yes | yes | yes | 0 | 0 | success | — | — | 8313 | 0.509 | 0.609 | 0.284 |
| cfgpipe | baseline | 1 | 16 | yes | yes | yes | 0 | 0 | success | — | — | 20387 | 1.026 | 0.619 | 0.284 |
| cfgpipe | baseline | 1 | 17 | yes | yes | yes | 0 | 0 | success | — | — | 7060 | 0.398 | 0.650 | 0.296 |
| cfgpipe | baseline | 1 | 18 | yes | yes | yes | 0 | 0 | success | — | — | 10863 | 0.577 | 0.678 | 0.295 |
| cfgpipe | baseline | 1 | 19 | yes | yes | yes | 0 | 0 | success | — | — | 10131 | 0.610 | 0.681 | 0.291 |
| cfgpipe | baseline | 1 | 20 | yes | yes | yes | 0 | 0 | success | — | — | 11420 | 0.610 | 0.694 | 0.291 |
| cfgpipe | baseline | 1 | 21 | yes | yes | yes | 0 | 0 | success | — | — | 8866 | 0.424 | 0.702 | 0.333 |
| cfgpipe | baseline | 1 | 22 | yes | yes | yes | 0 | 0 | success | — | — | 25885 | 1.241 | 0.668 | 0.329 |
| cfgpipe | baseline | 1 | 23 | yes | yes | yes | 0 | 0 | success | — | — | 9456 | 0.517 | 0.678 | 0.317 |
| cfgpipe | baseline | 1 | 24 | yes | yes | yes | 0 | 0 | success | — | — | 17471 | 0.806 | 0.681 | 0.319 |
| cfgpipe | baseline | 1 | 25 | yes | yes | yes | 0 | 0 | success | — | — | 11981 | 0.637 | 0.682 | 0.322 |

## Secondary comparisons (B − A, per-problem means)

| metric | Δ_global | 95% CI |
|---|---|---|
| strict_rate_itt | 0.000 | — |
| strict_vs_reference_itt | 0.000 | — |
| strict_rate_evaluated | 0.000 | — |
| isolated_rate_itt | 0.000 | — |
| core_rate_itt | 0.000 | — |
| regression_failures | 0.000 | — |
| regression_breakages | 0.000 | — |
| estimated_api_equivalent_usd | 46.682 | — |
| output_tokens | 379504.000 | — |
| total_turns | 430.000 | — |
| wall_seconds | 10829.206 | — |
| cost_slope_per_checkpoint | 0.045 | — |
| mean_erosion | 0.051 | — |
| mean_verbosity | 0.172 | — |
| final_erosion | 0.084 | — |
| final_verbosity | 0.140 | — |
| qa_acceptance_rate_itt | 0.000 | — |
| first_pass_strict_rate_itt | 0.000 | — |
| mean_cost_per_checkpoint | 1.867 | — |
| turns_slope_per_checkpoint | 0.342 | — |
| qa_agent_cost_usd | 0.123 | — |

## Notes
- `est. API-equiv. USD` is the CLI's client-side estimate at API list prices — **not** the subscription bill; incremental subscription cost is not observable.
- Erosion/verbosity: `scb-check` 0.1.3 on production code only (test files removed by the same rule for both arms).
- RED/GREEN measure workflow adherence on the agent's own tests, not correctness.
- `earlier-test failures` (upstream `regression_failures`): failing hidden tests from earlier checkpoints, so one miss is counted again at every later checkpoint. `breakages`: earlier hidden tests that passed at the previous checkpoint and fail now (something that worked was broken).
- Threats to validity and limits: see docs/protocol.md and docs/security.md.
