# scb-atdd report — `scb-atdd-qa-mini-01`

## Method
- Protocol 0.6.0, model `claude-opus-5-5`, CLI 2.1.317, effort medium, subscription-only `claude -p`.
- Runner `af5a9cbc3116`, problems `9cd9ca3a51c3`, prompt set `1fcf0411b271`, config `a047e1ee5e9a`.
- Unit = trajectory (problem, arm, repetition). Primary outcome (preregistered): `mean_qa_rounds`. Rates are over **planned** checkpoints (censored/unreached = not passed).


## Flow
- Trajectories: 24; evaluated checkpoints: 132; censored or unreached checkpoints: {'atdd': 0, 'baseline': 0}.
- Trajectory status: datagate/atdd/rep-01=complete, datagate/atdd/rep-02=complete, datagate/atdd/rep-03=complete, datagate/baseline/rep-01=complete, datagate/baseline/rep-02=complete, datagate/baseline/rep-03=complete, env_manager/atdd/rep-01=complete, env_manager/atdd/rep-02=complete, env_manager/atdd/rep-03=complete, env_manager/baseline/rep-01=complete, env_manager/baseline/rep-02=complete, env_manager/baseline/rep-03=complete, etl_pipeline/atdd/rep-01=complete, etl_pipeline/atdd/rep-02=complete, etl_pipeline/atdd/rep-03=complete, etl_pipeline/baseline/rep-01=complete, etl_pipeline/baseline/rep-02=complete, etl_pipeline/baseline/rep-03=complete, file_query_tool/atdd/rep-01=complete, file_query_tool/atdd/rep-02=complete, file_query_tool/atdd/rep-03=complete, file_query_tool/baseline/rep-01=complete, file_query_tool/baseline/rep-02=complete, file_query_tool/baseline/rep-03=complete

## Primary result (B − A, `mean_qa_rounds`)
- Δ_global = **0.088** over 4 problem(s) with both arms; 95% problem-bootstrap CI: [-0.024, 0.200].
- No statistical significance claim is made; a non-significant difference does not show equivalence.

| problem | Δ `mean_qa_rounds` |
|---|---|
| datagate | -0.048 |
| env_manager | 0.000 |
| etl_pipeline | 0.200 |
| file_query_tool | 0.200 |

## Trajectories

