# scb-atdd report — `scb-atdd-qa-agent-02`

## Method
- Protocol 0.7.1, model `claude-opus-5-5`, CLI 2.1.317, effort medium, subscription-only `claude -p`.
- Runner `af5a9cbc3116`, problems `9cd9ca3a51c3`, prompt set `1a03a03f593f`, config `b0e5a9a224f5`.
- Unit = trajectory (problem, arm, repetition). Primary outcome (preregistered): `mean_qa_rounds`. Rates are over **planned** checkpoints (censored/unreached = not passed).


## Flow
- Trajectories: 30; evaluated checkpoints: 150; censored or unreached checkpoints: {'atdd': 0, 'baseline': 0}.
- Trajectory status: datagate/atdd/rep-01=complete, datagate/atdd/rep-02=complete, datagate/atdd/rep-03=complete, datagate/baseline/rep-01=complete, datagate/baseline/rep-02=complete, datagate/baseline/rep-03=complete, env_manager/atdd/rep-01=complete, env_manager/atdd/rep-02=complete, env_manager/atdd/rep-03=complete, env_manager/baseline/rep-01=complete, env_manager/baseline/rep-02=complete, env_manager/baseline/rep-03=complete, etl_pipeline/atdd/rep-01=complete, etl_pipeline/atdd/rep-02=complete, etl_pipeline/atdd/rep-03=complete, etl_pipeline/baseline/rep-01=complete, etl_pipeline/baseline/rep-02=complete, etl_pipeline/baseline/rep-03=complete, eve_jump_planner/atdd/rep-01=complete, eve_jump_planner/atdd/rep-02=complete, eve_jump_planner/atdd/rep-03=complete, eve_jump_planner/baseline/rep-01=complete, eve_jump_planner/baseline/rep-02=complete, eve_jump_planner/baseline/rep-03=complete, file_query_tool/atdd/rep-01=complete, file_query_tool/atdd/rep-02=complete, file_query_tool/atdd/rep-03=complete, file_query_tool/baseline/rep-01=complete, file_query_tool/baseline/rep-02=complete, file_query_tool/baseline/rep-03=complete

## Primary result (B − A, `mean_qa_rounds`)
- Δ_global = **0.067** over 5 problem(s) with both arms; 95% problem-bootstrap CI: [-0.071, 0.276].
- No statistical significance claim is made; a non-significant difference does not show equivalence.

| problem | Δ `mean_qa_rounds` |
|---|---|
| datagate | 0.048 |
| env_manager | -0.067 |
| etl_pipeline | 0.000 |
| eve_jump_planner | -0.111 |
| file_query_tool | 0.467 |

## Trajectories

