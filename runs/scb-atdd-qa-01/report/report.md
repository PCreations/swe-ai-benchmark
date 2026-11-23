# scb-atdd report — `scb-atdd-qa-01`

## Method
- Protocol 0.5.0, model `claude-opus-5-5`, CLI 2.1.317, effort medium, subscription-only `claude -p`.
- Runner `af5a9cbc3116`, problems `9cd9ca3a51c3`, prompt set `1fcf0411b271`, config `a2d9c1e0b855`.
- Unit = trajectory (problem, arm, repetition). Primary outcome (preregistered): `cost_slope_per_checkpoint`. Rates are over **planned** checkpoints (censored/unreached = not passed).


### Account changes (recorded)
- 2026-11-22T17:47: `bfc633837d4a9b10` → `42a42668f28ab026` after 2764 calls (max); reason: limite d'usage atteinte sur le premier compte
- Same model and CLI before and after; each checkpoint lists the fingerprints of its calls (`account_fingerprints`).

## Flow
- Trajectories: 140; evaluated checkpoints: 752; censored or unreached checkpoints: {'atdd': 0, 'baseline': 0}.
- Trajectory status: cfgpipe/atdd/rep-01=complete, cfgpipe/atdd/rep-02=complete, cfgpipe/baseline/rep-01=complete, cfgpipe/baseline/rep-02=complete, circuit_eval/atdd/rep-01=complete, circuit_eval/atdd/rep-02=complete, circuit_eval/baseline/rep-01=complete, circuit_eval/baseline/rep-02=complete, code_search/atdd/rep-01=complete, code_search/atdd/rep-02=complete, code_search/baseline/rep-01=complete, code_search/baseline/rep-02=complete, dag_execution/atdd/rep-01=complete, dag_execution/atdd/rep-02=complete, dag_execution/baseline/rep-01=complete, dag_execution/baseline/rep-02=complete, database_migration/atdd/rep-01=complete, database_migration/atdd/rep-02=complete, database_migration/baseline/rep-01=complete, database_migration/baseline/rep-02=complete, datagate/atdd/rep-01=complete, datagate/atdd/rep-02=complete, datagate/baseline/rep-01=complete, datagate/baseline/rep-02=complete, dynamic_buffer/atdd/rep-01=complete, dynamic_buffer/atdd/rep-02=complete, dynamic_buffer/baseline/rep-01=complete, dynamic_buffer/baseline/rep-02=complete, dynamic_config_service_api/atdd/rep-01=complete, dynamic_config_service_api/atdd/rep-02=complete, dynamic_config_service_api/baseline/rep-01=complete, dynamic_config_service_api/baseline/rep-02=complete, env_manager/atdd/rep-01=complete, env_manager/atdd/rep-02=complete, env_manager/baseline/rep-01=complete, env_manager/baseline/rep-02=complete, etl_pipeline/atdd/rep-01=complete, etl_pipeline/atdd/rep-02=complete, etl_pipeline/baseline/rep-01=complete, etl_pipeline/baseline/rep-02=complete, eve_industry/atdd/rep-01=complete, eve_industry/atdd/rep-02=complete, eve_industry/baseline/rep-01=complete, eve_industry/baseline/rep-02=complete, eve_jump_planner/atdd/rep-01=complete, eve_jump_planner/atdd/rep-02=complete, eve_jump_planner/baseline/rep-01=complete, eve_jump_planner/baseline/rep-02=complete, eve_market_tools/atdd/rep-01=complete, eve_market_tools/atdd/rep-02=complete, eve_market_tools/baseline/rep-01=complete, eve_market_tools/baseline/rep-02=complete, eve_route_planner/atdd/rep-01=complete, eve_route_planner/atdd/rep-02=complete, eve_route_planner/baseline/rep-01=complete, eve_route_planner/baseline/rep-02=complete, execution_server/atdd/rep-01=complete, execution_server/atdd/rep-02=complete, execution_server/baseline/rep-01=complete, execution_server/baseline/rep-02=complete, file_backup/atdd/rep-01=complete, file_backup/atdd/rep-02=complete, file_backup/baseline/rep-01=complete, file_backup/baseline/rep-02=complete, file_merger/atdd/rep-01=complete, file_merger/atdd/rep-02=complete, file_merger/baseline/rep-01=complete, file_merger/baseline/rep-02=complete, file_query_tool/atdd/rep-01=complete, file_query_tool/atdd/rep-02=complete, file_query_tool/baseline/rep-01=complete, file_query_tool/baseline/rep-02=complete, forge/atdd/rep-01=complete, forge/atdd/rep-02=complete, forge/baseline/rep-01=complete, forge/baseline/rep-02=complete, l2m/atdd/rep-01=complete, l2m/atdd/rep-02=complete, l2m/baseline/rep-01=complete, l2m/baseline/rep-02=complete, layered_config_synthesizer/atdd/rep-01=complete, layered_config_synthesizer/atdd/rep-02=complete, layered_config_synthesizer/baseline/rep-01=complete, layered_config_synthesizer/baseline/rep-02=complete, log_query/atdd/rep-01=complete, log_query/atdd/rep-02=complete, log_query/baseline/rep-01=complete, log_query/baseline/rep-02=complete, meshctl/atdd/rep-01=complete, meshctl/atdd/rep-02=complete, meshctl/baseline/rep-01=complete, meshctl/baseline/rep-02=complete, metric_transform_lang/atdd/rep-01=complete, metric_transform_lang/atdd/rep-02=complete, metric_transform_lang/baseline/rep-01=complete, metric_transform_lang/baseline/rep-02=complete, migrate_configs/atdd/rep-01=complete, migrate_configs/atdd/rep-02=complete, migrate_configs/baseline/rep-01=complete, migrate_configs/baseline/rep-02=complete, mocked_http/atdd/rep-01=complete, mocked_http/atdd/rep-02=complete, mocked_http/baseline/rep-01=complete, mocked_http/baseline/rep-02=complete, mvvault/atdd/rep-01=complete, mvvault/atdd/rep-02=complete, mvvault/baseline/rep-01=complete, mvvault/baseline/rep-02=complete, pwd_manager/atdd/rep-01=complete, pwd_manager/atdd/rep-02=complete, pwd_manager/baseline/rep-01=complete, pwd_manager/baseline/rep-02=complete, recli/atdd/rep-01=complete, recli/atdd/rep-02=complete, recli/baseline/rep-01=complete, recli/baseline/rep-02=complete, rejector/atdd/rep-01=complete, rejector/atdd/rep-02=complete, rejector/baseline/rep-01=complete, rejector/baseline/rep-02=complete, sheeteval/atdd/rep-01=complete, sheeteval/atdd/rep-02=complete, sheeteval/baseline/rep-01=complete, sheeteval/baseline/rep-02=complete, sith/atdd/rep-01=complete, sith/atdd/rep-02=complete, sith/baseline/rep-01=complete, sith/baseline/rep-02=complete, textdrop/atdd/rep-01=complete, textdrop/atdd/rep-02=complete, textdrop/baseline/rep-01=complete, textdrop/baseline/rep-02=complete, trajectory_api/atdd/rep-01=complete, trajectory_api/atdd/rep-02=complete, trajectory_api/baseline/rep-01=complete, trajectory_api/baseline/rep-02=complete, xjq/atdd/rep-01=complete, xjq/atdd/rep-02=complete, xjq/baseline/rep-01=complete, xjq/baseline/rep-02=complete

## Primary result (B − A, `cost_slope_per_checkpoint`)
- Δ_global = **0.599** over 35 problem(s) with both arms; 95% problem-bootstrap CI: [0.268, 1.129].
- No statistical significance claim is made; a non-significant difference does not show equivalence.

| problem | Δ `cost_slope_per_checkpoint` |
|---|---|
| cfgpipe | 0.267 |
| circuit_eval | 0.086 |
| code_search | 0.821 |
| dag_execution | 0.479 |
| database_migration | 0.669 |
| datagate | 1.111 |
| dynamic_buffer | 0.146 |
| dynamic_config_service_api | 0.633 |
| env_manager | 0.226 |
| etl_pipeline | -0.210 |
| eve_industry | 1.119 |
| eve_jump_planner | 8.054 |
| eve_market_tools | 0.804 |
| eve_route_planner | 1.880 |
| execution_server | 0.245 |
| file_backup | -0.430 |
| file_merger | 0.472 |
| file_query_tool | -0.211 |
| forge | 0.235 |
| l2m | 0.175 |
| layered_config_synthesizer | 0.156 |
| log_query | 0.002 |
| meshctl | -0.019 |
| metric_transform_lang | 0.503 |
| migrate_configs | 0.270 |
| mocked_http | -0.285 |
| mvvault | -0.016 |
| pwd_manager | 0.528 |
| recli | 0.265 |
| rejector | 0.250 |
| sheeteval | 0.468 |
| sith | 0.448 |
| textdrop | 0.863 |
| trajectory_api | 0.904 |
| xjq | 0.051 |

## Trajectories