| problem | arm | rep | strict ITT | all strict | earlier-test failures | breakages | est. API-equiv. USD | turns | mean erosion | mean verbosity | RED valid | GREEN | violations | weakened |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| datagate | atdd | 1 | 57.1% | no | 10 | 0 | 27.942 | 471 | 0.505 | 0.119 | 85.7% | 100.0% | 0 | 0 |
| datagate | atdd | 2 | 57.1% | no | 10 | 0 | 29.118 | 484 | 0.433 | 0.276 | 100.0% | 100.0% | 0 | 0 |
| datagate | atdd | 3 | 57.1% | no | 10 | 0 | 25.839 | 450 | 0.370 | 0.199 | 100.0% | 100.0% | 0 | 0 |
| datagate | baseline | 1 | 57.1% | no | 16 | 6 | 6.307 | 213 | 0.563 | 0.259 | — | — | — | — |
| datagate | baseline | 2 | 57.1% | no | 14 | 1 | 6.369 | 207 | 0.535 | 0.243 | — | — | — | — |
| datagate | baseline | 3 | 57.1% | no | 14 | 4 | 6.445 | 227 | 0.542 | 0.296 | — | — | — | — |
| env_manager | atdd | 1 | 100.0% | yes | 0 | 0 | 9.747 | 113 | 0.805 | 0.445 | 100.0% | 100.0% | 0 | 0 |
| env_manager | atdd | 2 | 100.0% | yes | 0 | 0 | 11.752 | 186 | 0.804 | 0.399 | 100.0% | 100.0% | 0 | 0 |
| env_manager | atdd | 3 | 100.0% | yes | 0 | 0 | 9.341 | 120 | 0.769 | 0.457 | 100.0% | 100.0% | 0 | 0 |
| env_manager | baseline | 1 | 100.0% | yes | 0 | 0 | 3.890 | 65 | 0.789 | 0.409 | — | — | — | — |
| env_manager | baseline | 2 | 100.0% | yes | 0 | 0 | 3.273 | 92 | 0.750 | 0.441 | — | — | — | — |
| env_manager | baseline | 3 | 100.0% | yes | 0 | 0 | 2.884 | 74 | 0.828 | 0.478 | — | — | — | — |
| etl_pipeline | atdd | 1 | 100.0% | yes | 0 | 0 | 7.432 | 118 | 0.521 | 0.568 | 100.0% | 100.0% | 0 | 0 |
| etl_pipeline | atdd | 2 | 100.0% | yes | 0 | 0 | 6.765 | 95 | 0.716 | 0.550 | 100.0% | 100.0% | 0 | 0 |
| etl_pipeline | atdd | 3 | 100.0% | yes | 0 | 0 | 7.292 | 104 | 0.466 | 0.489 | 100.0% | 100.0% | 0 | 0 |
| etl_pipeline | baseline | 1 | 100.0% | yes | 0 | 0 | 2.427 | 60 | 0.759 | 0.452 | — | — | — | — |
| etl_pipeline | baseline | 2 | 100.0% | yes | 0 | 0 | 2.312 | 58 | 0.756 | 0.272 | — | — | — | — |
| etl_pipeline | baseline | 3 | 100.0% | yes | 0 | 0 | 2.747 | 68 | 0.744 | 0.442 | — | — | — | — |
| file_query_tool | atdd | 1 | 100.0% | yes | 0 | 0 | 11.738 | 144 | 0.774 | 0.428 | 100.0% | 100.0% | 0 | 0 |
| file_query_tool | atdd | 2 | 100.0% | yes | 0 | 0 | 10.348 | 140 | 0.753 | 0.424 | 100.0% | 100.0% | 0 | 0 |
| file_query_tool | atdd | 3 | 100.0% | yes | 0 | 0 | 10.628 | 162 | 0.767 | 0.441 | 100.0% | 100.0% | 0 | 0 |
| file_query_tool | baseline | 1 | 100.0% | yes | 0 | 0 | 6.247 | 81 | 0.847 | 0.265 | — | — | — | — |
| file_query_tool | baseline | 2 | 100.0% | yes | 0 | 0 | 5.551 | 114 | 0.842 | 0.292 | — | — | — | — |
| file_query_tool | baseline | 3 | 100.0% | yes | 0 | 0 | 6.385 | 103 | 0.886 | 0.296 | — | — | — | — |

## Checkpoints