| problem | arm | rep | strict ITT | all strict | earlier-test failures | breakages | est. API-equiv. USD | turns | mean erosion | mean verbosity | RED valid | GREEN | violations | weakened |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| datagate | atdd | 1 | 100.0% | yes | 0 | 0 | 15.398 | 267 | 0.505 | 0.183 | 85.7% | 100.0% | 0 | 0 |
| datagate | atdd | 2 | 100.0% | yes | 0 | 0 | 16.798 | 286 | 0.539 | 0.293 | 85.7% | 100.0% | 0 | 0 |
| datagate | atdd | 3 | 100.0% | yes | 0 | 0 | 18.587 | 288 | 0.382 | 0.247 | 85.7% | 100.0% | 0 | 0 |
| datagate | baseline | 1 | 100.0% | yes | 0 | 0 | 4.228 | 114 | 0.625 | 0.244 | — | — | — | — |
| datagate | baseline | 2 | 100.0% | yes | 0 | 0 | 4.884 | 141 | 0.702 | 0.260 | — | — | — | — |
| datagate | baseline | 3 | 100.0% | yes | 0 | 0 | 3.808 | 112 | 0.611 | 0.243 | — | — | — | — |
| env_manager | atdd | 1 | 100.0% | yes | 0 | 0 | — | — | 0.799 | 0.387 | 100.0% | 100.0% | 0 | 0 |
| env_manager | atdd | 2 | 100.0% | yes | 0 | 0 | 10.399 | 128 | 0.756 | 0.424 | 100.0% | 100.0% | 0 | 0 |
| env_manager | atdd | 3 | 100.0% | yes | 0 | 0 | 8.851 | 102 | 0.797 | 0.382 | 100.0% | 100.0% | 0 | 0 |
| env_manager | baseline | 1 | 100.0% | yes | 0 | 0 | 3.378 | 76 | 0.861 | 0.434 | — | — | — | — |
| env_manager | baseline | 2 | 100.0% | yes | 0 | 0 | 3.275 | 84 | 0.798 | 0.345 | — | — | — | — |
| env_manager | baseline | 3 | 100.0% | yes | 0 | 0 | 2.863 | 86 | 0.794 | 0.454 | — | — | — | — |
| etl_pipeline | atdd | 1 | 100.0% | yes | 0 | 0 | 7.375 | 103 | 0.484 | 0.544 | 100.0% | 100.0% | 0 | 0 |
| etl_pipeline | atdd | 2 | 100.0% | yes | 0 | 0 | 7.150 | 100 | 0.439 | 0.462 | 100.0% | 100.0% | 0 | 0 |
| etl_pipeline | atdd | 3 | 100.0% | yes | 0 | 0 | 8.485 | 136 | 0.295 | 0.460 | 100.0% | 100.0% | 0 | 0 |
| etl_pipeline | baseline | 1 | 100.0% | yes | 0 | 0 | 2.403 | 54 | 0.730 | 0.434 | — | — | — | — |
| etl_pipeline | baseline | 2 | 100.0% | yes | 0 | 0 | 2.386 | 54 | 0.831 | 0.474 | — | — | — | — |
| etl_pipeline | baseline | 3 | 100.0% | yes | 0 | 0 | 2.592 | 61 | 0.710 | 0.408 | — | — | — | — |
| eve_jump_planner | atdd | 1 | 100.0% | yes | 0 | 0 | 9.995 | 137 | 0.653 | 0.165 | 100.0% | 100.0% | 0 | 1 |
| eve_jump_planner | atdd | 2 | 100.0% | yes | 0 | 0 | 9.656 | 167 | 0.597 | 0.155 | 100.0% | 100.0% | 0 | 1 |
| eve_jump_planner | atdd | 3 | 100.0% | yes | 0 | 0 | 8.852 | 145 | 0.503 | 0.226 | 100.0% | 100.0% | 0 | 0 |
| eve_jump_planner | baseline | 1 | 100.0% | yes | 0 | 0 | 4.839 | 110 | 0.664 | 0.127 | — | — | — | — |
| eve_jump_planner | baseline | 2 | 100.0% | yes | 0 | 0 | 4.085 | 107 | 0.802 | 0.198 | — | — | — | — |
| eve_jump_planner | baseline | 3 | 100.0% | yes | 0 | 0 | 4.290 | 103 | 0.747 | 0.124 | — | — | — | — |
| file_query_tool | atdd | 1 | 100.0% | yes | 0 | 0 | 10.067 | 163 | 0.774 | 0.454 | 100.0% | 100.0% | 0 | 0 |
| file_query_tool | atdd | 2 | 100.0% | yes | 0 | 0 | 10.543 | 164 | 0.780 | 0.458 | 100.0% | 100.0% | 0 | 0 |
| file_query_tool | atdd | 3 | 100.0% | yes | 0 | 0 | 11.929 | 190 | 0.768 | 0.336 | 100.0% | 100.0% | 0 | 0 |
| file_query_tool | baseline | 1 | 100.0% | yes | 0 | 0 | 5.902 | 131 | 0.829 | 0.292 | — | — | — | — |
| file_query_tool | baseline | 2 | 100.0% | yes | 0 | 0 | 5.732 | 88 | 0.868 | 0.307 | — | — | — | — |
| file_query_tool | baseline | 3 | 100.0% | yes | 0 | 0 | 6.076 | 61 | 0.839 | 0.263 | — | — | — | — |