| problem | arm | rep | strict ITT | all strict | earlier-test failures | breakages | est. API-equiv. USD | turns | mean erosion | mean verbosity | RED valid | GREEN | violations | weakened |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| cfgpipe | atdd | 1 | 100.0% | yes | 0 | 0 | 12.397 | 153 | 0.345 | 0.409 | 100.0% | 100.0% | 0 | 2 |
| cfgpipe | atdd | 2 | 100.0% | yes | 0 | 0 | 15.146 | 238 | 0.309 | 0.453 | 100.0% | 100.0% | 0 | 2 |
| cfgpipe | baseline | 1 | 100.0% | yes | 0 | 0 | 3.024 | 100 | 0.400 | 0.382 | — | — | — | — |
| cfgpipe | baseline | 2 | 100.0% | yes | 0 | 0 | 3.225 | 90 | 0.517 | 0.320 | — | — | — | — |
| circuit_eval | atdd | 1 | 100.0% | yes | 0 | 0 | 15.170 | 181 | 0.824 | 0.404 | 100.0% | 100.0% | 0 | 1 |
| circuit_eval | atdd | 2 | 100.0% | yes | 0 | 0 | 14.514 | 191 | 0.806 | 0.496 | 100.0% | 100.0% | 0 | 1 |
| circuit_eval | baseline | 1 | 100.0% | yes | 0 | 0 | 7.254 | 131 | 0.839 | 0.239 | — | — | — | — |
| circuit_eval | baseline | 2 | 100.0% | yes | 0 | 0 | 6.961 | 136 | 0.793 | 0.278 | — | — | — | — |
| code_search | atdd | 1 | 40.0% | no | 3 | 0 | 25.080 | 373 | 0.700 | 0.356 | 100.0% | 100.0% | 0 | 0 |
| code_search | atdd | 2 | 40.0% | no | 7 | 0 | 25.210 | 353 | 0.615 | 0.328 | 100.0% | 100.0% | 0 | 0 |
| code_search | baseline | 1 | 40.0% | no | 8 | 1 | 14.221 | 406 | 0.868 | 0.563 | — | — | — | — |
| code_search | baseline | 2 | 40.0% | no | 7 | 0 | 12.959 | 326 | 0.780 | 0.526 | — | — | — | — |
| dag_execution | atdd | 1 | 100.0% | yes | 0 | 0 | 8.738 | 152 | 0.713 | 0.428 | 100.0% | 100.0% | 0 | 0 |
| dag_execution | atdd | 2 | 100.0% | yes | 0 | 0 | 10.350 | 191 | 0.741 | 0.474 | 100.0% | 100.0% | 0 | 0 |
| dag_execution | baseline | 1 | 100.0% | yes | 0 | 0 | 5.000 | 123 | 0.729 | 0.254 | — | — | — | — |
| dag_execution | baseline | 2 | 100.0% | yes | 0 | 0 | 4.655 | 101 | 0.809 | 0.305 | — | — | — | — |
| database_migration | atdd | 1 | 40.0% | no | 3 | 1 | 24.290 | 320 | 0.744 | 0.530 | 100.0% | 100.0% | 0 | 0 |
| database_migration | atdd | 2 | 40.0% | no | 3 | 1 | 23.207 | 313 | 0.635 | 0.506 | 100.0% | 100.0% | 0 | 0 |
| database_migration | baseline | 1 | 40.0% | no | 3 | 1 | 10.790 | 246 | 0.693 | 0.411 | — | — | — | — |
| database_migration | baseline | 2 | 40.0% | no | 3 | 1 | 11.750 | 288 | 0.724 | 0.381 | — | — | — | — |
| datagate | atdd | 1 | 57.1% | no | 11 | 1 | 31.395 | 503 | 0.397 | 0.245 | 100.0% | 100.0% | 0 | 0 |
| datagate | atdd | 2 | 57.1% | no | 11 | 1 | 26.849 | 488 | 0.483 | 0.340 | 100.0% | 100.0% | 0 | 0 |
| datagate | baseline | 1 | 100.0% | yes | 0 | 0 | 4.322 | 118 | 0.599 | 0.201 | — | — | — | — |
| datagate | baseline | 2 | 100.0% | yes | 0 | 0 | 4.065 | 103 | 0.456 | 0.233 | — | — | — | — |
| dynamic_buffer | atdd | 1 | 25.0% | no | 8 | 0 | 34.114 | 520 | 0.911 | 0.192 | 100.0% | 100.0% | 0 | 0 |
| dynamic_buffer | atdd | 2 | 25.0% | no | 6 | 2 | 30.663 | 453 | 0.823 | 0.322 | 100.0% | 100.0% | 0 | 0 |
| dynamic_buffer | baseline | 1 | 25.0% | no | 6 | 0 | 27.678 | 493 | 0.757 | 0.847 | — | — | — | — |
| dynamic_buffer | baseline | 2 | 25.0% | no | 6 | 0 | 28.097 | 478 | 0.870 | 0.200 | — | — | — | — |
| dynamic_config_service_api | atdd | 1 | 50.0% | no | 0 | 0 | 24.653 | 259 | 0.614 | 0.367 | 75.0% | 100.0% | 0 | 1 |
| dynamic_config_service_api | atdd | 2 | 50.0% | no | 0 | 0 | 24.971 | 301 | 0.484 | 0.353 | 75.0% | 100.0% | 0 | 1 |
| dynamic_config_service_api | baseline | 1 | 50.0% | no | 0 | 0 | 13.610 | 248 | 0.640 | 0.427 | — | — | — | — |
| dynamic_config_service_api | baseline | 2 | 50.0% | no | 0 | 0 | 12.336 | 203 | 0.701 | 0.413 | — | — | — | — |
| env_manager | atdd | 1 | 100.0% | yes | 0 | 0 | 11.850 | 174 | 0.733 | 0.311 | 100.0% | 100.0% | 0 | 0 |
| env_manager | atdd | 2 | 100.0% | yes | 0 | 0 | 11.890 | 152 | 0.751 | 0.456 | 100.0% | 100.0% | 0 | 0 |
| env_manager | baseline | 1 | 100.0% | yes | 0 | 0 | 3.165 | 88 | 0.804 | 0.405 | — | — | — | — |
| env_manager | baseline | 2 | 100.0% | yes | 0 | 0 | 2.597 | 67 | 0.877 | 0.416 | — | — | — | — |
| etl_pipeline | atdd | 1 | 100.0% | yes | 0 | 0 | 7.367 | 113 | 0.430 | 0.509 | 100.0% | 100.0% | 0 | 0 |
| etl_pipeline | atdd | 2 | 100.0% | yes | 0 | 0 | 8.288 | 147 | 0.614 | 0.450 | 100.0% | 100.0% | 0 | 0 |
| etl_pipeline | baseline | 1 | 100.0% | yes | 0 | 0 | 2.496 | 54 | 0.758 | 0.427 | — | — | — | — |
| etl_pipeline | baseline | 2 | 100.0% | yes | 0 | 0 | 2.799 | 81 | 0.688 | 0.415 | — | — | — | — |
| eve_industry | atdd | 1 | 66.7% | no | 1 | 0 | 28.262 | 330 | 0.538 | 0.182 | 100.0% | 100.0% | 0 | 0 |
| eve_industry | atdd | 2 | 66.7% | no | 0 | 0 | 24.284 | 290 | 0.550 | 0.306 | 100.0% | 100.0% | 0 | 0 |
| eve_industry | baseline | 1 | 66.7% | no | 3 | 1 | 12.500 | 205 | 0.657 | 0.353 | — | — | — | — |
| eve_industry | baseline | 2 | 66.7% | no | 3 | 1 | 10.486 | 217 | 0.816 | 0.223 | — | — | — | — |
| eve_jump_planner | atdd | 1 | 0.0% | no | 5 | 0 | 69.737 | 436 | 0.587 | 0.306 | 100.0% | 100.0% | 0 | 1 |
| eve_jump_planner | atdd | 2 | 0.0% | no | 21 | 0 | 27.862 | 343 | 0.634 | 0.363 | 100.0% | 100.0% | 0 | 0 |
| eve_jump_planner | baseline | 1 | 0.0% | no | 20 | 5 | 14.025 | 280 | 0.622 | 0.405 | — | — | — | — |
| eve_jump_planner | baseline | 2 | 0.0% | no | 25 | 9 | 10.559 | 238 | 0.792 | 0.217 | — | — | — | — |
| eve_market_tools | atdd | 1 | 25.0% | no | 16 | 0 | 31.407 | 316 | 0.806 | 0.436 | 75.0% | 100.0% | 0 | 0 |
| eve_market_tools | atdd | 2 | 25.0% | no | 20 | 0 | 32.729 | 376 | 0.675 | 0.343 | 75.0% | 100.0% | 0 | 0 |
| eve_market_tools | baseline | 1 | 25.0% | no | 8 | 0 | 14.315 | 214 | 0.799 | 0.397 | — | — | — | — |
| eve_market_tools | baseline | 2 | 25.0% | no | 21 | 0 | 13.701 | 229 | 0.750 | 0.375 | — | — | — | — |
| eve_route_planner | atdd | 1 | 33.3% | no | 4 | 0 | 18.036 | 235 | 0.692 | 0.210 | 100.0% | 100.0% | 0 | 0 |
| eve_route_planner | atdd | 2 | 33.3% | no | 2 | 0 | 18.954 | 263 | 0.743 | 0.274 | 100.0% | 100.0% | 0 | 0 |
| eve_route_planner | baseline | 1 | 33.3% | no | 3 | 0 | 11.018 | 183 | 0.853 | 0.234 | — | — | — | — |
| eve_route_planner | baseline | 2 | 33.3% | no | 3 | 0 | 8.121 | 129 | 0.836 | 0.181 | — | — | — | — |
| execution_server | atdd | 1 | 100.0% | yes | 0 | 0 | 10.923 | 188 | 0.641 | 0.352 | 83.3% | 100.0% | 0 | 0 |
| execution_server | atdd | 2 | 100.0% | yes | 0 | 0 | 10.290 | 142 | 0.654 | 0.425 | 83.3% | 100.0% | 0 | 0 |
| execution_server | baseline | 1 | 100.0% | yes | 0 | 0 | 2.786 | 77 | 0.524 | 0.404 | — | — | — | — |
| execution_server | baseline | 2 | 100.0% | yes | 0 | 0 | 2.819 | 82 | 0.588 | 0.442 | — | — | — | — |
| file_backup | atdd | 1 | 100.0% | yes | 0 | 0 | 13.732 | 166 | 0.728 | 0.213 | 100.0% | 100.0% | 0 | 0 |
| file_backup | atdd | 2 | 100.0% | yes | 0 | 0 | 15.459 | 246 | 0.752 | 0.113 | 100.0% | 100.0% | 0 | 0 |
| file_backup | baseline | 1 | 100.0% | yes | 0 | 0 | 2.777 | 58 | 0.695 | 0.374 | — | — | — | — |
| file_backup | baseline | 2 | 100.0% | yes | 0 | 0 | 2.454 | 60 | 0.723 | 0.295 | — | — | — | — |
| file_merger | atdd | 1 | 100.0% | yes | 0 | 0 | 11.524 | 157 | 0.664 | 0.329 | 100.0% | 100.0% | 0 | 0 |
| file_merger | atdd | 2 | 75.0% | no | 0 | 0 | 13.977 | 188 | 0.748 | 0.448 | 100.0% | 100.0% | 0 | 1 |
| file_merger | baseline | 1 | 100.0% | yes | 0 | 0 | 6.123 | 147 | 0.792 | 0.418 | — | — | — | — |
| file_merger | baseline | 2 | 100.0% | yes | 0 | 0 | 5.260 | 106 | 0.617 | 0.318 | — | — | — | — |
| file_query_tool | atdd | 1 | 100.0% | yes | 0 | 0 | 10.838 | 141 | 0.717 | 0.297 | 100.0% | 100.0% | 0 | 0 |
| file_query_tool | atdd | 2 | 100.0% | yes | 0 | 0 | 12.308 | 197 | 0.830 | 0.461 | 100.0% | 100.0% | 0 | 0 |
| file_query_tool | baseline | 1 | 100.0% | yes | 0 | 0 | 5.345 | 84 | 0.875 | 0.294 | — | — | — | — |
| file_query_tool | baseline | 2 | 100.0% | yes | 0 | 0 | 6.781 | 84 | 0.837 | 0.313 | — | — | — | — |
| forge | atdd | 1 | 62.5% | no | 1 | 0 | 22.732 | 284 | 0.723 | 0.401 | 100.0% | 100.0% | 0 | 0 |
| forge | atdd | 2 | 62.5% | no | 32 | 0 | 26.891 | 324 | 0.589 | 0.442 | 100.0% | 100.0% | 0 | 0 |
| forge | baseline | 1 | 62.5% | no | 32 | 0 | 17.050 | 214 | 0.607 | 0.475 | — | — | — | — |
| forge | baseline | 2 | 62.5% | no | 32 | 0 | 12.060 | 191 | 0.673 | 0.449 | — | — | — | — |
| l2m | atdd | 1 | 100.0% | yes | 0 | 0 | 8.917 | 126 | 0.287 | 0.087 | 100.0% | 100.0% | 0 | 0 |
| l2m | atdd | 2 | 100.0% | yes | 0 | 0 | 9.655 | 170 | 0.371 | 0.079 | 100.0% | 100.0% | 0 | 0 |
| l2m | baseline | 1 | 80.0% | no | 0 | 0 | 3.408 | 101 | 0.356 | 0.146 | — | — | — | — |
| l2m | baseline | 2 | 100.0% | yes | 0 | 0 | 3.155 | 79 | 0.344 | 0.074 | — | — | — | — |
| layered_config_synthesizer | atdd | 1 | 25.0% | no | 2 | 0 | 23.369 | 310 | 0.535 | 0.596 | 100.0% | 100.0% | 0 | 0 |
| layered_config_synthesizer | atdd | 2 | 25.0% | no | 3 | 1 | 25.096 | 390 | — | — | 100.0% | 100.0% | 0 | 1 |
| layered_config_synthesizer | baseline | 1 | 25.0% | no | 12 | 10 | 10.492 | 200 | 0.625 | 0.493 | — | — | — | — |
| layered_config_synthesizer | baseline | 2 | 25.0% | no | 5 | 2 | 7.366 | 144 | 0.696 | 0.351 | — | — | — | — |
| log_query | atdd | 1 | 100.0% | yes | 0 | 0 | 8.644 | 101 | 0.714 | 0.261 | 100.0% | 100.0% | 0 | 0 |
| log_query | atdd | 2 | 100.0% | yes | 0 | 0 | 9.705 | 107 | 0.684 | 0.396 | 100.0% | 100.0% | 0 | 1 |
| log_query | baseline | 1 | 100.0% | yes | 0 | 0 | 3.939 | 97 | 0.719 | 0.423 | — | — | — | — |
| log_query | baseline | 2 | 100.0% | yes | 0 | 0 | 5.395 | 97 | 0.696 | 0.206 | — | — | — | — |
| meshctl | atdd | 1 | 100.0% | yes | 0 | 0 | 22.561 | 358 | 0.647 | 0.303 | 100.0% | 100.0% | 0 | 0 |
| meshctl | atdd | 2 | 100.0% | yes | 0 | 0 | 21.262 | 345 | 0.726 | 0.309 | 100.0% | 100.0% | 0 | 0 |
| meshctl | baseline | 1 | 50.0% | no | 3 | 3 | 8.782 | 253 | 0.621 | 0.301 | — | — | — | — |
| meshctl | baseline | 2 | 50.0% | no | 3 | 3 | 8.786 | 253 | 0.744 | 0.542 | — | — | — | — |
| metric_transform_lang | atdd | 1 | 40.0% | no | 49 | 46 | 27.903 | 362 | 0.810 | 0.540 | 100.0% | 100.0% | 0 | 0 |
| metric_transform_lang | atdd | 2 | 40.0% | no | 50 | 47 | 28.238 | 502 | 0.864 | 0.577 | 80.0% | 100.0% | 0 | 0 |
| metric_transform_lang | baseline | 1 | 40.0% | no | 50 | 47 | 16.584 | 396 | 0.893 | 0.408 | — | — | — | — |
| metric_transform_lang | baseline | 2 | 40.0% | no | 50 | 47 | 17.999 | 428 | 0.875 | 0.369 | — | — | — | — |
| migrate_configs | atdd | 1 | 60.0% | no | 1 | 0 | 20.626 | 245 | 0.692 | 0.329 | 100.0% | 100.0% | 0 | 0 |
| migrate_configs | atdd | 2 | 80.0% | no | 0 | 0 | 18.977 | 285 | 0.598 | 0.301 | 100.0% | 100.0% | 0 | 0 |
| migrate_configs | baseline | 1 | 60.0% | no | 1 | 0 | 7.718 | 142 | 0.666 | 0.412 | — | — | — | — |
| migrate_configs | baseline | 2 | 60.0% | no | 1 | 0 | 8.109 | 163 | 0.640 | 0.359 | — | — | — | — |
| mocked_http | atdd | 1 | 0.0% | no | 28 | 0 | 73.351 | 885 | 0.674 | 0.273 | 87.5% | 100.0% | 0 | 0 |
| mocked_http | atdd | 2 | 0.0% | no | 50 | 1 | 71.517 | 1184 | 0.664 | 0.291 | 100.0% | 100.0% | 0 | 0 |
| mocked_http | baseline | 1 | 0.0% | no | 35 | 0 | 43.294 | 684 | 0.700 | 0.335 | — | — | — | — |
| mocked_http | baseline | 2 | 0.0% | no | 39 | 0 | 46.803 | 658 | 0.662 | 0.276 | — | — | — | — |
| mvvault | atdd | 1 | 100.0% | yes | 0 | 0 | 18.673 | 260 | 0.518 | 0.405 | 100.0% | 100.0% | 0 | 0 |
| mvvault | atdd | 2 | 100.0% | yes | 0 | 0 | 18.590 | 256 | 0.684 | 0.499 | 100.0% | 100.0% | 0 | 0 |
| mvvault | baseline | 1 | 100.0% | yes | 0 | 0 | 4.639 | 112 | 0.764 | 0.610 | — | — | — | — |
| mvvault | baseline | 2 | 100.0% | yes | 0 | 0 | 4.725 | 115 | 0.694 | 0.438 | — | — | — | — |
| pwd_manager | atdd | 1 | 0.0% | no | 47 | 4 | 49.226 | 626 | 0.418 | 0.152 | 100.0% | 100.0% | 0 | 0 |
| pwd_manager | atdd | 2 | 0.0% | no | 14 | 0 | 46.264 | 482 | 0.516 | 0.215 | 100.0% | 100.0% | 0 | 0 |
| pwd_manager | baseline | 1 | 0.0% | no | 20 | 4 | 14.776 | 302 | 0.386 | 0.179 | — | — | — | — |
| pwd_manager | baseline | 2 | 0.0% | no | 4 | 0 | 12.715 | 285 | 0.372 | 0.167 | — | — | — | — |
| recli | atdd | 1 | 25.0% | no | 29 | 0 | 44.341 | 614 | 0.560 | 0.242 | 100.0% | 100.0% | 0 | 0 |
| recli | atdd | 2 | 25.0% | no | 29 | 0 | 48.073 | 631 | 0.522 | 0.202 | 100.0% | 100.0% | 0 | 0 |
| recli | baseline | 1 | 25.0% | no | 28 | 3 | 30.421 | 682 | 0.604 | 0.226 | — | — | — | — |
| recli | baseline | 2 | 25.0% | no | 34 | 4 | 29.539 | 653 | 0.614 | 0.184 | — | — | — | — |
| rejector | atdd | 1 | 100.0% | yes | 0 | 0 | 18.434 | 314 | 0.757 | 0.413 | 100.0% | 80.0% | 0 | 0 |
| rejector | atdd | 2 | 100.0% | yes | 0 | 0 | 16.603 | 227 | 0.883 | 0.576 | 100.0% | 100.0% | 0 | 0 |
| rejector | baseline | 1 | 100.0% | yes | 0 | 0 | 6.751 | 149 | 0.853 | 0.582 | — | — | — | — |
| rejector | baseline | 2 | 100.0% | yes | 0 | 0 | 6.520 | 152 | 0.785 | 0.489 | — | — | — | — |
| sheeteval | atdd | 1 | 85.7% | no | 0 | 0 | 19.542 | 248 | 0.601 | 0.274 | 100.0% | 100.0% | 0 | 0 |
| sheeteval | atdd | 2 | 28.6% | no | 4 | 0 | 38.904 | 665 | 0.588 | 0.308 | 100.0% | 100.0% | 0 | 0 |
| sheeteval | baseline | 1 | 28.6% | no | 6 | 2 | 9.991 | 309 | 0.736 | 0.343 | — | — | — | — |
| sheeteval | baseline | 2 | 28.6% | no | 6 | 2 | 8.202 | 244 | 0.694 | 0.374 | — | — | — | — |
| sith | atdd | 1 | 16.7% | no | 10 | 1 | 44.746 | 838 | 0.823 | 0.344 | 100.0% | 100.0% | 0 | 0 |
| sith | atdd | 2 | 16.7% | no | 17 | 0 | 43.021 | 696 | 0.813 | 0.468 | 100.0% | 100.0% | 0 | 0 |
| sith | baseline | 1 | 16.7% | no | 10 | 1 | 30.613 | 774 | 0.856 | 0.331 | — | — | — | — |
| sith | baseline | 2 | 16.7% | no | 6 | 0 | 28.602 | 763 | 0.831 | 0.369 | — | — | — | — |
| textdrop | atdd | 1 | 83.3% | no | 0 | 0 | 22.508 | 364 | 0.445 | 0.168 | 100.0% | 100.0% | 0 | 0 |
| textdrop | atdd | 2 | 100.0% | yes | 0 | 0 | 16.398 | 232 | 0.544 | 0.185 | 100.0% | 100.0% | 0 | 0 |
| textdrop | baseline | 1 | 83.3% | no | 0 | 0 | 5.795 | 156 | 0.706 | 0.269 | — | — | — | — |
| textdrop | baseline | 2 | 83.3% | no | 0 | 0 | 7.208 | 135 | 0.638 | 0.287 | — | — | — | — |
| trajectory_api | atdd | 1 | 20.0% | no | 10 | 4 | 39.106 | 536 | 0.668 | 0.373 | 100.0% | 100.0% | 0 | 0 |
| trajectory_api | atdd | 2 | 20.0% | no | 5 | 1 | 39.678 | 449 | 0.685 | 0.401 | 100.0% | 100.0% | 0 | 0 |
| trajectory_api | baseline | 1 | 20.0% | no | 116 | 108 | 12.393 | 199 | 0.763 | 0.415 | — | — | — | — |
| trajectory_api | baseline | 2 | 20.0% | no | 48 | 32 | 12.566 | 182 | 0.701 | 0.388 | — | — | — | — |
| xjq | atdd | 1 | 100.0% | yes | 0 | 0 | 5.370 | 98 | 0.741 | 0.551 | 100.0% | 100.0% | 0 | 1 |
| xjq | atdd | 2 | 100.0% | yes | 0 | 0 | 4.442 | 75 | 0.744 | 0.503 | 100.0% | 100.0% | 0 | 1 |
| xjq | baseline | 1 | 100.0% | yes | 0 | 0 | 1.131 | 37 | 0.757 | 0.425 | — | — | — | — |
| xjq | baseline | 2 | 100.0% | yes | 0 | 0 | 1.183 | 39 | 0.693 | 0.158 | — | — | — | — |