| problem | arm | rep | cp | strict | isolated | core | earlier-test failures | breakages | agent status | RED | GREEN | tokens out | est. USD | erosion | verbosity |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| datagate | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | setup_error | green | 24164 | 1.617 | 0.174 | 0.049 |
| datagate | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23091 | 1.862 | 0.291 | 0.071 |
| datagate | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 12435 | 1.058 | 0.445 | 0.076 |
| datagate | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 43779 | 3.308 | 0.670 | 0.164 |
| datagate | atdd | 1 | 5 | no | no | no | 0 | 0 | success | red_behavioral | green | 78164 | 5.950 | 0.683 | 0.168 |
| datagate | atdd | 1 | 6 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 79436 | 7.362 | 0.644 | 0.156 |
| datagate | atdd | 1 | 7 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 75368 | 6.787 | 0.631 | 0.152 |
| datagate | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 25131 | 1.706 | 0.181 | 0.190 |
| datagate | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27620 | 2.337 | 0.294 | 0.184 |
| datagate | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18578 | 1.472 | 0.358 | 0.183 |
| datagate | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 34430 | 2.555 | 0.544 | 0.333 |
| datagate | atdd | 2 | 5 | no | no | no | 0 | 0 | success | red_behavioral | green | 71497 | 5.907 | 0.584 | 0.317 |
| datagate | atdd | 2 | 6 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 62997 | 8.002 | 0.533 | 0.340 |
| datagate | atdd | 2 | 7 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 68594 | 7.139 | 0.539 | 0.382 |
| datagate | atdd | 3 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 25180 | 1.705 | 0.172 | 0.157 |
| datagate | atdd | 3 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23294 | 2.028 | 0.391 | 0.160 |
| datagate | atdd | 3 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 12588 | 1.103 | 0.394 | 0.183 |
| datagate | atdd | 3 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19356 | 2.573 | 0.432 | 0.232 |
| datagate | atdd | 3 | 5 | no | no | no | 0 | 0 | success | red_behavioral | green | 65370 | 6.697 | 0.452 | 0.232 |
| datagate | atdd | 3 | 6 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 53916 | 5.487 | 0.343 | 0.217 |
| datagate | atdd | 3 | 7 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 72569 | 6.245 | 0.405 | 0.211 |
| datagate | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 7842 | 0.827 | 0.411 | 0.217 |
| datagate | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 11062 | 0.529 | 0.491 | 0.232 |
| datagate | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 5865 | 0.293 | 0.593 | 0.220 |
| datagate | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 17485 | 0.745 | 0.597 | 0.326 |
| datagate | baseline | 1 | 5 | no | no | no | 0 | 0 | success | — | — | 24459 | 1.296 | 0.646 | 0.311 |
| datagate | baseline | 1 | 6 | no | yes | yes | 5 | 0 | success | — | — | 26111 | 1.316 | 0.587 | 0.261 |
| datagate | baseline | 1 | 7 | no | no | yes | 11 | 6 | success | — | — | 22766 | 1.301 | 0.618 | 0.249 |
| datagate | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 14031 | 0.595 | 0.327 | 0.218 |
| datagate | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 10598 | 0.519 | 0.506 | 0.214 |
| datagate | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 6627 | 0.321 | 0.548 | 0.213 |
| datagate | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 3624 | 0.829 | 0.598 | 0.268 |
| datagate | baseline | 2 | 5 | no | no | no | 0 | 0 | success | — | — | 26609 | 1.362 | 0.624 | 0.267 |
| datagate | baseline | 2 | 6 | no | yes | yes | 9 | 1 | success | — | — | 32607 | 1.535 | 0.557 | 0.262 |
| datagate | baseline | 2 | 7 | no | yes | yes | 5 | 0 | success | — | — | 22185 | 1.208 | 0.582 | 0.258 |
| datagate | baseline | 3 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 12596 | 0.528 | 0.409 | 0.223 |
| datagate | baseline | 3 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 7944 | 0.437 | 0.599 | 0.237 |
| datagate | baseline | 3 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 7070 | 0.341 | 0.514 | 0.233 |
| datagate | baseline | 3 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 16267 | 0.721 | 0.563 | 0.358 |
| datagate | baseline | 3 | 5 | no | no | no | 0 | 0 | success | — | — | 30261 | 1.439 | 0.618 | 0.341 |
| datagate | baseline | 3 | 6 | no | yes | yes | 5 | 0 | success | — | — | 34282 | 1.609 | 0.530 | 0.348 |
| datagate | baseline | 3 | 7 | no | no | no | 9 | 4 | success | — | — | 25336 | 1.370 | 0.563 | 0.334 |
| env_manager | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 25258 | 1.871 | 0.780 | 0.473 |
| env_manager | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18731 | 1.499 | 0.796 | 0.404 |
| env_manager | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17221 | 1.377 | 0.820 | 0.471 |
| env_manager | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22502 | 1.967 | 0.814 | 0.450 |
| env_manager | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 37221 | 3.034 | 0.814 | 0.428 |
| env_manager | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 39160 | 2.554 | 0.821 | 0.356 |
| env_manager | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19666 | 1.459 | 0.807 | 0.379 |
| env_manager | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21206 | 1.684 | 0.791 | 0.421 |
| env_manager | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18823 | 1.438 | 0.792 | 0.413 |
| env_manager | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 58980 | 4.616 | 0.808 | 0.427 |
| env_manager | atdd | 3 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 24701 | 1.771 | 0.722 | 0.421 |
| env_manager | atdd | 3 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 20051 | 1.499 | 0.800 | 0.391 |
| env_manager | atdd | 3 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17192 | 1.386 | 0.774 | 0.453 |
| env_manager | atdd | 3 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21860 | 2.056 | 0.778 | 0.527 |
| env_manager | atdd | 3 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 33429 | 2.629 | 0.770 | 0.492 |
| env_manager | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 405 | 0.876 | 0.729 | 0.447 |
| env_manager | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 8711 | 0.458 | 0.794 | 0.367 |
| env_manager | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 6796 | 0.419 | 0.815 | 0.444 |
| env_manager | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 10546 | 0.845 | 0.816 | 0.415 |
| env_manager | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 10693 | 1.291 | 0.792 | 0.370 |
| env_manager | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 13644 | 0.641 | 0.775 | 0.375 |
| env_manager | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 12200 | 0.472 | 0.710 | 0.429 |
| env_manager | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 9062 | 0.383 | 0.725 | 0.466 |
| env_manager | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 14500 | 0.693 | 0.768 | 0.439 |
| env_manager | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 22125 | 1.084 | 0.770 | 0.498 |
| env_manager | baseline | 3 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 12528 | 0.536 | 0.884 | 0.487 |
| env_manager | baseline | 3 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 6401 | 0.311 | 0.842 | 0.453 |
| env_manager | baseline | 3 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 13842 | 0.580 | 0.814 | 0.516 |
| env_manager | baseline | 3 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 9469 | 0.456 | 0.812 | 0.496 |
| env_manager | baseline | 3 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 19734 | 1.000 | 0.789 | 0.436 |
| etl_pipeline | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22887 | 1.729 | 0.332 | 0.538 |
| etl_pipeline | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21864 | 1.406 | 0.494 | 0.519 |
| etl_pipeline | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 20478 | 1.780 | 0.585 | 0.559 |
| etl_pipeline | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16857 | 1.244 | 0.607 | 0.600 |
| etl_pipeline | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16257 | 1.273 | 0.585 | 0.625 |
| etl_pipeline | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19338 | 1.402 | 0.638 | 0.657 |
| etl_pipeline | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21068 | 1.359 | 0.661 | 0.444 |
| etl_pipeline | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17765 | 1.538 | 0.776 | 0.508 |
| etl_pipeline | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16589 | 1.304 | 0.745 | 0.548 |
| etl_pipeline | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 14326 | 1.162 | 0.759 | 0.592 |
| etl_pipeline | atdd | 3 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21773 | 1.698 | 0.378 | 0.546 |
| etl_pipeline | atdd | 3 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21293 | 1.371 | 0.434 | 0.405 |
| etl_pipeline | atdd | 3 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17924 | 1.796 | 0.510 | 0.450 |
| etl_pipeline | atdd | 3 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 15321 | 1.199 | 0.537 | 0.496 |
| etl_pipeline | atdd | 3 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 14785 | 1.229 | 0.470 | 0.548 |
| etl_pipeline | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 9074 | 0.378 | 0.762 | 0.327 |
| etl_pipeline | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 10773 | 0.440 | 0.723 | 0.363 |
| etl_pipeline | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 10794 | 0.567 | 0.765 | 0.498 |
| etl_pipeline | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 13411 | 0.593 | 0.757 | 0.512 |
| etl_pipeline | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 8665 | 0.448 | 0.786 | 0.558 |
| etl_pipeline | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 9543 | 0.377 | 0.807 | 0.237 |
| etl_pipeline | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 14849 | 0.542 | 0.733 | 0.271 |
| etl_pipeline | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 10987 | 0.535 | 0.731 | 0.261 |
| etl_pipeline | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 9986 | 0.429 | 0.741 | 0.273 |
| etl_pipeline | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 9317 | 0.430 | 0.770 | 0.319 |
| etl_pipeline | baseline | 3 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 9487 | 0.404 | 0.675 | 0.354 |
| etl_pipeline | baseline | 3 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 16516 | 0.598 | 0.753 | 0.404 |
| etl_pipeline | baseline | 3 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 16955 | 0.819 | 0.756 | 0.455 |
| etl_pipeline | baseline | 3 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 10782 | 0.501 | 0.768 | 0.477 |
| etl_pipeline | baseline | 3 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 8272 | 0.426 | 0.766 | 0.518 |
| file_query_tool | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 35478 | 2.177 | 0.808 | 0.437 |
| file_query_tool | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 20317 | 2.295 | 0.766 | 0.445 |
| file_query_tool | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 14260 | 1.207 | 0.753 | 0.438 |
| file_query_tool | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 31855 | 1.975 | 0.781 | 0.446 |
| file_query_tool | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 73638 | 4.083 | 0.762 | 0.377 |
| file_query_tool | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 36124 | 2.107 | 0.765 | 0.404 |
| file_query_tool | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 12619 | 1.734 | 0.730 | 0.432 |
| file_query_tool | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16532 | 1.512 | 0.717 | 0.425 |
| file_query_tool | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 32588 | 1.955 | 0.760 | 0.427 |
| file_query_tool | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 49877 | 3.039 | 0.792 | 0.432 |
| file_query_tool | atdd | 3 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 33812 | 2.035 | 0.795 | 0.450 |
| file_query_tool | atdd | 3 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23268 | 1.945 | 0.756 | 0.462 |
| file_query_tool | atdd | 3 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16884 | 1.608 | 0.748 | 0.453 |
| file_query_tool | atdd | 3 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 26520 | 1.715 | 0.775 | 0.420 |
| file_query_tool | atdd | 3 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 52921 | 3.325 | 0.764 | 0.418 |
| file_query_tool | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 24429 | 0.902 | 0.881 | 0.233 |
| file_query_tool | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 3296 | 0.918 | 0.851 | 0.272 |
| file_query_tool | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 7859 | 0.352 | 0.839 | 0.268 |
| file_query_tool | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 24306 | 1.079 | 0.837 | 0.261 |
| file_query_tool | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 78608 | 2.996 | 0.828 | 0.295 |
| file_query_tool | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 30584 | 0.969 | 0.842 | 0.270 |
| file_query_tool | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 24535 | 1.207 | 0.817 | 0.303 |
| file_query_tool | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 6398 | 0.311 | 0.836 | 0.292 |
| file_query_tool | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 20133 | 0.933 | 0.851 | 0.281 |
| file_query_tool | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 45201 | 2.131 | 0.862 | 0.312 |
| file_query_tool | baseline | 3 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 28347 | 0.917 | 0.881 | 0.299 |
| file_query_tool | baseline | 3 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 12557 | 1.508 | 0.881 | 0.293 |
| file_query_tool | baseline | 3 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 6338 | 0.345 | 0.873 | 0.289 |
| file_query_tool | baseline | 3 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 26456 | 1.118 | 0.904 | 0.290 |
| file_query_tool | baseline | 3 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 56383 | 2.496 | 0.890 | 0.311 |