## Checkpoints

| problem | arm | rep | cp | strict | isolated | core | earlier-test failures | breakages | agent status | RED | GREEN | tokens out | est. USD | erosion | verbosity |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| datagate | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | setup_error | green | 18240 | 1.917 | 0.180 | 0.161 |
| datagate | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23171 | 2.276 | 0.435 | 0.142 |
| datagate | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 14881 | 1.245 | 0.436 | 0.137 |
| datagate | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 50587 | 3.487 | 0.641 | 0.210 |
| datagate | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21936 | 1.978 | 0.645 | 0.233 |
| datagate | atdd | 1 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17217 | 2.244 | 0.601 | 0.198 |
| datagate | atdd | 1 | 7 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 26667 | 2.251 | 0.595 | 0.197 |
| datagate | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | setup_error | green | 25187 | 1.726 | 0.307 | 0.231 |
| datagate | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23421 | 2.203 | 0.435 | 0.330 |
| datagate | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18153 | 1.475 | 0.564 | 0.338 |
| datagate | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 57924 | 3.797 | 0.635 | 0.282 |
| datagate | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 26252 | 2.300 | 0.639 | 0.289 |
| datagate | atdd | 2 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17044 | 2.198 | 0.602 | 0.295 |
| datagate | atdd | 2 | 7 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27775 | 3.097 | 0.588 | 0.288 |
| datagate | atdd | 3 | 1 | yes | yes | yes | 0 | 0 | success | setup_error | green | 23677 | 1.690 | 0.000 | 0.237 |
| datagate | atdd | 3 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 31647 | 2.624 | 0.223 | 0.315 |
| datagate | atdd | 3 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16190 | 1.270 | 0.176 | 0.342 |
| datagate | atdd | 3 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 37087 | 4.102 | 0.589 | 0.206 |
| datagate | atdd | 3 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22134 | 2.012 | 0.596 | 0.206 |
| datagate | atdd | 3 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17257 | 3.731 | 0.555 | 0.215 |
| datagate | atdd | 3 | 7 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 31119 | 3.157 | 0.537 | 0.208 |
| datagate | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 15068 | 0.645 | 0.465 | 0.208 |
| datagate | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 9208 | 0.473 | 0.663 | 0.225 |
| datagate | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 5833 | 0.287 | 0.661 | 0.210 |
| datagate | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 18368 | 0.781 | 0.647 | 0.267 |
| datagate | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 8005 | 0.507 | 0.685 | 0.267 |
| datagate | baseline | 1 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 19422 | 0.790 | 0.614 | 0.267 |
| datagate | baseline | 1 | 7 | yes | yes | yes | 0 | 0 | success | — | — | 12768 | 0.745 | 0.642 | 0.261 |
| datagate | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 3584 | 0.674 | 0.480 | 0.185 |
| datagate | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 10987 | 0.559 | 0.624 | 0.231 |
| datagate | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 5681 | 0.311 | 0.671 | 0.215 |
| datagate | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 30794 | 1.251 | 0.787 | 0.315 |
| datagate | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 8965 | 0.531 | 0.793 | 0.311 |
| datagate | baseline | 2 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 26422 | 1.078 | 0.776 | 0.285 |
| datagate | baseline | 2 | 7 | yes | yes | yes | 0 | 0 | success | — | — | 7898 | 0.479 | 0.785 | 0.279 |
| datagate | baseline | 3 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 12038 | 0.521 | 0.414 | 0.232 |
| datagate | baseline | 3 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 9108 | 0.478 | 0.616 | 0.223 |
| datagate | baseline | 3 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 6311 | 0.299 | 0.590 | 0.208 |
| datagate | baseline | 3 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 14944 | 0.678 | 0.651 | 0.268 |
| datagate | baseline | 3 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 9683 | 0.540 | 0.670 | 0.263 |
| datagate | baseline | 3 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 84 | 0.737 | 0.675 | 0.259 |
| datagate | baseline | 3 | 7 | yes | yes | yes | 0 | 0 | success | — | — | 8752 | 0.554 | 0.660 | 0.252 |
| env_manager | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 31850 | 3.313 | 0.817 | 0.329 |
| env_manager | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23609 | 2.108 | 0.799 | 0.359 |
| env_manager | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23949 | 2.219 | 0.801 | 0.418 |
| env_manager | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | — | — | 0.797 | 0.424 |
| env_manager | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | timeout | red_behavioral | green | — | — | 0.779 | 0.407 |
| env_manager | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 28263 | 2.102 | 0.697 | 0.365 |
| env_manager | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21953 | 1.629 | 0.751 | 0.367 |
| env_manager | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18385 | 1.642 | 0.783 | 0.418 |
| env_manager | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21990 | 1.962 | 0.787 | 0.523 |
| env_manager | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 36824 | 3.064 | 0.759 | 0.447 |
| env_manager | atdd | 3 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 26533 | 1.913 | 0.781 | 0.337 |
| env_manager | atdd | 3 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21417 | 1.591 | 0.768 | 0.342 |
| env_manager | atdd | 3 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18360 | 1.381 | 0.756 | 0.424 |
| env_manager | atdd | 3 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16451 | 1.358 | 0.858 | 0.397 |
| env_manager | atdd | 3 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 31714 | 2.608 | 0.824 | 0.408 |
| env_manager | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 11554 | 0.523 | 0.905 | 0.416 |
| env_manager | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 10494 | 0.462 | 0.857 | 0.397 |
| env_manager | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 10994 | 0.490 | 0.865 | 0.460 |
| env_manager | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 14474 | 0.709 | 0.848 | 0.429 |
| env_manager | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 17591 | 1.194 | 0.833 | 0.470 |
| env_manager | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 11607 | 0.527 | 0.760 | 0.309 |
| env_manager | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 11130 | 0.586 | 0.820 | 0.318 |
| env_manager | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 9548 | 0.436 | 0.814 | 0.388 |
| env_manager | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 10985 | 0.578 | 0.804 | 0.360 |
| env_manager | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 23838 | 1.147 | 0.789 | 0.353 |
| env_manager | baseline | 3 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 11243 | 0.491 | 0.739 | 0.445 |
| env_manager | baseline | 3 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 10915 | 0.433 | 0.799 | 0.428 |
| env_manager | baseline | 3 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 10239 | 0.443 | 0.803 | 0.460 |
| env_manager | baseline | 3 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 12785 | 0.552 | 0.827 | 0.430 |
| env_manager | baseline | 3 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 20198 | 0.945 | 0.800 | 0.508 |
| etl_pipeline | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19822 | 1.383 | 0.217 | 0.507 |
| etl_pipeline | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22149 | 1.454 | 0.461 | 0.493 |
| etl_pipeline | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 20894 | 1.835 | 0.580 | 0.555 |
| etl_pipeline | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17302 | 1.361 | 0.580 | 0.556 |
| etl_pipeline | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17524 | 1.342 | 0.583 | 0.607 |
| etl_pipeline | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19301 | 1.341 | 0.241 | 0.489 |
| etl_pipeline | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22747 | 1.492 | 0.466 | 0.391 |
| etl_pipeline | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19887 | 1.688 | 0.505 | 0.440 |
| etl_pipeline | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16473 | 1.301 | 0.496 | 0.471 |
| etl_pipeline | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 15868 | 1.328 | 0.487 | 0.519 |
| etl_pipeline | atdd | 3 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22939 | 1.645 | 0.229 | 0.482 |
| etl_pipeline | atdd | 3 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 24998 | 1.654 | 0.193 | 0.378 |
| etl_pipeline | atdd | 3 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23880 | 2.203 | 0.294 | 0.425 |
| etl_pipeline | atdd | 3 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16751 | 1.339 | 0.390 | 0.467 |
| etl_pipeline | atdd | 3 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 20265 | 1.644 | 0.368 | 0.550 |
| etl_pipeline | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 11047 | 0.459 | 0.672 | 0.407 |
| etl_pipeline | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 13129 | 0.531 | 0.718 | 0.359 |
| etl_pipeline | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 9976 | 0.543 | 0.764 | 0.435 |
| etl_pipeline | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 9944 | 0.463 | 0.743 | 0.471 |
| etl_pipeline | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 7838 | 0.408 | 0.753 | 0.497 |
| etl_pipeline | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 9635 | 0.447 | 0.838 | 0.556 |
| etl_pipeline | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 13248 | 0.476 | 0.856 | 0.391 |
| etl_pipeline | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 10859 | 0.552 | 0.806 | 0.447 |
| etl_pipeline | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 9033 | 0.438 | 0.833 | 0.474 |
| etl_pipeline | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 9646 | 0.472 | 0.821 | 0.502 |
| etl_pipeline | baseline | 3 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 9839 | 0.426 | 0.730 | 0.383 |
| etl_pipeline | baseline | 3 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 18476 | 0.674 | 0.669 | 0.331 |
| etl_pipeline | baseline | 3 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 10646 | 0.554 | 0.703 | 0.396 |
| etl_pipeline | baseline | 3 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 9179 | 0.444 | 0.718 | 0.441 |
| etl_pipeline | baseline | 3 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 10113 | 0.493 | 0.732 | 0.489 |
| eve_jump_planner | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 42293 | 3.071 | 0.552 | 0.131 |
| eve_jump_planner | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27958 | 2.414 | 0.604 | 0.137 |
| eve_jump_planner | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 51091 | 4.509 | 0.804 | 0.228 |
| eve_jump_planner | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 44711 | 3.038 | 0.498 | 0.142 |
| eve_jump_planner | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 28489 | 2.388 | 0.655 | 0.144 |
| eve_jump_planner | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 56895 | 4.230 | 0.638 | 0.180 |
| eve_jump_planner | atdd | 3 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 41706 | 2.904 | 0.463 | 0.237 |
| eve_jump_planner | atdd | 3 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27701 | 2.319 | 0.474 | 0.220 |
| eve_jump_planner | atdd | 3 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 44324 | 3.630 | 0.573 | 0.222 |
| eve_jump_planner | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 34039 | 1.407 | 0.587 | 0.116 |
| eve_jump_planner | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 8670 | 0.466 | 0.623 | 0.100 |
| eve_jump_planner | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 66690 | 2.966 | 0.782 | 0.164 |
| eve_jump_planner | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 42947 | 1.743 | 0.767 | 0.202 |
| eve_jump_planner | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 11915 | 0.549 | 0.815 | 0.172 |
| eve_jump_planner | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 35786 | 1.793 | 0.825 | 0.221 |
| eve_jump_planner | baseline | 3 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 33983 | 1.448 | 0.687 | 0.134 |
| eve_jump_planner | baseline | 3 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 9107 | 0.459 | 0.739 | 0.112 |
| eve_jump_planner | baseline | 3 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 48627 | 2.383 | 0.816 | 0.125 |
| file_query_tool | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 32683 | 1.904 | 0.809 | 0.449 |
| file_query_tool | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22450 | 1.807 | 0.766 | 0.459 |
| file_query_tool | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19030 | 1.678 | 0.751 | 0.452 |
| file_query_tool | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 26533 | 1.661 | 0.770 | 0.452 |
| file_query_tool | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 49567 | 3.017 | 0.774 | 0.458 |
| file_query_tool | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 35870 | 2.140 | 0.805 | 0.497 |
| file_query_tool | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22295 | 1.803 | 0.756 | 0.460 |
| file_query_tool | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16833 | 1.635 | 0.752 | 0.447 |
| file_query_tool | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 29272 | 1.832 | 0.795 | 0.441 |
| file_query_tool | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 52551 | 3.134 | 0.789 | 0.444 |
| file_query_tool | atdd | 3 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 37383 | 2.249 | 0.774 | 0.301 |
| file_query_tool | atdd | 3 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 24427 | 1.940 | 0.751 | 0.340 |
| file_query_tool | atdd | 3 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22349 | 2.061 | 0.745 | 0.338 |
| file_query_tool | atdd | 3 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 34976 | 2.075 | 0.773 | 0.330 |
| file_query_tool | atdd | 3 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 59757 | 3.604 | 0.796 | 0.370 |
| file_query_tool | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 27701 | 0.876 | 0.843 | 0.299 |
| file_query_tool | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 14350 | 0.747 | 0.826 | 0.300 |
| file_query_tool | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 6768 | 0.331 | 0.813 | 0.293 |
| file_query_tool | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 29953 | 1.297 | 0.821 | 0.278 |
| file_query_tool | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 61633 | 2.651 | 0.844 | 0.289 |
| file_query_tool | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 25395 | 0.780 | 0.863 | 0.295 |
| file_query_tool | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 4206 | 0.791 | 0.860 | 0.310 |
| file_query_tool | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 7957 | 0.380 | 0.874 | 0.313 |
| file_query_tool | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 25603 | 1.048 | 0.891 | 0.321 |
| file_query_tool | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 69330 | 2.733 | 0.853 | 0.296 |
| file_query_tool | baseline | 3 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 27491 | 0.861 | 0.838 | 0.255 |
| file_query_tool | baseline | 3 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 703 | 1.835 | 0.836 | 0.263 |
| file_query_tool | baseline | 3 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 7717 | 0.406 | 0.843 | 0.272 |
| file_query_tool | baseline | 3 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 23085 | 1.002 | 0.840 | 0.267 |
| file_query_tool | baseline | 3 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 47608 | 1.971 | 0.838 | 0.260 |