## Checkpoints

| problem | arm | rep | cp | strict | isolated | core | earlier-test failures | breakages | agent status | RED | GREEN | tokens out | est. USD | erosion | verbosity |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| cfgpipe | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16550 | 1.238 | 0.278 | 0.406 |
| cfgpipe | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 20980 | 1.686 | 0.443 | 0.493 |
| cfgpipe | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19709 | 1.770 | 0.451 | 0.515 |
| cfgpipe | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 35559 | 2.039 | 0.268 | 0.327 |
| cfgpipe | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 28141 | 3.878 | 0.311 | 0.358 |
| cfgpipe | atdd | 1 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19109 | 1.786 | 0.319 | 0.358 |
| cfgpipe | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23996 | 1.833 | 0.000 | 0.450 |
| cfgpipe | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 29164 | 2.208 | 0.407 | 0.502 |
| cfgpipe | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 26093 | 2.360 | 0.441 | 0.500 |
| cfgpipe | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 39606 | 2.508 | 0.279 | 0.416 |
| cfgpipe | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 29383 | 2.825 | 0.369 | 0.446 |
| cfgpipe | atdd | 2 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 35805 | 3.412 | 0.355 | 0.405 |
| cfgpipe | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 8888 | 0.377 | 0.361 | 0.306 |
| cfgpipe | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 12800 | 0.579 | 0.458 | 0.447 |
| cfgpipe | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 9314 | 0.469 | 0.309 | 0.383 |
| cfgpipe | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 17466 | 0.755 | 0.452 | 0.402 |
| cfgpipe | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 8916 | 0.418 | 0.410 | 0.385 |
| cfgpipe | baseline | 1 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 8680 | 0.427 | 0.409 | 0.370 |
| cfgpipe | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 8600 | 0.399 | 0.557 | 0.404 |
| cfgpipe | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 12250 | 0.572 | 0.575 | 0.496 |
| cfgpipe | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 11396 | 0.527 | 0.458 | 0.348 |
| cfgpipe | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 18158 | 0.700 | 0.531 | 0.210 |
| cfgpipe | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 8175 | 0.412 | 0.495 | 0.233 |
| cfgpipe | baseline | 2 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 11521 | 0.614 | 0.488 | 0.227 |
| circuit_eval | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17428 | 0.935 | 0.784 | 0.168 |
| circuit_eval | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 12355 | 0.955 | 0.771 | 0.275 |
| circuit_eval | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 29994 | 2.222 | 0.833 | 0.405 |
| circuit_eval | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16493 | 1.206 | 0.833 | 0.469 |
| circuit_eval | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 30497 | 2.136 | 0.851 | 0.482 |
| circuit_eval | atdd | 1 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21143 | 1.521 | 0.832 | 0.467 |
| circuit_eval | atdd | 1 | 7 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 31338 | 2.149 | 0.853 | 0.518 |
| circuit_eval | atdd | 1 | 8 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 63803 | 4.045 | 0.838 | 0.453 |
| circuit_eval | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18417 | 0.988 | 0.705 | 0.512 |
| circuit_eval | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 13125 | 0.976 | 0.714 | 0.445 |
| circuit_eval | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27164 | 2.013 | 0.842 | 0.447 |
| circuit_eval | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19502 | 1.448 | 0.883 | 0.530 |
| circuit_eval | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22645 | 1.624 | 0.885 | 0.574 |
| circuit_eval | atdd | 2 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22776 | 1.573 | 0.819 | 0.528 |
| circuit_eval | atdd | 2 | 7 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 26007 | 1.760 | 0.797 | 0.492 |
| circuit_eval | atdd | 2 | 8 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 64052 | 4.131 | 0.805 | 0.443 |
| circuit_eval | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 10070 | 0.357 | 0.692 | 0.089 |
| circuit_eval | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 7509 | 0.346 | 0.763 | 0.152 |
| circuit_eval | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 16034 | 0.687 | 0.865 | 0.201 |
| circuit_eval | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 12022 | 0.573 | 0.897 | 0.269 |
| circuit_eval | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 17417 | 0.895 | 0.886 | 0.314 |
| circuit_eval | baseline | 1 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 9114 | 0.560 | 0.867 | 0.292 |
| circuit_eval | baseline | 1 | 7 | yes | yes | yes | 0 | 0 | success | — | — | 17377 | 0.883 | 0.877 | 0.291 |
| circuit_eval | baseline | 1 | 8 | yes | yes | yes | 0 | 0 | success | — | — | 70993 | 2.953 | 0.866 | 0.308 |
| circuit_eval | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 10571 | 0.392 | 0.708 | 0.183 |
| circuit_eval | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 9849 | 0.427 | 0.707 | 0.184 |
| circuit_eval | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 16760 | 0.689 | 0.819 | 0.230 |
| circuit_eval | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 12573 | 0.614 | 0.838 | 0.291 |
| circuit_eval | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 21349 | 0.995 | 0.854 | 0.358 |
| circuit_eval | baseline | 2 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 10342 | 0.614 | 0.809 | 0.333 |
| circuit_eval | baseline | 2 | 7 | yes | yes | yes | 0 | 0 | success | — | — | 18395 | 0.922 | 0.807 | 0.331 |
| circuit_eval | baseline | 2 | 8 | yes | yes | yes | 0 | 0 | success | — | — | 57171 | 2.309 | 0.805 | 0.315 |
| code_search | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18558 | 1.203 | 0.464 | 0.512 |
| code_search | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16585 | 1.323 | 0.464 | 0.500 |
| code_search | atdd | 1 | 3 | no | no | no | 0 | 0 | success | red_behavioral | green | 70214 | 5.172 | 0.894 | 0.289 |
| code_search | atdd | 1 | 4 | no | no | yes | 1 | 0 | success | red_behavioral | green | 125165 | 8.592 | 0.847 | 0.236 |
| code_search | atdd | 1 | 5 | no | yes | yes | 2 | 0 | success | red_behavioral | green | 108750 | 8.790 | 0.828 | 0.241 |
| code_search | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 14141 | 0.947 | 0.590 | 0.479 |
| code_search | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 10239 | 0.810 | 0.590 | 0.467 |
| code_search | atdd | 2 | 3 | no | no | no | 0 | 0 | success | red_behavioral | green | 102949 | 7.527 | 0.671 | 0.235 |
| code_search | atdd | 2 | 4 | no | no | no | 3 | 0 | success | red_behavioral | green | 79540 | 7.339 | 0.619 | 0.239 |
| code_search | atdd | 2 | 5 | no | no | yes | 4 | 0 | success | red_behavioral | green | 104262 | 8.587 | 0.605 | 0.221 |
| code_search | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 4040 | 0.169 | 0.904 | 0.847 |
| code_search | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 2273 | 0.138 | 0.904 | 0.792 |
| code_search | baseline | 1 | 3 | no | no | no | 0 | 0 | success | — | — | 83889 | 3.709 | 0.897 | 0.510 |
| code_search | baseline | 1 | 4 | no | no | no | 3 | 0 | success | — | — | 116275 | 5.153 | 0.828 | 0.374 |
| code_search | baseline | 1 | 5 | no | no | yes | 5 | 1 | success | — | — | 108532 | 5.052 | 0.808 | 0.291 |
| code_search | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 3847 | 0.161 | 0.635 | 0.727 |
| code_search | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 2715 | 0.160 | 0.635 | 0.707 |
| code_search | baseline | 2 | 3 | no | no | no | 0 | 0 | success | — | — | 88439 | 3.711 | 0.847 | 0.380 |
| code_search | baseline | 2 | 4 | no | no | no | 3 | 0 | success | — | — | 89392 | 4.316 | 0.882 | 0.448 |
| code_search | baseline | 2 | 5 | no | no | yes | 4 | 0 | success | — | — | 92724 | 4.611 | 0.901 | 0.366 |
| dag_execution | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 56381 | 3.038 | 0.709 | 0.407 |
| dag_execution | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 39476 | 3.064 | 0.721 | 0.440 |
| dag_execution | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 30700 | 2.636 | 0.708 | 0.436 |
| dag_execution | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 56099 | 3.076 | 0.749 | 0.494 |
| dag_execution | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 37204 | 2.764 | 0.734 | 0.470 |
| dag_execution | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 50540 | 4.510 | 0.739 | 0.460 |
| dag_execution | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 52901 | 1.932 | 0.727 | 0.232 |
| dag_execution | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 42572 | 1.775 | 0.730 | 0.259 |
| dag_execution | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 22090 | 1.293 | 0.730 | 0.272 |
| dag_execution | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 50563 | 1.793 | 0.810 | 0.304 |
| dag_execution | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 26488 | 1.316 | 0.808 | 0.303 |
| dag_execution | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 25912 | 1.547 | 0.810 | 0.307 |
| database_migration | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 24527 | 1.580 | 0.639 | 0.502 |
| database_migration | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 20941 | 2.077 | 0.712 | 0.468 |
| database_migration | atdd | 1 | 3 | no | yes | yes | 1 | 1 | success | red_behavioral | green | 75531 | 5.727 | 0.770 | 0.539 |
| database_migration | atdd | 1 | 4 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 94430 | 7.644 | 0.806 | 0.596 |
| database_migration | atdd | 1 | 5 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 86530 | 7.263 | 0.794 | 0.547 |
| database_migration | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27891 | 1.673 | 0.503 | 0.601 |
| database_migration | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 31647 | 3.041 | 0.510 | 0.522 |
| database_migration | atdd | 2 | 3 | no | yes | yes | 1 | 1 | success | red_behavioral | green | 61552 | 4.831 | 0.669 | 0.472 |
| database_migration | atdd | 2 | 4 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 78230 | 6.521 | 0.760 | 0.500 |
| database_migration | atdd | 2 | 5 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 77698 | 7.141 | 0.734 | 0.435 |
| database_migration | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 10015 | 0.376 | 0.658 | 0.456 |
| database_migration | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 16585 | 0.852 | 0.635 | 0.438 |
| database_migration | baseline | 1 | 3 | no | yes | yes | 1 | 1 | success | — | — | 49158 | 2.192 | 0.645 | 0.380 |
| database_migration | baseline | 1 | 4 | no | yes | yes | 1 | 0 | success | — | — | 85906 | 4.013 | 0.755 | 0.402 |
| database_migration | baseline | 1 | 5 | no | yes | yes | 1 | 0 | success | — | — | 69325 | 3.356 | 0.771 | 0.376 |
| database_migration | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 9224 | 0.353 | 0.692 | 0.465 |
| database_migration | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 21520 | 1.150 | 0.654 | 0.419 |
| database_migration | baseline | 2 | 3 | no | yes | yes | 1 | 1 | success | — | — | 57070 | 2.641 | 0.735 | 0.369 |
| database_migration | baseline | 2 | 4 | no | yes | yes | 1 | 0 | success | — | — | 98170 | 4.520 | 0.779 | 0.354 |
| database_migration | baseline | 2 | 5 | no | yes | yes | 1 | 0 | success | — | — | 63497 | 3.087 | 0.758 | 0.300 |
| datagate | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17350 | 1.967 | 0.000 | 0.176 |
| datagate | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 25908 | 2.818 | 0.225 | 0.290 |
| datagate | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 14851 | 1.067 | 0.189 | 0.313 |
| datagate | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 32432 | 4.252 | 0.595 | 0.241 |
| datagate | atdd | 1 | 5 | no | no | no | 0 | 0 | success | red_behavioral | green | 66570 | 6.574 | 0.611 | 0.246 |
| datagate | atdd | 1 | 6 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 79596 | 7.283 | 0.588 | 0.224 |
| datagate | atdd | 1 | 7 | no | yes | yes | 6 | 1 | success | red_behavioral | green | 75436 | 7.435 | 0.570 | 0.222 |
| datagate | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21090 | 1.445 | 0.314 | 0.285 |
| datagate | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22089 | 2.032 | 0.452 | 0.368 |
| datagate | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18734 | 1.590 | 0.466 | 0.370 |
| datagate | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 33288 | 2.555 | 0.576 | 0.358 |
| datagate | atdd | 2 | 5 | no | no | no | 0 | 0 | success | red_behavioral | green | 58265 | 4.977 | 0.550 | 0.348 |
| datagate | atdd | 2 | 6 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 68897 | 5.852 | 0.504 | 0.334 |
| datagate | atdd | 2 | 7 | no | yes | yes | 6 | 1 | success | red_behavioral | green | 64411 | 8.399 | 0.520 | 0.317 |
| datagate | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 15968 | 0.672 | 0.479 | 0.172 |
| datagate | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 7374 | 0.400 | 0.623 | 0.177 |
| datagate | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 5447 | 0.271 | 0.626 | 0.180 |
| datagate | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 19062 | 0.838 | 0.615 | 0.238 |
| datagate | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 24168 | 1.055 | 0.643 | 0.235 |
| datagate | baseline | 1 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 14076 | 0.627 | 0.592 | 0.203 |
| datagate | baseline | 1 | 7 | yes | yes | yes | 0 | 0 | success | — | — | 8188 | 0.459 | 0.616 | 0.202 |
| datagate | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 4209 | 0.665 | 0.183 | 0.197 |
| datagate | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 10514 | 0.530 | 0.424 | 0.193 |
| datagate | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 6263 | 0.309 | 0.406 | 0.190 |
| datagate | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 18062 | 0.802 | 0.534 | 0.250 |
| datagate | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 11717 | 0.661 | 0.582 | 0.251 |
| datagate | baseline | 2 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 14962 | 0.655 | 0.537 | 0.257 |
| datagate | baseline | 2 | 7 | yes | yes | yes | 0 | 0 | success | — | — | 7244 | 0.442 | 0.525 | 0.291 |
| dynamic_buffer | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 64346 | 3.698 | 0.922 | 0.158 |
| dynamic_buffer | atdd | 1 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 84153 | 5.848 | 0.907 | 0.205 |
| dynamic_buffer | atdd | 1 | 3 | no | no | yes | 2 | 0 | success | red_behavioral | green | 178040 | 12.004 | 0.897 | 0.190 |
| dynamic_buffer | atdd | 1 | 4 | no | no | yes | 6 | 0 | success | red_behavioral | green | 187613 | 12.564 | 0.918 | 0.216 |
| dynamic_buffer | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 71965 | 3.789 | 0.831 | 0.355 |
| dynamic_buffer | atdd | 2 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 109072 | 7.206 | 0.812 | 0.337 |
| dynamic_buffer | atdd | 2 | 3 | no | yes | yes | 2 | 0 | success | red_behavioral | green | 103940 | 6.159 | 0.814 | 0.318 |
| dynamic_buffer | atdd | 2 | 4 | no | no | yes | 4 | 2 | success | red_behavioral | green | 192489 | 13.508 | 0.834 | 0.280 |
| dynamic_buffer | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 81295 | 2.824 | 0.819 | 0.711 |
| dynamic_buffer | baseline | 1 | 2 | no | no | yes | 0 | 0 | success | — | — | 93464 | 4.475 | 0.745 | 0.863 |
| dynamic_buffer | baseline | 1 | 3 | no | no | yes | 2 | 0 | success | — | — | 222027 | 9.331 | 0.752 | 0.843 |
| dynamic_buffer | baseline | 1 | 4 | no | no | yes | 4 | 0 | success | — | — | 201749 | 11.049 | 0.712 | 0.970 |
| dynamic_buffer | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 98695 | 3.858 | 0.883 | 0.170 |
| dynamic_buffer | baseline | 2 | 2 | no | no | yes | 0 | 0 | success | — | — | 76639 | 4.106 | 0.857 | 0.196 |
| dynamic_buffer | baseline | 2 | 3 | no | no | yes | 2 | 0 | success | — | — | 187999 | 8.151 | 0.871 | 0.191 |
| dynamic_buffer | baseline | 2 | 4 | no | no | yes | 4 | 0 | success | — | — | 227733 | 11.981 | 0.870 | 0.241 |
| dynamic_config_service_api | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | setup_error | green | 43115 | 2.785 | 0.567 | 0.394 |
| dynamic_config_service_api | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 38592 | 2.846 | 0.592 | 0.367 |
| dynamic_config_service_api | atdd | 1 | 3 | no | no | no | 0 | 0 | success | red_behavioral | green | 109838 | 8.925 | 0.588 | 0.380 |
| dynamic_config_service_api | atdd | 1 | 4 | no | no | no | 0 | 0 | success | red_behavioral | green | 143584 | 10.096 | 0.707 | 0.326 |
| dynamic_config_service_api | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | setup_error | green | 26424 | 2.679 | 0.336 | 0.293 |
| dynamic_config_service_api | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 44028 | 2.790 | 0.411 | 0.381 |
| dynamic_config_service_api | atdd | 2 | 3 | no | no | no | 0 | 0 | success | red_behavioral | green | 116471 | 10.231 | 0.494 | 0.382 |
| dynamic_config_service_api | atdd | 2 | 4 | no | no | no | 0 | 0 | success | red_behavioral | green | 127740 | 9.271 | 0.696 | 0.356 |
| dynamic_config_service_api | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 22776 | 0.948 | 0.535 | 0.442 |
| dynamic_config_service_api | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 19815 | 0.804 | 0.657 | 0.474 |
| dynamic_config_service_api | baseline | 1 | 3 | no | no | no | 0 | 0 | success | — | — | 95626 | 4.535 | 0.645 | 0.409 |
| dynamic_config_service_api | baseline | 1 | 4 | no | no | no | 0 | 0 | success | — | — | 155692 | 7.324 | 0.722 | 0.381 |
| dynamic_config_service_api | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 4273 | 0.938 | 0.671 | 0.414 |
| dynamic_config_service_api | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 23769 | 0.966 | 0.691 | 0.436 |
| dynamic_config_service_api | baseline | 2 | 3 | no | no | no | 0 | 0 | success | — | — | 77132 | 3.905 | 0.690 | 0.411 |
| dynamic_config_service_api | baseline | 2 | 4 | no | no | no | 0 | 0 | success | — | — | 149610 | 6.527 | 0.752 | 0.391 |
| env_manager | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 41923 | 2.638 | 0.706 | 0.261 |
| env_manager | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22434 | 1.987 | 0.713 | 0.262 |
| env_manager | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21121 | 1.760 | 0.763 | 0.340 |
| env_manager | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 24275 | 2.150 | 0.763 | 0.347 |
| env_manager | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 42670 | 3.313 | 0.720 | 0.344 |
| env_manager | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 32348 | 2.324 | 0.664 | 0.396 |
| env_manager | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18920 | 1.542 | 0.752 | 0.405 |
| env_manager | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19923 | 1.658 | 0.776 | 0.489 |
| env_manager | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23060 | 2.002 | 0.794 | 0.488 |
| env_manager | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 50395 | 4.364 | 0.771 | 0.502 |
| env_manager | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 14325 | 0.614 | 0.812 | 0.409 |
| env_manager | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 8229 | 0.390 | 0.775 | 0.355 |
| env_manager | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 9546 | 0.456 | 0.827 | 0.416 |
| env_manager | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 9674 | 0.469 | 0.809 | 0.376 |
| env_manager | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 24203 | 1.236 | 0.798 | 0.471 |
| env_manager | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 12352 | 0.549 | 0.918 | 0.398 |
| env_manager | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 11106 | 0.482 | 0.881 | 0.381 |
| env_manager | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 9252 | 0.424 | 0.897 | 0.459 |
| env_manager | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 10040 | 0.490 | 0.887 | 0.436 |
| env_manager | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 14180 | 0.652 | 0.801 | 0.408 |
| etl_pipeline | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23416 | 1.865 | 0.387 | 0.590 |
| etl_pipeline | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19876 | 1.348 | 0.272 | 0.412 |
| etl_pipeline | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19337 | 1.686 | 0.441 | 0.463 |
| etl_pipeline | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16219 | 1.251 | 0.483 | 0.515 |
| etl_pipeline | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 15188 | 1.217 | 0.566 | 0.564 |
| etl_pipeline | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 29103 | 2.223 | 0.506 | 0.461 |
| etl_pipeline | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23554 | 1.623 | 0.585 | 0.384 |
| etl_pipeline | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21307 | 2.022 | 0.677 | 0.436 |
| etl_pipeline | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16266 | 1.278 | 0.709 | 0.470 |
| etl_pipeline | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 14343 | 1.142 | 0.591 | 0.496 |
| etl_pipeline | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 8660 | 0.318 | 0.737 | 0.382 |
| etl_pipeline | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 14322 | 0.578 | 0.774 | 0.354 |
| etl_pipeline | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 11438 | 0.589 | 0.758 | 0.423 |
| etl_pipeline | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 11758 | 0.524 | 0.745 | 0.459 |
| etl_pipeline | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 9390 | 0.487 | 0.777 | 0.514 |
| etl_pipeline | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 12544 | 0.601 | 0.732 | 0.333 |
| etl_pipeline | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 12390 | 0.483 | 0.595 | 0.362 |
| etl_pipeline | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 11062 | 0.574 | 0.682 | 0.442 |
| etl_pipeline | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 12038 | 0.579 | 0.717 | 0.457 |
| etl_pipeline | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 11640 | 0.561 | 0.712 | 0.481 |
| eve_industry | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16150 | 1.134 | 0.458 | 0.080 |
| eve_industry | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19463 | 1.445 | 0.645 | 0.168 |
| eve_industry | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 10286 | 0.945 | 0.582 | 0.178 |
| eve_industry | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 29116 | 2.428 | 0.533 | 0.220 |
| eve_industry | atdd | 1 | 5 | no | no | yes | 0 | 0 | success | red_behavioral | green | 127547 | 10.843 | 0.480 | 0.231 |
| eve_industry | atdd | 1 | 6 | no | no | yes | 1 | 0 | success | red_behavioral | green | 170986 | 11.467 | 0.530 | 0.217 |
| eve_industry | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17454 | 1.232 | 0.434 | 0.211 |
| eve_industry | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 24817 | 1.826 | 0.622 | 0.300 |
| eve_industry | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 15977 | 1.516 | 0.565 | 0.326 |
| eve_industry | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17744 | 1.258 | 0.612 | 0.341 |
| eve_industry | atdd | 2 | 5 | no | no | yes | 0 | 0 | success | red_behavioral | green | 115769 | 8.530 | 0.552 | 0.322 |
| eve_industry | atdd | 2 | 6 | no | no | yes | 0 | 0 | success | red_behavioral | green | 165147 | 9.922 | 0.512 | 0.337 |
| eve_industry | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 9765 | 0.370 | 0.292 | 0.205 |
| eve_industry | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 12513 | 0.577 | 0.709 | 0.310 |
| eve_industry | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 7257 | 0.433 | 0.659 | 0.335 |
| eve_industry | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 14878 | 0.701 | 0.726 | 0.301 |
| eve_industry | baseline | 1 | 5 | no | no | yes | 0 | 0 | success | — | — | 142937 | 5.771 | 0.757 | 0.477 |
| eve_industry | baseline | 1 | 6 | no | no | no | 3 | 1 | success | — | — | 115413 | 4.649 | 0.797 | 0.487 |
| eve_industry | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 11419 | 0.429 | 0.698 | 0.146 |
| eve_industry | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 10490 | 0.495 | 0.838 | 0.192 |
| eve_industry | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 7652 | 0.452 | 0.828 | 0.184 |
| eve_industry | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 13578 | 0.718 | 0.851 | 0.182 |
| eve_industry | baseline | 2 | 5 | no | no | yes | 0 | 0 | success | — | — | 116328 | 4.759 | 0.823 | 0.314 |
| eve_industry | baseline | 2 | 6 | no | no | no | 3 | 1 | success | — | — | 80335 | 3.633 | 0.855 | 0.319 |
| eve_jump_planner | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 120703 | 9.179 | 0.391 | 0.301 |
| eve_jump_planner | atdd | 1 | 2 | no | no | yes | 1 | 0 | success | red_behavioral | green | 159177 | 13.994 | 0.663 | 0.282 |
| eve_jump_planner | atdd | 1 | 3 | no | no | yes | 4 | 0 | success | red_behavioral | green | 218622 | 46.564 | 0.706 | 0.335 |
| eve_jump_planner | atdd | 2 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 108966 | 8.320 | 0.427 | 0.326 |
| eve_jump_planner | atdd | 2 | 2 | no | no | yes | 10 | 0 | success | red_behavioral | green | 119891 | 10.262 | 0.729 | 0.332 |
| eve_jump_planner | atdd | 2 | 3 | no | no | yes | 11 | 0 | success | red_behavioral | green | 108180 | 9.280 | 0.746 | 0.432 |
| eve_jump_planner | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 92777 | 3.558 | 0.498 | 0.374 |
| eve_jump_planner | baseline | 1 | 2 | no | no | yes | 7 | 1 | success | — | — | 88646 | 3.528 | 0.581 | 0.414 |
| eve_jump_planner | baseline | 1 | 3 | no | no | yes | 13 | 4 | success | — | — | 147778 | 6.939 | 0.788 | 0.428 |
| eve_jump_planner | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 51735 | 2.321 | 0.709 | 0.229 |
| eve_jump_planner | baseline | 2 | 2 | no | no | no | 10 | 8 | success | — | — | 73493 | 3.169 | 0.810 | 0.225 |
| eve_jump_planner | baseline | 2 | 3 | no | no | yes | 15 | 1 | success | — | — | 115596 | 5.069 | 0.857 | 0.198 |
| eve_market_tools | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | setup_error | green | 53196 | 3.766 | 0.750 | 0.291 |
| eve_market_tools | atdd | 1 | 2 | no | no | no | 0 | 0 | success | red_behavioral | green | 102112 | 8.649 | 0.768 | 0.492 |
| eve_market_tools | atdd | 1 | 3 | no | yes | yes | 12 | 0 | success | red_behavioral | green | 107081 | 8.379 | 0.856 | 0.481 |
| eve_market_tools | atdd | 1 | 4 | no | no | no | 4 | 0 | success | red_behavioral | green | 92779 | 10.613 | 0.849 | 0.479 |
| eve_market_tools | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | setup_error | green | 35429 | 3.677 | 0.421 | 0.195 |
| eve_market_tools | atdd | 2 | 2 | no | no | no | 0 | 0 | success | red_behavioral | green | 120063 | 9.550 | 0.656 | 0.379 |
| eve_market_tools | atdd | 2 | 3 | no | no | yes | 3 | 0 | success | red_behavioral | green | 110915 | 9.529 | 0.820 | 0.418 |
| eve_market_tools | atdd | 2 | 4 | no | no | no | 17 | 0 | success | red_behavioral | green | 108579 | 9.974 | 0.801 | 0.379 |
| eve_market_tools | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 17590 | 0.726 | 0.711 | 0.182 |
| eve_market_tools | baseline | 1 | 2 | no | no | no | 0 | 0 | success | — | — | 130360 | 5.384 | 0.762 | 0.424 |
| eve_market_tools | baseline | 1 | 3 | no | no | no | 4 | 0 | success | — | — | 43201 | 3.052 | 0.858 | 0.486 |
| eve_market_tools | baseline | 1 | 4 | no | no | no | 4 | 0 | success | — | — | 108538 | 5.153 | 0.867 | 0.497 |
| eve_market_tools | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 33578 | 1.506 | 0.594 | 0.213 |
| eve_market_tools | baseline | 2 | 2 | no | no | no | 0 | 0 | success | — | — | 64100 | 3.085 | 0.738 | 0.408 |
| eve_market_tools | baseline | 2 | 3 | no | no | no | 3 | 0 | success | — | — | 57193 | 3.813 | 0.846 | 0.496 |
| eve_market_tools | baseline | 2 | 4 | no | no | no | 18 | 0 | success | — | — | 109168 | 5.297 | 0.823 | 0.385 |
| eve_route_planner | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 20390 | 1.325 | 0.490 | 0.139 |
| eve_route_planner | atdd | 1 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 115371 | 8.394 | 0.793 | 0.229 |
| eve_route_planner | atdd | 1 | 3 | no | no | yes | 4 | 0 | success | red_behavioral | green | 105210 | 8.318 | 0.792 | 0.262 |
| eve_route_planner | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21364 | 1.662 | 0.652 | 0.160 |
| eve_route_planner | atdd | 2 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 90279 | 6.845 | 0.818 | 0.283 |
| eve_route_planner | atdd | 2 | 3 | no | no | yes | 2 | 0 | success | red_behavioral | green | 131511 | 10.447 | 0.758 | 0.379 |
| eve_route_planner | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 15761 | 0.568 | 0.796 | 0.233 |
| eve_route_planner | baseline | 1 | 2 | no | no | yes | 0 | 0 | success | — | — | 114268 | 5.095 | 0.881 | 0.221 |
| eve_route_planner | baseline | 1 | 3 | no | no | yes | 3 | 0 | success | — | — | 130345 | 5.354 | 0.881 | 0.248 |
| eve_route_planner | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 13998 | 0.506 | 0.869 | 0.094 |
| eve_route_planner | baseline | 2 | 2 | no | no | yes | 0 | 0 | success | — | — | 82512 | 3.637 | 0.850 | 0.203 |
| eve_route_planner | baseline | 2 | 3 | no | no | no | 3 | 0 | success | — | — | 98320 | 3.978 | 0.790 | 0.247 |
| execution_server | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | setup_error | green | 13502 | 1.551 | 0.564 | 0.371 |
| execution_server | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 10916 | 0.915 | 0.642 | 0.386 |
| execution_server | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22248 | 1.865 | 0.714 | 0.354 |
| execution_server | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 11513 | 1.532 | 0.704 | 0.349 |
| execution_server | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 12564 | 1.783 | 0.683 | 0.330 |
| execution_server | atdd | 1 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 40977 | 3.278 | 0.542 | 0.322 |
| execution_server | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | setup_error | green | 20030 | 1.445 | 0.709 | 0.551 |
| execution_server | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 8745 | 0.740 | 0.724 | 0.555 |
| execution_server | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17773 | 1.472 | 0.700 | 0.412 |
| execution_server | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18320 | 1.407 | 0.646 | 0.355 |
| execution_server | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 15266 | 2.262 | 0.622 | 0.326 |
| execution_server | atdd | 2 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 30489 | 2.965 | 0.523 | 0.351 |
| execution_server | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 9958 | 0.433 | 0.372 | 0.381 |
| execution_server | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 4162 | 0.237 | 0.490 | 0.433 |
| execution_server | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 5618 | 0.263 | 0.538 | 0.450 |
| execution_server | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 10629 | 0.482 | 0.587 | 0.415 |
| execution_server | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 7285 | 0.409 | 0.569 | 0.389 |
| execution_server | baseline | 1 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 12414 | 0.963 | 0.589 | 0.353 |
| execution_server | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 2296 | 0.491 | 0.635 | 0.526 |
| execution_server | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 3724 | 0.216 | 0.570 | 0.564 |
| execution_server | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 7230 | 0.335 | 0.561 | 0.461 |
| execution_server | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 12776 | 0.566 | 0.592 | 0.389 |
| execution_server | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 6535 | 0.361 | 0.574 | 0.358 |
| execution_server | baseline | 2 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 17317 | 0.849 | 0.596 | 0.353 |
| file_backup | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 56026 | 4.246 | 0.759 | 0.147 |
| file_backup | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 30422 | 2.725 | 0.726 | 0.129 |
| file_backup | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 35006 | 3.343 | 0.722 | 0.289 |
| file_backup | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 35921 | 3.419 | 0.703 | 0.286 |
| file_backup | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 59050 | 5.683 | 0.803 | 0.118 |
| file_backup | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 28290 | 2.485 | 0.748 | 0.114 |
| file_backup | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 46024 | 4.282 | 0.717 | 0.120 |
| file_backup | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 33591 | 3.010 | 0.738 | 0.100 |
| file_backup | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 14164 | 0.660 | 0.631 | 0.407 |
| file_backup | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 17708 | 0.816 | 0.708 | 0.384 |
| file_backup | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 7085 | 0.490 | 0.717 | 0.379 |
| file_backup | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 15053 | 0.811 | 0.725 | 0.329 |
| file_backup | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 13247 | 0.610 | 0.696 | 0.315 |
| file_backup | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 12091 | 0.638 | 0.730 | 0.304 |
| file_backup | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 7347 | 0.376 | 0.735 | 0.294 |
| file_backup | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 16221 | 0.830 | 0.730 | 0.269 |
| file_merger | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 26564 | 1.660 | 0.652 | 0.349 |
| file_merger | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 49481 | 3.020 | 0.600 | 0.314 |
| file_merger | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17175 | 1.345 | 0.665 | 0.296 |
| file_merger | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 74996 | 5.499 | 0.740 | 0.359 |
| file_merger | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 36014 | 2.338 | 0.681 | 0.422 |
| file_merger | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 47796 | 2.918 | 0.739 | 0.461 |
| file_merger | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21972 | 1.600 | 0.769 | 0.435 |
| file_merger | atdd | 2 | 4 | no | no | no | 0 | 0 | success | red_behavioral | green | 90007 | 7.120 | 0.802 | 0.474 |
| file_merger | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 17021 | 0.682 | 0.804 | 0.406 |
| file_merger | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 33241 | 1.328 | 0.725 | 0.393 |
| file_merger | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 10427 | 0.513 | 0.783 | 0.455 |
| file_merger | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 79510 | 3.600 | 0.854 | 0.419 |
| file_merger | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 18548 | 0.687 | 0.553 | 0.326 |
| file_merger | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 30110 | 1.278 | 0.580 | 0.297 |
| file_merger | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 10844 | 0.527 | 0.623 | 0.287 |
| file_merger | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 59635 | 2.768 | 0.711 | 0.363 |
| file_query_tool | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 33694 | 1.993 | 0.753 | 0.249 |
| file_query_tool | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21840 | 2.460 | 0.725 | 0.283 |
| file_query_tool | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16661 | 1.527 | 0.703 | 0.278 |
| file_query_tool | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 34219 | 2.015 | 0.694 | 0.302 |
| file_query_tool | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 48650 | 2.843 | 0.708 | 0.372 |
| file_query_tool | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 38351 | 2.429 | 0.890 | 0.510 |
| file_query_tool | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 38307 | 3.014 | 0.800 | 0.452 |
| file_query_tool | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 14447 | 1.148 | 0.803 | 0.440 |
| file_query_tool | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 39062 | 2.191 | 0.832 | 0.448 |
| file_query_tool | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 56900 | 3.525 | 0.824 | 0.456 |
| file_query_tool | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 26856 | 0.847 | 0.882 | 0.290 |
| file_query_tool | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 13777 | 0.778 | 0.866 | 0.297 |
| file_query_tool | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 5746 | 0.297 | 0.854 | 0.292 |
| file_query_tool | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 23506 | 1.036 | 0.895 | 0.304 |
| file_query_tool | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 56701 | 2.387 | 0.876 | 0.286 |
| file_query_tool | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 29811 | 0.945 | 0.841 | 0.302 |
| file_query_tool | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 10940 | 1.547 | 0.831 | 0.323 |
| file_query_tool | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 6003 | 0.279 | 0.820 | 0.315 |
| file_query_tool | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 24615 | 1.079 | 0.855 | 0.312 |
| file_query_tool | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 70341 | 2.931 | 0.837 | 0.315 |
| forge | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16318 | 1.270 | 0.691 | 0.255 |
| forge | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 10132 | 0.792 | 0.661 | 0.347 |
| forge | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16049 | 1.465 | 0.796 | 0.486 |
| forge | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 12243 | 1.029 | 0.766 | 0.466 |
| forge | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 9208 | 0.923 | 0.739 | 0.477 |
| forge | atdd | 1 | 6 | no | no | yes | 0 | 0 | success | red_behavioral | green | 46615 | 5.670 | 0.713 | 0.447 |
| forge | atdd | 1 | 7 | no | no | yes | 0 | 0 | success | red_behavioral | green | 73611 | 6.743 | 0.742 | 0.371 |
| forge | atdd | 1 | 8 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 48806 | 4.840 | 0.677 | 0.362 |
| forge | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23440 | 1.841 | 0.455 | 0.362 |
| forge | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 9267 | 0.755 | 0.492 | 0.412 |
| forge | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 13565 | 1.083 | 0.707 | 0.485 |
| forge | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 11446 | 0.887 | 0.631 | 0.472 |
| forge | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 9011 | 0.817 | 0.608 | 0.464 |
| forge | atdd | 2 | 6 | no | no | yes | 0 | 0 | success | red_behavioral | green | 57580 | 6.285 | 0.569 | 0.457 |
| forge | atdd | 2 | 7 | no | no | yes | 15 | 0 | success | red_behavioral | green | 79673 | 7.540 | 0.599 | 0.433 |
| forge | atdd | 2 | 8 | no | yes | yes | 17 | 0 | success | red_behavioral | green | 79835 | 7.681 | 0.652 | 0.450 |
| forge | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 8594 | 0.420 | 0.427 | 0.391 |
| forge | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 7374 | 0.319 | 0.466 | 0.453 |
| forge | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 5061 | 0.316 | 0.670 | 0.530 |
| forge | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 7763 | 0.373 | 0.692 | 0.543 |
| forge | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 8209 | 0.479 | 0.671 | 0.527 |
| forge | baseline | 1 | 6 | no | no | yes | 0 | 0 | success | — | — | 113847 | 4.371 | 0.619 | 0.485 |
| forge | baseline | 1 | 7 | no | no | yes | 15 | 0 | success | — | — | 144056 | 5.318 | 0.661 | 0.473 |
| forge | baseline | 1 | 8 | no | yes | yes | 17 | 0 | success | — | — | 140939 | 5.455 | 0.654 | 0.399 |
| forge | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 8751 | 0.427 | 0.607 | 0.371 |
| forge | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 7413 | 0.310 | 0.594 | 0.399 |
| forge | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 5214 | 0.341 | 0.718 | 0.491 |
| forge | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 6410 | 0.326 | 0.743 | 0.497 |
| forge | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 6843 | 0.427 | 0.717 | 0.495 |
| forge | baseline | 2 | 6 | no | no | yes | 0 | 0 | success | — | — | 87970 | 3.429 | 0.664 | 0.469 |
| forge | baseline | 2 | 7 | no | no | yes | 15 | 0 | success | — | — | 79341 | 3.398 | 0.677 | 0.446 |
| forge | baseline | 2 | 8 | no | yes | yes | 17 | 0 | success | — | — | 57686 | 3.401 | 0.660 | 0.420 |
| l2m | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16092 | 1.293 | 0.000 | 0.037 |
| l2m | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18871 | 1.547 | 0.512 | 0.051 |
| l2m | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 11544 | 0.856 | 0.303 | 0.119 |
| l2m | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23091 | 1.964 | 0.241 | 0.110 |
| l2m | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 34424 | 3.256 | 0.379 | 0.119 |
| l2m | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 20328 | 1.581 | 0.000 | 0.021 |
| l2m | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18531 | 1.602 | 0.654 | 0.032 |
| l2m | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18025 | 1.194 | 0.368 | 0.120 |
| l2m | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27025 | 2.214 | 0.374 | 0.119 |
| l2m | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 34114 | 3.065 | 0.460 | 0.106 |
| l2m | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 8796 | 0.406 | 0.000 | 0.090 |
| l2m | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 8254 | 0.321 | 0.350 | 0.109 |
| l2m | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 9298 | 0.358 | 0.426 | 0.159 |
| l2m | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 10621 | 0.517 | 0.457 | 0.172 |
| l2m | baseline | 1 | 5 | no | no | yes | 0 | 0 | success | — | — | 37900 | 1.805 | 0.546 | 0.201 |
| l2m | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 8019 | 0.359 | 0.000 | 0.077 |
| l2m | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 9429 | 0.342 | 0.466 | 0.065 |
| l2m | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 22636 | 0.879 | 0.339 | 0.046 |
| l2m | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 14103 | 0.651 | 0.381 | 0.079 |
| l2m | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 20464 | 0.924 | 0.532 | 0.101 |
| layered_config_synthesizer | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 58663 | 4.900 | 0.401 | 0.554 |
| layered_config_synthesizer | atdd | 1 | 2 | no | no | no | 0 | 0 | success | red_behavioral | green | 58431 | 5.459 | 0.398 | 0.512 |
| layered_config_synthesizer | atdd | 1 | 3 | no | no | yes | 1 | 0 | success | red_behavioral | green | 80115 | 6.837 | 0.566 | 0.645 |
| layered_config_synthesizer | atdd | 1 | 4 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 68545 | 6.172 | 0.777 | 0.672 |
| layered_config_synthesizer | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 56385 | 3.412 | — | — |
| layered_config_synthesizer | atdd | 2 | 2 | no | no | no | 0 | 0 | success | red_behavioral | green | 66858 | 6.065 | — | — |
| layered_config_synthesizer | atdd | 2 | 3 | no | no | no | 1 | 0 | success | red_behavioral | green | 95680 | 7.878 | — | — |
| layered_config_synthesizer | atdd | 2 | 4 | no | no | no | 2 | 1 | success | red_behavioral | green | 88321 | 7.742 | — | — |
| layered_config_synthesizer | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 21052 | 0.961 | 0.671 | 0.530 |
| layered_config_synthesizer | baseline | 1 | 2 | no | no | no | 9 | 9 | success | — | — | 55988 | 2.498 | 0.543 | 0.468 |
| layered_config_synthesizer | baseline | 1 | 3 | no | no | yes | 2 | 1 | success | — | — | 47664 | 2.420 | 0.615 | 0.447 |
| layered_config_synthesizer | baseline | 1 | 4 | no | no | no | 1 | 0 | success | — | — | 112610 | 4.612 | 0.670 | 0.526 |
| layered_config_synthesizer | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 14947 | 0.627 | 0.667 | 0.299 |
| layered_config_synthesizer | baseline | 2 | 2 | no | no | no | 0 | 0 | success | — | — | 40207 | 1.849 | 0.620 | 0.250 |
| layered_config_synthesizer | baseline | 2 | 3 | no | no | yes | 3 | 2 | success | — | — | 55602 | 2.473 | 0.742 | 0.413 |
| layered_config_synthesizer | baseline | 2 | 4 | no | yes | yes | 2 | 0 | success | — | — | 47070 | 2.418 | 0.754 | 0.440 |
| log_query | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19697 | 1.207 | 0.601 | 0.340 |
| log_query | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21811 | 1.508 | 0.708 | 0.283 |
| log_query | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 28636 | 2.193 | 0.782 | 0.251 |
| log_query | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22022 | 1.310 | 0.752 | 0.223 |
| log_query | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 38763 | 2.426 | 0.726 | 0.211 |
| log_query | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19180 | 1.140 | 0.551 | 0.485 |
| log_query | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 20706 | 1.386 | 0.644 | 0.443 |
| log_query | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 32149 | 2.064 | 0.738 | 0.358 |
| log_query | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 24129 | 1.675 | 0.751 | 0.372 |
| log_query | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 51841 | 3.441 | 0.735 | 0.324 |
| log_query | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 7442 | 0.280 | 0.502 | 0.423 |
| log_query | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 10510 | 0.480 | 0.639 | 0.379 |
| log_query | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 24158 | 1.118 | 0.832 | 0.436 |
| log_query | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 13394 | 0.644 | 0.808 | 0.435 |
| log_query | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 31842 | 1.416 | 0.815 | 0.442 |
| log_query | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 7759 | 0.286 | 0.447 | 0.267 |
| log_query | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 10189 | 0.415 | 0.549 | 0.236 |
| log_query | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 38145 | 1.540 | 0.813 | 0.169 |
| log_query | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 15362 | 0.662 | 0.829 | 0.165 |
| log_query | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 55309 | 2.492 | 0.841 | 0.193 |
| meshctl | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 30005 | 2.177 | 0.634 | 0.221 |
| meshctl | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 43559 | 3.432 | 0.688 | 0.356 |
| meshctl | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 34340 | 3.091 | 0.654 | 0.329 |
| meshctl | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 33703 | 3.863 | 0.715 | 0.291 |
| meshctl | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 26472 | 1.952 | 0.584 | 0.286 |
| meshctl | atdd | 1 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 31824 | 2.735 | 0.614 | 0.304 |
| meshctl | atdd | 1 | 7 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22510 | 1.927 | 0.635 | 0.305 |
| meshctl | atdd | 1 | 8 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 39632 | 3.385 | 0.649 | 0.335 |
| meshctl | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27236 | 2.107 | 0.627 | 0.243 |
| meshctl | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 51000 | 4.169 | 0.811 | 0.475 |
| meshctl | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 34045 | 3.116 | 0.747 | 0.399 |
| meshctl | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22785 | 2.030 | 0.800 | 0.247 |
| meshctl | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 28772 | 2.332 | 0.668 | 0.275 |
| meshctl | atdd | 2 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18389 | 1.529 | 0.691 | 0.270 |
| meshctl | atdd | 2 | 7 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 20677 | 1.857 | 0.723 | 0.262 |
| meshctl | atdd | 2 | 8 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 48186 | 4.122 | 0.742 | 0.301 |
| meshctl | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 9830 | 0.441 | 0.691 | 0.497 |
| meshctl | baseline | 1 | 2 | no | no | yes | 0 | 0 | success | — | — | 26283 | 1.293 | 0.516 | 0.300 |
| meshctl | baseline | 1 | 3 | no | yes | yes | 1 | 1 | success | — | — | 23940 | 1.315 | 0.541 | 0.270 |
| meshctl | baseline | 1 | 4 | no | yes | yes | 1 | 1 | success | — | — | 22119 | 1.493 | 0.673 | 0.253 |
| meshctl | baseline | 1 | 5 | no | yes | yes | 1 | 1 | success | — | — | 26850 | 1.533 | 0.614 | 0.254 |
| meshctl | baseline | 1 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 18188 | 0.927 | 0.603 | 0.245 |
| meshctl | baseline | 1 | 7 | yes | yes | yes | 0 | 0 | success | — | — | 14083 | 0.859 | 0.623 | 0.260 |
| meshctl | baseline | 1 | 8 | yes | yes | yes | 0 | 0 | success | — | — | 15983 | 0.921 | 0.707 | 0.331 |
| meshctl | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 10360 | 0.479 | 0.806 | 0.605 |
| meshctl | baseline | 2 | 2 | no | no | yes | 0 | 0 | success | — | — | 26669 | 1.293 | 0.790 | 0.658 |
| meshctl | baseline | 2 | 3 | no | no | yes | 1 | 1 | success | — | — | 27273 | 1.537 | 0.747 | 0.597 |
| meshctl | baseline | 2 | 4 | no | yes | yes | 1 | 1 | success | — | — | 27498 | 1.525 | 0.787 | 0.528 |
| meshctl | baseline | 2 | 5 | no | yes | yes | 1 | 1 | success | — | — | 21467 | 1.192 | 0.660 | 0.480 |
| meshctl | baseline | 2 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 17200 | 0.941 | 0.687 | 0.493 |
| meshctl | baseline | 2 | 7 | yes | yes | yes | 0 | 0 | success | — | — | 14219 | 0.850 | 0.709 | 0.499 |
| meshctl | baseline | 2 | 8 | yes | yes | yes | 0 | 0 | success | — | — | 16106 | 0.970 | 0.765 | 0.478 |
| metric_transform_lang | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 28438 | 1.457 | 0.800 | 0.560 |
| metric_transform_lang | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 50066 | 2.664 | 0.810 | 0.572 |
| metric_transform_lang | atdd | 1 | 3 | no | no | yes | 0 | 0 | success | red_behavioral | green | 77100 | 6.551 | 0.802 | 0.521 |
| metric_transform_lang | atdd | 1 | 4 | no | no | yes | 47 | 46 | success | red_behavioral | green | 117615 | 8.531 | 0.828 | 0.537 |
| metric_transform_lang | atdd | 1 | 5 | no | no | yes | 2 | 0 | success | red_behavioral | green | 104008 | 8.700 | 0.807 | 0.509 |
| metric_transform_lang | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27220 | 1.389 | 0.831 | 0.622 |
| metric_transform_lang | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 43878 | 2.604 | 0.864 | 0.676 |
| metric_transform_lang | atdd | 2 | 3 | no | no | yes | 0 | 0 | success | red_behavioral | green | 87135 | 7.338 | 0.861 | 0.643 |
| metric_transform_lang | atdd | 2 | 4 | no | no | yes | 48 | 47 | success | red_behavioral | green | 124488 | 8.438 | 0.890 | 0.487 |
| metric_transform_lang | atdd | 2 | 5 | no | no | yes | 2 | 0 | success | no_new_test | green | 109252 | 8.469 | 0.873 | 0.459 |
| metric_transform_lang | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 20883 | 0.659 | 0.863 | 0.427 |
| metric_transform_lang | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 32450 | 1.324 | 0.888 | 0.387 |
| metric_transform_lang | baseline | 1 | 3 | no | no | yes | 0 | 0 | success | — | — | 57246 | 2.892 | 0.893 | 0.397 |
| metric_transform_lang | baseline | 1 | 4 | no | no | yes | 48 | 47 | success | — | — | 118047 | 5.486 | 0.911 | 0.403 |
| metric_transform_lang | baseline | 1 | 5 | no | no | yes | 2 | 0 | success | — | — | 106841 | 6.223 | 0.909 | 0.428 |
| metric_transform_lang | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 25576 | 0.810 | 0.895 | 0.436 |
| metric_transform_lang | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 36165 | 1.534 | 0.895 | 0.397 |
| metric_transform_lang | baseline | 2 | 3 | no | no | yes | 0 | 0 | success | — | — | 81751 | 4.002 | 0.860 | 0.365 |
| metric_transform_lang | baseline | 2 | 4 | no | no | yes | 48 | 47 | success | — | — | 101658 | 5.151 | 0.869 | 0.333 |
| metric_transform_lang | baseline | 2 | 5 | no | no | yes | 2 | 0 | success | — | — | 109135 | 6.503 | 0.854 | 0.315 |
| migrate_configs | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 37569 | 2.498 | 0.711 | 0.279 |
| migrate_configs | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 20774 | 1.558 | 0.631 | 0.332 |
| migrate_configs | atdd | 1 | 3 | no | no | yes | 0 | 0 | success | red_behavioral | green | 60240 | 4.999 | 0.648 | 0.352 |
| migrate_configs | atdd | 1 | 4 | no | no | yes | 1 | 0 | success | red_behavioral | green | 95854 | 7.736 | 0.726 | 0.336 |
| migrate_configs | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 41622 | 3.834 | 0.744 | 0.345 |
| migrate_configs | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22510 | 2.897 | 0.535 | 0.278 |
| migrate_configs | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21458 | 1.691 | 0.561 | 0.290 |
| migrate_configs | atdd | 2 | 3 | no | no | yes | 0 | 0 | success | red_behavioral | green | 63313 | 5.697 | 0.570 | 0.315 |
| migrate_configs | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 85982 | 6.080 | 0.632 | 0.322 |
| migrate_configs | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 29854 | 2.612 | 0.694 | 0.301 |
| migrate_configs | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 23462 | 0.924 | 0.650 | 0.445 |
| migrate_configs | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 11069 | 0.476 | 0.567 | 0.447 |
| migrate_configs | baseline | 1 | 3 | no | no | yes | 0 | 0 | success | — | — | 34993 | 1.721 | 0.650 | 0.407 |
| migrate_configs | baseline | 1 | 4 | no | no | yes | 1 | 0 | success | — | — | 73303 | 3.303 | 0.729 | 0.377 |
| migrate_configs | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 20189 | 1.294 | 0.734 | 0.385 |
| migrate_configs | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 20902 | 0.863 | 0.624 | 0.340 |
| migrate_configs | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 8137 | 0.399 | 0.566 | 0.383 |
| migrate_configs | baseline | 2 | 3 | no | no | yes | 0 | 0 | success | — | — | 44933 | 2.167 | 0.596 | 0.352 |
| migrate_configs | baseline | 2 | 4 | no | no | yes | 1 | 0 | success | — | — | 79308 | 3.535 | 0.680 | 0.354 |
| migrate_configs | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 16871 | 1.144 | 0.732 | 0.368 |
| mocked_http | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 105707 | 7.872 | 0.775 | 0.258 |
| mocked_http | atdd | 1 | 2 | no | yes | yes | 2 | 0 | success | red_behavioral | green | 106247 | 8.318 | 0.673 | 0.241 |
| mocked_http | atdd | 1 | 3 | no | no | yes | 2 | 0 | success | red_behavioral | green | 107748 | 9.333 | 0.673 | 0.288 |
| mocked_http | atdd | 1 | 4 | no | no | yes | 3 | 0 | success | red_behavioral | green | 71832 | 8.202 | 0.676 | 0.263 |
| mocked_http | atdd | 1 | 5 | no | no | yes | 4 | 0 | success | timeout | green | 105160 | 10.000 | 0.643 | 0.259 |
| mocked_http | atdd | 1 | 6 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 82699 | 10.977 | 0.633 | 0.255 |
| mocked_http | atdd | 1 | 7 | no | no | no | 5 | 0 | success | red_behavioral | green | 130521 | 9.633 | 0.645 | 0.285 |
| mocked_http | atdd | 1 | 8 | no | yes | yes | 7 | 0 | success | red_behavioral | green | 114634 | 9.017 | 0.677 | 0.334 |
| mocked_http | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 71358 | 7.503 | 0.675 | 0.296 |
| mocked_http | atdd | 2 | 2 | no | no | no | 2 | 0 | success | red_behavioral | green | 144730 | 10.177 | 0.706 | 0.276 |
| mocked_http | atdd | 2 | 3 | no | no | yes | 6 | 1 | success | red_behavioral | green | 132680 | 9.288 | 0.665 | 0.274 |
| mocked_http | atdd | 2 | 4 | no | yes | yes | 6 | 0 | success | red_behavioral | green | 127232 | 9.181 | 0.670 | 0.275 |
| mocked_http | atdd | 2 | 5 | no | no | yes | 6 | 0 | success | red_behavioral | green | 85477 | 7.058 | 0.657 | 0.279 |
| mocked_http | atdd | 2 | 6 | no | yes | yes | 7 | 0 | success | red_behavioral | green | 111857 | 8.424 | 0.652 | 0.286 |
| mocked_http | atdd | 2 | 7 | no | no | no | 7 | 0 | success | red_behavioral | green | 155480 | 10.263 | 0.632 | 0.310 |
| mocked_http | atdd | 2 | 8 | no | yes | yes | 16 | 0 | success | red_behavioral | green | 97720 | 9.624 | 0.653 | 0.334 |
| mocked_http | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 95019 | 3.855 | 0.709 | 0.381 |
| mocked_http | baseline | 1 | 2 | no | yes | yes | 2 | 0 | success | — | — | 75185 | 5.444 | 0.719 | 0.308 |
| mocked_http | baseline | 1 | 3 | no | no | yes | 2 | 0 | success | — | — | 85357 | 3.644 | 0.702 | 0.327 |
| mocked_http | baseline | 1 | 4 | no | yes | yes | 3 | 0 | success | — | — | 44790 | 5.652 | 0.700 | 0.331 |
| mocked_http | baseline | 1 | 5 | no | no | yes | 3 | 0 | success | — | — | 96681 | 4.521 | 0.671 | 0.328 |
| mocked_http | baseline | 1 | 6 | no | yes | yes | 4 | 0 | success | — | — | 27735 | 6.732 | — | — |
| mocked_http | baseline | 1 | 7 | no | no | no | 4 | 0 | success | — | — | 137073 | 6.720 | — | — |
| mocked_http | baseline | 1 | 8 | no | yes | yes | 17 | 0 | success | — | — | 123593 | 6.726 | — | — |
| mocked_http | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 25125 | 4.731 | 0.733 | 0.281 |
| mocked_http | baseline | 2 | 2 | no | yes | yes | 2 | 0 | success | — | — | 126734 | 5.708 | 0.739 | 0.264 |
| mocked_http | baseline | 2 | 3 | no | no | yes | 2 | 0 | success | — | — | 83840 | 3.756 | 0.715 | 0.272 |
| mocked_http | baseline | 2 | 4 | no | no | yes | 3 | 0 | success | — | — | 49302 | 5.238 | 0.745 | 0.295 |
| mocked_http | baseline | 2 | 5 | no | no | yes | 4 | 0 | success | — | — | 80519 | 3.850 | 0.724 | 0.294 |
| mocked_http | baseline | 2 | 6 | no | yes | yes | 5 | 0 | success | — | — | 577 | 7.386 | 0.720 | 0.294 |
| mocked_http | baseline | 2 | 7 | no | no | no | 5 | 0 | success | — | — | 158693 | 7.771 | 0.458 | 0.263 |
| mocked_http | baseline | 2 | 8 | no | yes | yes | 18 | 0 | success | — | — | 112433 | 8.362 | 0.461 | 0.242 |
| mvvault | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 31250 | 3.134 | 0.573 | 0.436 |
| mvvault | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 26615 | 2.464 | 0.538 | 0.500 |
| mvvault | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 46639 | 3.709 | 0.526 | 0.425 |
| mvvault | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 35055 | 3.829 | 0.485 | 0.370 |
| mvvault | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 38277 | 3.094 | 0.491 | 0.341 |
| mvvault | atdd | 1 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16929 | 2.443 | 0.490 | 0.357 |
| mvvault | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 28466 | 2.097 | 0.709 | 0.525 |
| mvvault | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22195 | 1.606 | 0.661 | 0.521 |
| mvvault | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 57284 | 5.753 | 0.681 | 0.425 |
| mvvault | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 42020 | 3.629 | 0.663 | 0.494 |
| mvvault | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27262 | 2.162 | 0.672 | 0.500 |
| mvvault | atdd | 2 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23702 | 3.342 | 0.718 | 0.532 |
| mvvault | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 8687 | 0.411 | 0.707 | 0.542 |
| mvvault | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 13779 | 0.660 | 0.677 | 0.584 |
| mvvault | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 20654 | 0.940 | 0.701 | 0.549 |
| mvvault | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 14182 | 1.102 | 0.789 | 0.651 |
| mvvault | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 14195 | 0.734 | 0.844 | 0.657 |
| mvvault | baseline | 1 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 14338 | 0.792 | 0.864 | 0.675 |
| mvvault | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 10272 | 0.472 | 0.743 | 0.446 |
| mvvault | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 11540 | 0.475 | 0.661 | 0.462 |
| mvvault | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 24401 | 1.036 | 0.592 | 0.363 |
| mvvault | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 8258 | 1.093 | 0.660 | 0.434 |
| mvvault | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 13147 | 0.679 | 0.738 | 0.441 |
| mvvault | baseline | 2 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 15667 | 0.971 | 0.767 | 0.481 |
| pwd_manager | atdd | 1 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 69438 | 5.570 | 0.213 | 0.073 |
| pwd_manager | atdd | 1 | 2 | no | no | no | 1 | 0 | success | red_behavioral | green | 95859 | 9.383 | 0.444 | 0.133 |
| pwd_manager | atdd | 1 | 3 | no | no | yes | 9 | 0 | success | red_behavioral | green | 148195 | 14.297 | 0.440 | 0.151 |
| pwd_manager | atdd | 1 | 4 | no | yes | yes | 19 | 1 | success | red_behavioral | green | 110751 | 8.652 | 0.493 | 0.202 |
| pwd_manager | atdd | 1 | 5 | no | no | yes | 18 | 3 | success | red_behavioral | green | 127946 | 11.323 | 0.502 | 0.198 |
| pwd_manager | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 57003 | 5.205 | 0.246 | 0.085 |
| pwd_manager | atdd | 2 | 2 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 68716 | 7.071 | 0.405 | 0.198 |
| pwd_manager | atdd | 2 | 3 | no | no | yes | 1 | 0 | success | red_behavioral | green | 130626 | 11.562 | 0.627 | 0.223 |
| pwd_manager | atdd | 2 | 4 | no | yes | yes | 6 | 0 | success | red_behavioral | green | 147295 | 11.257 | 0.656 | 0.287 |
| pwd_manager | atdd | 2 | 5 | no | no | yes | 6 | 0 | success | red_behavioral | green | 93569 | 11.170 | 0.648 | 0.284 |
| pwd_manager | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 23648 | 1.085 | 0.322 | 0.098 |
| pwd_manager | baseline | 1 | 2 | no | yes | yes | 1 | 0 | success | — | — | 26321 | 1.342 | 0.190 | 0.173 |
| pwd_manager | baseline | 1 | 3 | no | no | yes | 1 | 0 | success | — | — | 77078 | 3.348 | 0.450 | 0.198 |
| pwd_manager | baseline | 1 | 4 | no | yes | yes | 7 | 0 | success | — | — | 94852 | 4.495 | 0.462 | 0.207 |
| pwd_manager | baseline | 1 | 5 | no | no | yes | 11 | 4 | success | — | — | 107196 | 4.507 | 0.506 | 0.218 |
| pwd_manager | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 18712 | 0.898 | 0.244 | 0.079 |
| pwd_manager | baseline | 2 | 2 | no | no | no | 2 | 0 | success | — | — | 54495 | 2.240 | 0.391 | 0.134 |
| pwd_manager | baseline | 2 | 3 | no | no | yes | 0 | 0 | success | — | — | 49484 | 3.090 | 0.365 | 0.166 |
| pwd_manager | baseline | 2 | 4 | no | yes | yes | 1 | 0 | success | — | — | 59027 | 2.611 | 0.408 | 0.233 |
| pwd_manager | baseline | 2 | 5 | no | yes | yes | 1 | 0 | success | — | — | 87561 | 3.875 | 0.452 | 0.224 |
| recli | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 24273 | 1.521 | 0.699 | 0.222 |
| recli | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 33259 | 2.469 | 0.671 | 0.278 |
| recli | atdd | 1 | 3 | no | no | yes | 0 | 0 | success | red_behavioral | green | 64424 | 5.183 | 0.592 | 0.234 |
| recli | atdd | 1 | 4 | no | no | yes | 1 | 0 | success | red_behavioral | green | 59683 | 5.415 | 0.521 | 0.216 |
| recli | atdd | 1 | 5 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 46118 | 4.408 | 0.529 | 0.242 |
| recli | atdd | 1 | 6 | no | no | no | 1 | 0 | success | red_behavioral | green | 90902 | 7.755 | 0.498 | 0.238 |
| recli | atdd | 1 | 7 | no | no | no | 9 | 0 | success | red_behavioral | green | 101317 | 8.280 | 0.468 | 0.261 |
| recli | atdd | 1 | 8 | no | no | no | 17 | 0 | success | red_behavioral | green | 115777 | 9.308 | 0.504 | 0.248 |
| recli | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 24040 | 1.683 | 0.577 | 0.216 |
| recli | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27550 | 2.171 | 0.592 | 0.216 |
| recli | atdd | 2 | 3 | no | no | yes | 0 | 0 | success | red_behavioral | green | 53704 | 4.481 | 0.606 | 0.174 |
| recli | atdd | 2 | 4 | no | no | no | 0 | 0 | success | red_behavioral | green | 79961 | 6.179 | 0.522 | 0.189 |
| recli | atdd | 2 | 5 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 95254 | 6.461 | 0.491 | 0.196 |
| recli | atdd | 2 | 6 | no | no | no | 1 | 0 | success | red_behavioral | green | 83605 | 6.964 | 0.428 | 0.207 |
| recli | atdd | 2 | 7 | no | no | no | 10 | 0 | success | red_behavioral | green | 97830 | 7.822 | 0.438 | 0.211 |
| recli | atdd | 2 | 8 | no | no | yes | 17 | 0 | success | red_behavioral | green | 136135 | 12.311 | 0.518 | 0.204 |
| recli | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 24312 | 0.888 | 0.390 | 0.106 |
| recli | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 27834 | 1.222 | 0.632 | 0.230 |
| recli | baseline | 1 | 3 | no | no | yes | 0 | 0 | success | — | — | 46854 | 2.277 | 0.667 | 0.214 |
| recli | baseline | 1 | 4 | no | no | no | 1 | 0 | success | — | — | 70002 | 3.587 | 0.671 | 0.248 |
| recli | baseline | 1 | 5 | no | yes | yes | 2 | 0 | success | — | — | 76686 | 3.835 | 0.658 | 0.257 |
| recli | baseline | 1 | 6 | no | no | no | 2 | 0 | success | — | — | 119833 | 5.958 | 0.611 | 0.242 |
| recli | baseline | 1 | 7 | no | no | no | 6 | 0 | success | — | — | 143507 | 6.954 | 0.579 | 0.253 |
| recli | baseline | 1 | 8 | no | no | no | 17 | 3 | success | — | — | 115505 | 5.699 | 0.625 | 0.257 |
| recli | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 26352 | 1.004 | 0.520 | 0.144 |
| recli | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 32476 | 1.377 | 0.709 | 0.200 |
| recli | baseline | 2 | 3 | no | no | yes | 0 | 0 | success | — | — | 48357 | 2.419 | 0.643 | 0.179 |
| recli | baseline | 2 | 4 | no | no | no | 0 | 0 | success | — | — | 54259 | 2.636 | 0.633 | 0.197 |
| recli | baseline | 2 | 5 | no | yes | yes | 1 | 0 | success | — | — | 50222 | 2.260 | 0.627 | 0.201 |
| recli | baseline | 2 | 6 | no | no | no | 2 | 1 | success | — | — | 107014 | 5.250 | 0.603 | 0.190 |
| recli | baseline | 2 | 7 | no | no | no | 10 | 0 | success | — | — | 139399 | 6.952 | 0.580 | 0.176 |
| recli | baseline | 2 | 8 | no | no | no | 21 | 3 | success | — | — | 155832 | 7.640 | 0.599 | 0.184 |
| rejector | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 35314 | 1.929 | 0.556 | 0.243 |
| rejector | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 50018 | 3.163 | 0.778 | 0.480 |
| rejector | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 33722 | 2.846 | 0.821 | 0.457 |
| rejector | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 46224 | 3.629 | 0.824 | 0.440 |
| rejector | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | nondeterministic | 96469 | 6.868 | 0.808 | 0.443 |
| rejector | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 43057 | 3.872 | 0.878 | 0.525 |
| rejector | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 37524 | 3.105 | 0.879 | 0.596 |
| rejector | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 32326 | 2.433 | 0.883 | 0.621 |
| rejector | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 43840 | 3.341 | 0.893 | 0.610 |
| rejector | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 58680 | 3.851 | 0.881 | 0.530 |
| rejector | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 15007 | 0.526 | 0.777 | 0.543 |
| rejector | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 51341 | 2.068 | 0.870 | 0.561 |
| rejector | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 15785 | 0.845 | 0.868 | 0.560 |
| rejector | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 26162 | 1.260 | 0.881 | 0.640 |
| rejector | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 41855 | 2.052 | 0.871 | 0.608 |
| rejector | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 13783 | 0.496 | 0.726 | 0.352 |
| rejector | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 23826 | 1.004 | 0.784 | 0.539 |
| rejector | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 35218 | 1.806 | 0.802 | 0.542 |
| rejector | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 22557 | 1.137 | 0.797 | 0.529 |
| rejector | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 45294 | 2.077 | 0.815 | 0.485 |
| sheeteval | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23717 | 1.455 | 0.516 | 0.134 |
| sheeteval | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19805 | 1.739 | 0.578 | 0.217 |
| sheeteval | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 39322 | 3.011 | 0.539 | 0.287 |
| sheeteval | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 32238 | 2.946 | 0.594 | 0.267 |
| sheeteval | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18664 | 1.612 | 0.606 | 0.326 |
| sheeteval | atdd | 1 | 6 | no | no | yes | 0 | 0 | success | red_behavioral | green | 58033 | 5.032 | 0.671 | 0.327 |
| sheeteval | atdd | 1 | 7 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 38481 | 3.748 | 0.707 | 0.362 |
| sheeteval | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 41949 | 2.333 | 0.494 | 0.257 |
| sheeteval | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22438 | 2.226 | 0.539 | 0.246 |
| sheeteval | atdd | 2 | 3 | no | no | yes | 0 | 0 | success | red_behavioral | green | 66986 | 5.614 | 0.549 | 0.336 |
| sheeteval | atdd | 2 | 4 | no | no | yes | 1 | 0 | success | red_behavioral | green | 73838 | 6.828 | 0.599 | 0.319 |
| sheeteval | atdd | 2 | 5 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 82530 | 7.379 | 0.576 | 0.321 |
| sheeteval | atdd | 2 | 6 | no | no | yes | 1 | 0 | success | red_behavioral | green | 86881 | 7.109 | 0.669 | 0.323 |
| sheeteval | atdd | 2 | 7 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 78416 | 7.414 | 0.688 | 0.351 |
| sheeteval | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 10511 | 0.485 | 0.579 | 0.271 |
| sheeteval | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 11869 | 0.552 | 0.709 | 0.227 |
| sheeteval | baseline | 1 | 3 | no | no | yes | 0 | 0 | success | — | — | 48895 | 1.965 | 0.748 | 0.327 |
| sheeteval | baseline | 1 | 4 | no | yes | yes | 2 | 1 | success | — | — | 28174 | 1.670 | 0.747 | 0.377 |
| sheeteval | baseline | 1 | 5 | no | yes | yes | 1 | 0 | success | — | — | 20903 | 1.261 | 0.752 | 0.378 |
| sheeteval | baseline | 1 | 6 | no | yes | yes | 2 | 1 | success | — | — | 48232 | 2.413 | 0.810 | 0.395 |
| sheeteval | baseline | 1 | 7 | no | yes | yes | 1 | 0 | success | — | — | 28682 | 1.645 | 0.810 | 0.427 |
| sheeteval | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 7298 | 0.281 | 0.619 | 0.464 |
| sheeteval | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 10186 | 0.420 | 0.629 | 0.412 |
| sheeteval | baseline | 2 | 3 | no | no | yes | 0 | 0 | success | — | — | 28616 | 1.300 | 0.664 | 0.329 |
| sheeteval | baseline | 2 | 4 | no | yes | yes | 2 | 1 | success | — | — | 33670 | 1.912 | 0.685 | 0.258 |
| sheeteval | baseline | 2 | 5 | no | yes | yes | 1 | 0 | success | — | — | 18413 | 1.102 | 0.709 | 0.361 |
| sheeteval | baseline | 2 | 6 | no | yes | yes | 2 | 1 | success | — | — | 31635 | 1.581 | 0.768 | 0.399 |
| sheeteval | baseline | 2 | 7 | no | yes | yes | 1 | 0 | success | — | — | 30912 | 1.607 | 0.780 | 0.396 |
| sith | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 52069 | 2.913 | 0.796 | 0.318 |
| sith | atdd | 1 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 115550 | 7.073 | 0.809 | 0.349 |
| sith | atdd | 1 | 3 | no | no | yes | 1 | 0 | success | red_behavioral | green | 112783 | 7.768 | 0.824 | 0.339 |
| sith | atdd | 1 | 4 | no | yes | yes | 2 | 0 | success | red_behavioral | green | 134147 | 9.867 | 0.821 | 0.356 |
| sith | atdd | 1 | 5 | no | no | no | 2 | 0 | success | red_behavioral | green | 99249 | 7.390 | 0.844 | 0.345 |
| sith | atdd | 1 | 6 | no | no | no | 5 | 1 | success | red_behavioral | green | 137728 | 9.734 | 0.844 | 0.357 |
| sith | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 46611 | 2.251 | 0.707 | 0.419 |
| sith | atdd | 2 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 85466 | 5.382 | 0.798 | 0.482 |
| sith | atdd | 2 | 3 | no | no | yes | 1 | 0 | success | red_behavioral | green | 101493 | 7.215 | 0.823 | 0.495 |
| sith | atdd | 2 | 4 | no | no | no | 2 | 0 | success | red_behavioral | green | 144092 | 9.777 | 0.838 | 0.492 |
| sith | atdd | 2 | 5 | no | no | no | 6 | 0 | success | red_behavioral | green | 155556 | 9.728 | 0.858 | 0.467 |
| sith | atdd | 2 | 6 | no | no | no | 8 | 0 | success | red_behavioral | green | 113226 | 8.668 | 0.853 | 0.453 |
| sith | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 49440 | 1.647 | 0.767 | 0.326 |
| sith | baseline | 1 | 2 | no | no | yes | 0 | 0 | success | — | — | 102341 | 4.711 | 0.860 | 0.334 |
| sith | baseline | 1 | 3 | no | no | yes | 1 | 0 | success | — | — | 94019 | 4.951 | 0.868 | 0.308 |
| sith | baseline | 1 | 4 | no | yes | yes | 2 | 0 | success | — | — | 108726 | 5.516 | 0.872 | 0.330 |
| sith | baseline | 1 | 5 | no | no | no | 2 | 0 | success | — | — | 93948 | 6.544 | 0.886 | 0.345 |
| sith | baseline | 1 | 6 | no | no | yes | 5 | 1 | success | — | — | 135040 | 7.244 | 0.885 | 0.341 |
| sith | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 51763 | 1.668 | 0.764 | 0.383 |
| sith | baseline | 2 | 2 | no | no | yes | 0 | 0 | success | — | — | 126033 | 5.787 | 0.816 | 0.355 |
| sith | baseline | 2 | 3 | no | yes | yes | 1 | 0 | success | — | — | 86914 | 4.712 | 0.845 | 0.372 |
| sith | baseline | 2 | 4 | no | yes | yes | 1 | 0 | success | — | — | 87857 | 5.576 | 0.849 | 0.356 |
| sith | baseline | 2 | 5 | no | no | no | 1 | 0 | success | — | — | 98899 | 5.028 | 0.861 | 0.375 |
| sith | baseline | 2 | 6 | no | no | no | 3 | 0 | success | — | — | 112345 | 5.830 | 0.853 | 0.376 |
| textdrop | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 14381 | 0.915 | 0.000 | 0.204 |
| textdrop | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 34950 | 2.995 | 0.496 | 0.174 |
| textdrop | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 34968 | 2.773 | 0.547 | 0.143 |
| textdrop | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 47419 | 3.812 | 0.573 | 0.152 |
| textdrop | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21204 | 2.482 | 0.540 | 0.154 |
| textdrop | atdd | 1 | 6 | no | no | yes | 0 | 0 | success | red_behavioral | green | 97880 | 9.531 | 0.512 | 0.180 |
| textdrop | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 14566 | 0.891 | 0.360 | 0.239 |
| textdrop | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 30010 | 2.201 | 0.654 | 0.200 |
| textdrop | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18842 | 2.246 | 0.609 | 0.170 |
| textdrop | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 33372 | 3.089 | 0.580 | 0.163 |
| textdrop | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 13740 | 1.038 | 0.546 | 0.160 |
| textdrop | atdd | 2 | 6 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 71102 | 6.933 | 0.515 | 0.177 |
| textdrop | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 6344 | 0.243 | 0.357 | 0.341 |
| textdrop | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 24799 | 1.067 | 0.818 | 0.246 |
| textdrop | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 16152 | 0.795 | 0.810 | 0.233 |
| textdrop | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 17439 | 0.734 | 0.770 | 0.230 |
| textdrop | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 12574 | 0.569 | 0.751 | 0.243 |
| textdrop | baseline | 1 | 6 | no | no | yes | 0 | 0 | success | — | — | 37929 | 2.386 | 0.729 | 0.319 |
| textdrop | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 5765 | 0.231 | 0.337 | 0.360 |
| textdrop | baseline | 2 | 2 | no | no | yes | 0 | 0 | success | — | — | 57117 | 2.304 | 0.720 | 0.287 |
| textdrop | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 11884 | 1.714 | 0.738 | 0.274 |
| textdrop | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 12203 | 0.906 | 0.696 | 0.260 |
| textdrop | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 8146 | 0.407 | 0.679 | 0.258 |
| textdrop | baseline | 2 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 19781 | 1.647 | 0.658 | 0.285 |
| trajectory_api | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 48116 | 3.461 | 0.696 | 0.370 |
| trajectory_api | atdd | 1 | 2 | no | no | yes | 1 | 1 | success | red_behavioral | green | 74356 | 7.439 | 0.568 | 0.327 |
| trajectory_api | atdd | 1 | 3 | no | yes | yes | 2 | 0 | success | red_behavioral | green | 92351 | 7.843 | 0.683 | 0.381 |
| trajectory_api | atdd | 1 | 4 | no | yes | yes | 2 | 0 | success | red_behavioral | green | 110685 | 9.195 | 0.680 | 0.343 |
| trajectory_api | atdd | 1 | 5 | no | no | no | 5 | 3 | success | red_behavioral | green | 145121 | 11.168 | 0.714 | 0.445 |
| trajectory_api | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 45864 | 3.196 | 0.689 | 0.324 |
| trajectory_api | atdd | 2 | 2 | no | no | yes | 1 | 1 | success | red_behavioral | green | 54652 | 6.371 | 0.542 | 0.392 |
| trajectory_api | atdd | 2 | 3 | no | yes | yes | 2 | 0 | success | red_behavioral | green | 73216 | 7.188 | 0.677 | 0.440 |
| trajectory_api | atdd | 2 | 4 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 128656 | 11.594 | 0.754 | 0.389 |
| trajectory_api | atdd | 2 | 5 | no | no | no | 1 | 0 | success | red_behavioral | green | 129736 | 11.329 | 0.765 | 0.462 |
| trajectory_api | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 14695 | 0.658 | 0.767 | 0.396 |
| trajectory_api | baseline | 1 | 2 | no | no | yes | 1 | 1 | success | — | — | 35480 | 1.695 | 0.687 | 0.374 |
| trajectory_api | baseline | 1 | 3 | no | no | yes | 32 | 32 | success | — | — | 17468 | 1.740 | 0.768 | 0.462 |
| trajectory_api | baseline | 1 | 4 | no | yes | yes | 10 | 2 | success | — | — | 25217 | 2.896 | 0.788 | 0.405 |
| trajectory_api | baseline | 1 | 5 | no | no | no | 73 | 73 | success | — | — | 73947 | 5.404 | 0.805 | 0.438 |
| trajectory_api | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 7857 | 1.001 | 0.738 | 0.371 |
| trajectory_api | baseline | 2 | 2 | no | no | yes | 7 | 7 | success | — | — | 16305 | 1.707 | 0.606 | 0.360 |
| trajectory_api | baseline | 2 | 3 | no | no | yes | 32 | 23 | success | — | — | 28307 | 1.670 | 0.705 | 0.442 |
| trajectory_api | baseline | 2 | 4 | no | no | yes | 7 | 1 | success | — | — | 46705 | 2.773 | 0.720 | 0.359 |
| trajectory_api | baseline | 2 | 5 | no | no | no | 2 | 1 | success | — | — | 71815 | 5.413 | 0.737 | 0.411 |
| xjq | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 8978 | 0.692 | 0.624 | 0.628 |
| xjq | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17381 | 1.331 | 0.777 | 0.545 |
| xjq | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 10763 | 1.042 | 0.782 | 0.506 |
| xjq | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 10968 | 0.971 | 0.803 | 0.550 |
| xjq | atdd | 1 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 15775 | 1.333 | 0.719 | 0.527 |
| xjq | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 6525 | 0.465 | 0.665 | 0.613 |
| xjq | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 11093 | 0.748 | 0.892 | 0.481 |
| xjq | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 15153 | 1.424 | 0.716 | 0.440 |
| xjq | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 11702 | 1.021 | 0.703 | 0.463 |
| xjq | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 10341 | 0.785 | 0.745 | 0.518 |
| xjq | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 3427 | 0.148 | 0.554 | 0.561 |
| xjq | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 5416 | 0.234 | 0.853 | 0.392 |
| xjq | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 5112 | 0.217 | 0.772 | 0.348 |
| xjq | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 4222 | 0.209 | 0.805 | 0.387 |
| xjq | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 7395 | 0.322 | 0.802 | 0.437 |
| xjq | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 3216 | 0.146 | 0.622 | 0.086 |
| xjq | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 5262 | 0.216 | 0.833 | 0.065 |
| xjq | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 4887 | 0.227 | 0.671 | 0.147 |
| xjq | baseline | 2 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 4008 | 0.201 | 0.647 | 0.230 |
| xjq | baseline | 2 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 7285 | 0.394 | 0.694 | 0.264 |