## Secondary comparisons (B − A, per-problem means)

| metric | Δ_global | 95% CI |
|---|---|---|
| strict_rate_itt | 0.000 | [0.000, 0.000] |
| strict_vs_reference_itt | 0.000 | [0.000, 0.000] |
| strict_rate_evaluated | 0.000 | [0.000, 0.000] |
| isolated_rate_itt | 0.024 | [0.000, 0.071] |
| core_rate_itt | 0.012 | [0.000, 0.036] |
| regression_failures | -1.167 | [-3.500, 0.000] |
| regression_breakages | -0.917 | [-2.750, 0.000] |
| estimated_api_equivalent_usd | 9.426 | [4.756, 17.156] |
| output_tokens | 80637.667 | [31729.500, 147075.333] |
| total_turns | 102.083 | [46.500, 201.833] |
| wall_seconds | 1222.487 | [601.768, 2406.278] |
| cost_slope_per_checkpoint | 0.236 | [-0.070, 0.657] |
| mean_erosion | -0.097 | [-0.162, -0.025] |
| mean_verbosity | 0.054 | [-0.039, 0.147] |
| final_erosion | -0.076 | [-0.142, -0.012] |
| final_verbosity | 0.052 | [-0.009, 0.113] |
| qa_acceptance_rate_itt | 0.000 | [0.000, 0.000] |
| first_pass_strict_rate_itt | -0.050 | [-0.150, 0.000] |
| mean_cost_per_checkpoint | 1.581 | [0.951, 2.520] |
| turns_slope_per_checkpoint | 0.564 | [-3.333, 6.266] |

## Notes
- `est. API-equiv. USD` is the CLI's client-side estimate at API list prices — **not** the subscription bill; incremental subscription cost is not observable.
- Erosion/verbosity: `scb-check` 0.1.3 on production code only (test files removed by the same rule for both arms).
- RED/GREEN measure workflow adherence on the agent's own tests, not correctness.
- `earlier-test failures` (upstream `regression_failures`): failing hidden tests from earlier checkpoints, so one miss is counted again at every later checkpoint. `breakages`: earlier hidden tests that passed at the previous checkpoint and fail now (something that worked was broken).
- Threats to validity and limits: see docs/protocol.md and docs/security.md.