## Secondary comparisons (B − A, per-problem means)

| metric | Δ_global | 95% CI |
|---|---|---|
| strict_rate_itt | 0.000 | [0.000, 0.000] |
| strict_vs_reference_itt | 0.000 | [0.000, 0.000] |
| strict_rate_evaluated | 0.000 | [0.000, 0.000] |
| isolated_rate_itt | 0.000 | [0.000, 0.000] |
| core_rate_itt | 0.000 | [0.000, 0.000] |
| regression_failures | 0.000 | [0.000, 0.000] |
| regression_breakages | 0.000 | [0.000, 0.000] |
| estimated_api_equivalent_usd | 6.865 | [5.058, 9.852] |
| output_tokens | 52463.667 | [33106.400, 78843.000] |
| total_turns | 73.933 | [41.733, 117.200] |
| wall_seconds | 1910.209 | [450.035, 3941.034] |
| cost_slope_per_checkpoint | -0.007 | [-0.118, 0.105] |
| mean_erosion | -0.156 | [-0.256, -0.069] |
| mean_verbosity | 0.038 | [-0.002, 0.085] |
| final_erosion | -0.125 | [-0.210, -0.051] |
| final_verbosity | 0.038 | [-0.014, 0.093] |
| qa_acceptance_rate_itt | 0.000 | [0.000, 0.000] |
| first_pass_strict_rate_itt | -0.090 | [-0.280, 0.030] |
| mean_cost_per_checkpoint | 1.406 | [1.112, 1.700] |
| turns_slope_per_checkpoint | -2.140 | [-3.440, -0.720] |
| qa_agent_cost_usd | 0.077 | [0.004, 0.192] |

## Notes
- `est. API-equiv. USD` is the CLI's client-side estimate at API list prices — **not** the subscription bill; incremental subscription cost is not observable.
- Erosion/verbosity: `scb-check` 0.1.3 on production code only (test files removed by the same rule for both arms).
- RED/GREEN measure workflow adherence on the agent's own tests, not correctness.
- `earlier-test failures` (upstream `regression_failures`): failing hidden tests from earlier checkpoints, so one miss is counted again at every later checkpoint. `breakages`: earlier hidden tests that passed at the previous checkpoint and fail now (something that worked was broken).
- Threats to validity and limits: see docs/protocol.md and docs/security.md.