## Secondary comparisons (B − A, per-problem means)

| metric | Δ_global | 95% CI |
|---|---|---|
| strict_rate_itt | 0.015 | [-0.025, 0.058] |
| strict_vs_reference_itt | 0.018 | [-0.023, 0.062] |
| strict_rate_evaluated | 0.015 | [-0.025, 0.058] |
| isolated_rate_itt | 0.011 | [-0.019, 0.042] |
| core_rate_itt | 0.002 | [-0.025, 0.030] |
| regression_failures | -2.257 | [-7.514, 1.200] |
| regression_breakages | -2.514 | [-6.743, -0.214] |
| estimated_api_equivalent_usd | 13.301 | [10.786, 16.198] |
| output_tokens | 76194.714 | [50569.014, 102425.286] |
| total_turns | 107.386 | [78.057, 141.471] |
| wall_seconds | 1648.424 | [945.158, 2432.938] |
| mean_erosion | -0.054 | [-0.079, -0.029] |
| mean_verbosity | 0.004 | [-0.032, 0.041] |
| final_erosion | -0.050 | [-0.080, -0.020] |
| final_verbosity | 0.004 | [-0.032, 0.039] |
| qa_acceptance_rate_itt | 0.018 | [-0.023, 0.062] |
| mean_qa_rounds | 0.027 | [-0.063, 0.130] |
| first_pass_strict_rate_itt | -0.040 | [-0.081, -0.000] |
| mean_cost_per_checkpoint | 2.645 | [2.044, 3.436] |
| turns_slope_per_checkpoint | 0.725 | [-1.348, 3.019] |

## Notes
- `est. API-equiv. USD` is the CLI's client-side estimate at API list prices — **not** the subscription bill; incremental subscription cost is not observable.
- Erosion/verbosity: `scb-check` 0.1.3 on production code only (test files removed by the same rule for both arms).
- RED/GREEN measure workflow adherence on the agent's own tests, not correctness.
- `earlier-test failures` (upstream `regression_failures`): failing hidden tests from earlier checkpoints, so one miss is counted again at every later checkpoint. `breakages`: earlier hidden tests that passed at the previous checkpoint and fail now (something that worked was broken).
- Threats to validity and limits: see docs/protocol.md and docs/security.md.
