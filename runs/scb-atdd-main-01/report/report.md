# scb-atdd report — `scb-atdd-main-01`

## Method
- Protocol 0.3.0, model `claude-opus-5-5`, CLI 2.1.317, effort medium, subscription-only `claude -p`.
- Runner `af5a9cbc3116`, problems `9cd9ca3a51c3`, prompt set `d379ade8774d`, config `104213695769`.
- Unit = trajectory (problem, arm, repetition). Primary outcome: strict-pass rate over **planned** checkpoints (censored/unreached = not passed).

## Flow
- Trajectories: 140; evaluated checkpoints: 752; censored or unreached checkpoints: {'atdd': 0, 'baseline': 0}.
- Trajectory status: cfgpipe/atdd/rep-01=complete, cfgpipe/atdd/rep-02=complete, cfgpipe/baseline/rep-01=complete, cfgpipe/baseline/rep-02=complete, circuit_eval/atdd/rep-01=complete, circuit_eval/atdd/rep-02=complete, circuit_eval/baseline/rep-01=complete, circuit_eval/baseline/rep-02=complete, code_search/atdd/rep-01=complete, code_search/atdd/rep-02=complete, code_search/baseline/rep-01=complete, code_search/baseline/rep-02=complete, dag_execution/atdd/rep-01=complete, dag_execution/atdd/rep-02=complete, dag_execution/baseline/rep-01=complete, dag_execution/baseline/rep-02=complete, database_migration/atdd/rep-01=complete, database_migration/atdd/rep-02=complete, database_migration/baseline/rep-01=complete, database_migration/baseline/rep-02=complete, datagate/atdd/rep-01=complete, datagate/atdd/rep-02=complete, datagate/baseline/rep-01=complete, datagate/baseline/rep-02=complete, dynamic_buffer/atdd/rep-01=complete, dynamic_buffer/atdd/rep-02=complete, dynamic_buffer/baseline/rep-01=complete, dynamic_buffer/baseline/rep-02=complete, dynamic_config_service_api/atdd/rep-01=complete, dynamic_config_service_api/atdd/rep-02=complete, dynamic_config_service_api/baseline/rep-01=complete, dynamic_config_service_api/baseline/rep-02=complete, env_manager/atdd/rep-01=complete, env_manager/atdd/rep-02=complete, env_manager/baseline/rep-01=complete, env_manager/baseline/rep-02=complete, etl_pipeline/atdd/rep-01=complete, etl_pipeline/atdd/rep-02=complete, etl_pipeline/baseline/rep-01=complete, etl_pipeline/baseline/rep-02=complete, eve_industry/atdd/rep-01=complete, eve_industry/atdd/rep-02=complete, eve_industry/baseline/rep-01=complete, eve_industry/baseline/rep-02=complete, eve_jump_planner/atdd/rep-01=complete, eve_jump_planner/atdd/rep-02=complete, eve_jump_planner/baseline/rep-01=complete, eve_jump_planner/baseline/rep-02=complete, eve_market_tools/atdd/rep-01=complete, eve_market_tools/atdd/rep-02=complete, eve_market_tools/baseline/rep-01=complete, eve_market_tools/baseline/rep-02=complete, eve_route_planner/atdd/rep-01=complete, eve_route_planner/atdd/rep-02=complete, eve_route_planner/baseline/rep-01=complete, eve_route_planner/baseline/rep-02=complete, execution_server/atdd/rep-01=complete, execution_server/atdd/rep-02=complete, execution_server/baseline/rep-01=complete, execution_server/baseline/rep-02=complete, file_backup/atdd/rep-01=complete, file_backup/atdd/rep-02=complete, file_backup/baseline/rep-01=complete, file_backup/baseline/rep-02=complete, file_merger/atdd/rep-01=complete, file_merger/atdd/rep-02=complete, file_merger/baseline/rep-01=complete, file_merger/baseline/rep-02=complete, file_query_tool/atdd/rep-01=complete, file_query_tool/atdd/rep-02=complete, file_query_tool/baseline/rep-01=complete, file_query_tool/baseline/rep-02=complete, forge/atdd/rep-01=complete, forge/atdd/rep-02=complete, forge/baseline/rep-01=complete, forge/baseline/rep-02=complete, l2m/atdd/rep-01=complete, l2m/atdd/rep-02=complete, l2m/baseline/rep-01=complete, l2m/baseline/rep-02=complete, layered_config_synthesizer/atdd/rep-01=complete, layered_config_synthesizer/atdd/rep-02=complete, layered_config_synthesizer/baseline/rep-01=complete, layered_config_synthesizer/baseline/rep-02=complete, log_query/atdd/rep-01=complete, log_query/atdd/rep-02=complete, log_query/baseline/rep-01=complete, log_query/baseline/rep-02=complete, meshctl/atdd/rep-01=complete, meshctl/atdd/rep-02=complete, meshctl/baseline/rep-01=complete, meshctl/baseline/rep-02=complete, metric_transform_lang/atdd/rep-01=complete, metric_transform_lang/atdd/rep-02=complete, metric_transform_lang/baseline/rep-01=complete, metric_transform_lang/baseline/rep-02=complete, migrate_configs/atdd/rep-01=complete, migrate_configs/atdd/rep-02=complete, migrate_configs/baseline/rep-01=complete, migrate_configs/baseline/rep-02=complete, mocked_http/atdd/rep-01=complete, mocked_http/atdd/rep-02=complete, mocked_http/baseline/rep-01=complete, mocked_http/baseline/rep-02=complete, mvvault/atdd/rep-01=complete, mvvault/atdd/rep-02=complete, mvvault/baseline/rep-01=complete, mvvault/baseline/rep-02=complete, pwd_manager/atdd/rep-01=complete, pwd_manager/atdd/rep-02=complete, pwd_manager/baseline/rep-01=complete, pwd_manager/baseline/rep-02=complete, recli/atdd/rep-01=complete, recli/atdd/rep-02=complete, recli/baseline/rep-01=complete, recli/baseline/rep-02=complete, rejector/atdd/rep-01=complete, rejector/atdd/rep-02=complete, rejector/baseline/rep-01=complete, rejector/baseline/rep-02=complete, sheeteval/atdd/rep-01=complete, sheeteval/atdd/rep-02=complete, sheeteval/baseline/rep-01=complete, sheeteval/baseline/rep-02=complete, sith/atdd/rep-01=complete, sith/atdd/rep-02=complete, sith/baseline/rep-01=complete, sith/baseline/rep-02=complete, textdrop/atdd/rep-01=complete, textdrop/atdd/rep-02=complete, textdrop/baseline/rep-01=complete, textdrop/baseline/rep-02=complete, trajectory_api/atdd/rep-01=complete, trajectory_api/atdd/rep-02=complete, trajectory_api/baseline/rep-01=complete, trajectory_api/baseline/rep-02=complete, xjq/atdd/rep-01=complete, xjq/atdd/rep-02=complete, xjq/baseline/rep-01=complete, xjq/baseline/rep-02=complete

## Primary result (B − A, strict-pass rate, ITT)
- Δ_global = **0.4%** over 35 problem(s) with both arms; 95% problem-bootstrap CI: [-3.0%, 4.5%].
- No statistical significance claim is made; a non-significant difference does not show equivalence.

| problem | Δ strict (ITT) |
|---|---|
| cfgpipe | 0.0% |
| circuit_eval | 6.2% |
| code_search | 0.0% |
| dag_execution | 0.0% |
| database_migration | 0.0% |
| datagate | 0.0% |
| dynamic_buffer | 0.0% |
| dynamic_config_service_api | 0.0% |
| env_manager | 0.0% |
| etl_pipeline | -20.0% |
| eve_industry | -8.3% |
| eve_jump_planner | 0.0% |
| eve_market_tools | 0.0% |
| eve_route_planner | 0.0% |
| execution_server | 0.0% |
| file_backup | 0.0% |
| file_merger | 0.0% |
| file_query_tool | -20.0% |
| forge | 0.0% |
| l2m | 0.0% |
| layered_config_synthesizer | 0.0% |
| log_query | 20.0% |
| meshctl | 0.0% |
| metric_transform_lang | 0.0% |
| migrate_configs | 0.0% |
| mocked_http | 0.0% |
| mvvault | 0.0% |
| pwd_manager | 0.0% |
| recli | 0.0% |
| rejector | -10.0% |
| sheeteval | 14.3% |
| sith | -16.7% |
| textdrop | 0.0% |
| trajectory_api | 0.0% |
| xjq | 50.0% |

## Trajectories

| problem | arm | rep | strict ITT | all strict | earlier-test failures | breakages | est. API-equiv. USD | turns | mean erosion | mean verbosity | RED valid | GREEN | violations | weakened |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| cfgpipe | atdd | 1 | 0.0% | no | 53 | 0 | 8.123 | 232 | 0.399 | 0.457 | 100.0% | 100.0% | 0 | 2 |
| cfgpipe | atdd | 2 | 0.0% | no | 41 | 0 | 7.251 | 177 | 0.337 | 0.396 | 100.0% | 100.0% | 0 | 1 |
| cfgpipe | baseline | 1 | 0.0% | no | 50 | 0 | 2.435 | 57 | 0.352 | 0.353 | — | — | — | — |
| cfgpipe | baseline | 2 | 0.0% | no | 52 | 0 | 2.330 | 59 | 0.518 | 0.451 | — | — | — | — |
| circuit_eval | atdd | 1 | 50.0% | no | 3 | 0 | 11.291 | 236 | 0.841 | 0.275 | 100.0% | 100.0% | 0 | 0 |
| circuit_eval | atdd | 2 | 50.0% | no | 3 | 0 | 10.619 | 190 | 0.807 | 0.218 | 100.0% | 100.0% | 0 | 0 |
| circuit_eval | baseline | 1 | 87.5% | no | 0 | 0 | 6.386 | 100 | 0.840 | 0.299 | — | — | — | — |
| circuit_eval | baseline | 2 | 0.0% | no | 15 | 0 | 6.747 | 93 | 0.798 | 0.215 | — | — | — | — |
| code_search | atdd | 1 | 40.0% | no | 11 | 0 | 5.740 | 121 | 0.778 | 0.539 | 100.0% | 100.0% | 0 | 0 |
| code_search | atdd | 2 | 40.0% | no | 2 | 0 | 7.487 | 149 | 0.788 | 0.315 | 100.0% | 100.0% | 0 | 0 |
| code_search | baseline | 1 | 40.0% | no | 5 | 0 | 3.472 | 61 | 0.703 | 0.557 | — | — | — | — |
| code_search | baseline | 2 | 40.0% | no | 8 | 0 | 3.092 | 57 | 0.805 | 0.373 | — | — | — | — |
| dag_execution | atdd | 1 | 0.0% | no | 4 | 0 | 4.396 | 83 | 0.729 | 0.375 | 100.0% | 100.0% | 0 | 0 |
| dag_execution | atdd | 2 | 0.0% | no | 2 | 0 | 4.741 | 98 | 0.688 | 0.428 | 100.0% | 100.0% | 0 | 0 |
| dag_execution | baseline | 1 | 0.0% | no | 15 | 0 | 3.207 | 61 | 0.798 | 0.295 | — | — | — | — |
| dag_execution | baseline | 2 | 0.0% | no | 12 | 0 | 3.147 | 63 | 0.767 | 0.289 | — | — | — | — |
| database_migration | atdd | 1 | 20.0% | no | 12 | 1 | 6.136 | 127 | 0.666 | 0.524 | 100.0% | 100.0% | 0 | 0 |
| database_migration | atdd | 2 | 20.0% | no | 20 | 1 | 7.002 | 135 | 0.668 | 0.531 | 100.0% | 100.0% | 0 | 0 |
| database_migration | baseline | 1 | 20.0% | no | 13 | 1 | 3.693 | 69 | 0.730 | 0.350 | — | — | — | — |
| database_migration | baseline | 2 | 20.0% | no | 43 | 1 | 4.086 | 63 | 0.751 | 0.327 | — | — | — | — |
| datagate | atdd | 1 | 0.0% | no | 44 | 0 | 7.587 | 187 | 0.399 | 0.307 | 100.0% | 100.0% | 0 | 0 |
| datagate | atdd | 2 | 0.0% | no | 44 | 0 | 7.668 | 186 | 0.577 | 0.262 | 100.0% | 100.0% | 0 | 0 |
| datagate | baseline | 1 | 0.0% | no | 56 | 0 | 2.989 | 73 | 0.703 | 0.236 | — | — | — | — |
| datagate | baseline | 2 | 0.0% | no | 95 | 0 | 2.894 | 58 | 0.590 | 0.250 | — | — | — | — |
| dynamic_buffer | atdd | 1 | 25.0% | no | 26 | 0 | 12.383 | 140 | 0.836 | 0.171 | 100.0% | 100.0% | 0 | 0 |
| dynamic_buffer | atdd | 2 | 0.0% | no | 48 | 0 | 11.607 | 147 | 0.718 | 0.267 | 100.0% | 100.0% | 1 | 0 |
| dynamic_buffer | baseline | 1 | 0.0% | no | 26 | 0 | 15.657 | 157 | 0.838 | 0.281 | — | — | — | — |
| dynamic_buffer | baseline | 2 | 25.0% | no | 12 | 0 | 14.661 | 152 | 0.878 | 0.191 | — | — | — | — |
| dynamic_config_service_api | atdd | 1 | 0.0% | no | 6 | 4 | 8.860 | 126 | 0.666 | 0.395 | 75.0% | 100.0% | 0 | 1 |
| dynamic_config_service_api | atdd | 2 | 0.0% | no | 4 | 0 | 9.037 | 119 | 0.722 | 0.337 | 75.0% | 100.0% | 0 | 1 |
| dynamic_config_service_api | baseline | 1 | 0.0% | no | 6 | 4 | 4.912 | 51 | 0.710 | 0.405 | — | — | — | — |
| dynamic_config_service_api | baseline | 2 | 0.0% | no | 2 | 0 | 5.078 | 28 | 0.622 | 0.400 | — | — | — | — |
| env_manager | atdd | 1 | 0.0% | no | 14 | 0 | 6.262 | 111 | 0.770 | 0.501 | 100.0% | 100.0% | 0 | 0 |
| env_manager | atdd | 2 | 0.0% | no | 37 | 0 | 6.347 | 112 | 0.856 | 0.395 | 100.0% | 100.0% | 0 | 0 |
| env_manager | baseline | 1 | 0.0% | no | 38 | 0 | 2.658 | 67 | 0.854 | 0.393 | — | — | — | — |
| env_manager | baseline | 2 | 0.0% | no | 26 | 0 | 2.273 | 40 | 0.776 | 0.382 | — | — | — | — |
| etl_pipeline | atdd | 1 | 0.0% | no | 8 | 0 | 4.536 | 98 | 0.397 | 0.459 | 100.0% | 100.0% | 0 | 0 |
| etl_pipeline | atdd | 2 | 0.0% | no | 8 | 0 | 4.506 | 112 | 0.466 | 0.480 | 100.0% | 100.0% | 0 | 0 |
| etl_pipeline | baseline | 1 | 0.0% | no | 12 | 0 | 2.438 | 46 | 0.757 | 0.445 | — | — | — | — |
| etl_pipeline | baseline | 2 | 40.0% | no | 4 | 0 | 2.121 | 44 | 0.739 | 0.429 | — | — | — | — |
| eve_industry | atdd | 1 | 50.0% | no | 10 | 0 | 6.905 | 144 | 0.670 | 0.145 | 100.0% | 100.0% | 0 | 0 |
| eve_industry | atdd | 2 | 16.7% | no | 23 | 0 | 7.770 | 158 | 0.665 | 0.325 | 100.0% | 100.0% | 0 | 0 |
| eve_industry | baseline | 1 | 33.3% | no | 17 | 0 | 3.524 | 64 | 0.672 | 0.263 | — | — | — | — |
| eve_industry | baseline | 2 | 50.0% | no | 10 | 0 | 3.129 | 62 | 0.655 | 0.172 | — | — | — | — |
| eve_jump_planner | atdd | 1 | 0.0% | no | 7 | 0 | 3.123 | 80 | 0.623 | 0.311 | 100.0% | 100.0% | 0 | 0 |
| eve_jump_planner | atdd | 2 | 0.0% | no | 21 | 0 | 3.710 | 105 | 0.644 | 0.334 | 100.0% | 100.0% | 0 | 0 |
| eve_jump_planner | baseline | 1 | 0.0% | no | 21 | 0 | 1.865 | 24 | 0.708 | 0.146 | — | — | — | — |
| eve_jump_planner | baseline | 2 | 0.0% | no | 21 | 0 | 1.406 | 44 | 0.789 | 0.170 | — | — | — | — |
| eve_market_tools | atdd | 1 | 0.0% | no | 45 | 0 | 7.405 | 108 | 0.802 | 0.418 | 100.0% | 100.0% | 0 | 0 |
| eve_market_tools | atdd | 2 | 0.0% | no | 36 | 0 | 7.964 | 114 | 0.847 | 0.395 | 75.0% | 100.0% | 0 | 0 |
| eve_market_tools | baseline | 1 | 0.0% | no | 65 | 0 | 3.764 | 40 | 0.745 | 0.385 | — | — | — | — |
| eve_market_tools | baseline | 2 | 0.0% | no | 31 | 0 | 3.288 | 34 | 0.841 | 0.374 | — | — | — | — |
| eve_route_planner | atdd | 1 | 33.3% | no | 4 | 0 | 4.327 | 78 | 0.737 | 0.164 | 100.0% | 100.0% | 0 | 0 |
| eve_route_planner | atdd | 2 | 33.3% | no | 3 | 0 | 4.172 | 76 | 0.647 | 0.238 | 100.0% | 100.0% | 0 | 0 |
| eve_route_planner | baseline | 1 | 33.3% | no | 5 | 0 | 1.654 | 26 | 0.813 | 0.360 | — | — | — | — |
| eve_route_planner | baseline | 2 | 33.3% | no | 3 | 0 | 1.792 | 26 | 0.813 | 0.207 | — | — | — | — |
| execution_server | atdd | 1 | 0.0% | no | 15 | 0 | 5.162 | 127 | 0.675 | 0.368 | 100.0% | 100.0% | 0 | 0 |
| execution_server | atdd | 2 | 0.0% | no | 13 | 0 | 5.637 | 114 | 0.670 | 0.459 | 83.3% | 100.0% | 0 | 0 |
| execution_server | baseline | 1 | 0.0% | no | 14 | 0 | 2.165 | 59 | 0.646 | 0.426 | — | — | — | — |
| execution_server | baseline | 2 | 0.0% | no | 12 | 0 | 2.619 | 64 | 0.775 | 0.530 | — | — | — | — |
| file_backup | atdd | 1 | 0.0% | no | 40 | 0 | 3.654 | 94 | 0.786 | 0.457 | 100.0% | 100.0% | 0 | 0 |
| file_backup | atdd | 2 | 0.0% | no | 40 | 0 | 3.948 | 83 | 0.678 | 0.322 | 100.0% | 100.0% | 0 | 0 |
| file_backup | baseline | 1 | 0.0% | no | 27 | 0 | 1.548 | 43 | 0.660 | 0.319 | — | — | — | — |
| file_backup | baseline | 2 | 0.0% | no | 99 | 36 | 1.562 | 35 | 0.743 | 0.330 | — | — | — | — |
| file_merger | atdd | 1 | 0.0% | no | 40 | 0 | 6.748 | 119 | 0.681 | 0.336 | 100.0% | 100.0% | 0 | 0 |
| file_merger | atdd | 2 | 0.0% | no | 10 | 0 | 5.578 | 114 | 0.697 | 0.394 | 100.0% | 100.0% | 0 | 0 |
| file_merger | baseline | 1 | 0.0% | no | 7 | 0 | 3.212 | 55 | 0.846 | 0.534 | — | — | — | — |
| file_merger | baseline | 2 | 0.0% | no | 7 | 0 | 3.500 | 74 | 0.680 | 0.244 | — | — | — | — |
| file_query_tool | atdd | 1 | 0.0% | no | 27 | 0 | 8.153 | 179 | 0.729 | 0.407 | 100.0% | 100.0% | 0 | 0 |
| file_query_tool | atdd | 2 | 0.0% | no | 12 | 0 | 7.512 | 173 | 0.783 | 0.304 | 100.0% | 100.0% | 0 | 0 |
| file_query_tool | baseline | 1 | 20.0% | no | 6 | 0 | 5.053 | 71 | 0.830 | 0.311 | — | — | — | — |
| file_query_tool | baseline | 2 | 20.0% | no | 10 | 1 | 4.718 | 63 | 0.867 | 0.293 | — | — | — | — |
| forge | atdd | 1 | 0.0% | no | 92 | 0 | 6.844 | 167 | 0.731 | 0.506 | 100.0% | 100.0% | 0 | 0 |
| forge | atdd | 2 | 0.0% | no | 91 | 0 | 7.031 | 184 | 0.526 | 0.408 | 100.0% | 100.0% | 0 | 0 |
| forge | baseline | 1 | 0.0% | no | 77 | 0 | 2.871 | 68 | 0.775 | 0.437 | — | — | — | — |
| forge | baseline | 2 | 0.0% | no | 94 | 0 | 2.911 | 74 | 0.517 | 0.467 | — | — | — | — |
| l2m | atdd | 1 | 20.0% | no | 0 | 0 | 3.910 | 94 | 0.335 | 0.218 | 100.0% | 100.0% | 0 | 0 |
| l2m | atdd | 2 | 20.0% | no | 0 | 0 | 3.839 | 85 | 0.354 | 0.215 | 100.0% | 100.0% | 1 | 0 |
| l2m | baseline | 1 | 20.0% | no | 0 | 0 | 1.656 | 40 | 0.578 | 0.130 | — | — | — | — |
| l2m | baseline | 2 | 20.0% | no | 0 | 0 | 1.851 | 38 | 0.440 | 0.136 | — | — | — | — |
| layered_config_synthesizer | atdd | 1 | 0.0% | no | 69 | 0 | 5.136 | 97 | 0.650 | 0.281 | 100.0% | 100.0% | 0 | 1 |
| layered_config_synthesizer | atdd | 2 | 0.0% | no | 66 | 1 | 5.287 | 92 | 0.583 | 0.366 | 100.0% | 100.0% | 0 | 1 |
| layered_config_synthesizer | baseline | 1 | 0.0% | no | 68 | 0 | 2.136 | 52 | 0.726 | 0.292 | — | — | — | — |
| layered_config_synthesizer | baseline | 2 | 0.0% | no | 83 | 17 | 2.106 | 42 | 0.693 | 0.303 | — | — | — | — |
| log_query | atdd | 1 | 40.0% | no | 2 | 0 | 6.868 | 132 | 0.683 | 0.275 | 100.0% | 100.0% | 0 | 0 |
| log_query | atdd | 2 | 40.0% | no | 2 | 0 | 7.059 | 141 | 0.684 | 0.436 | 100.0% | 100.0% | 0 | 0 |
| log_query | baseline | 1 | 20.0% | no | 9 | 4 | 3.423 | 46 | 0.703 | 0.224 | — | — | — | — |
| log_query | baseline | 2 | 20.0% | no | 6 | 1 | 3.241 | 60 | 0.748 | 0.169 | — | — | — | — |
| meshctl | atdd | 1 | 0.0% | no | 308 | 0 | 9.448 | 180 | 0.735 | 0.547 | 100.0% | 100.0% | 0 | 0 |
| meshctl | atdd | 2 | 0.0% | no | 42 | 0 | 9.407 | 215 | 0.644 | 0.494 | 100.0% | 100.0% | 0 | 0 |
| meshctl | baseline | 1 | 0.0% | no | 41 | 0 | 4.517 | 90 | 0.776 | 0.430 | — | — | — | — |
| meshctl | baseline | 2 | 0.0% | no | 39 | 0 | 4.856 | 92 | 0.694 | 0.520 | — | — | — | — |
| metric_transform_lang | atdd | 1 | 20.0% | no | 55 | 46 | 10.384 | 161 | 0.788 | 0.627 | 100.0% | 100.0% | 0 | 0 |
| metric_transform_lang | atdd | 2 | 40.0% | no | 49 | 46 | 10.737 | 175 | 0.860 | 0.634 | 100.0% | 100.0% | 0 | 0 |
| metric_transform_lang | baseline | 1 | 40.0% | no | 50 | 46 | 6.566 | 106 | 0.816 | 0.309 | — | — | — | — |
| metric_transform_lang | baseline | 2 | 20.0% | no | 50 | 46 | 6.955 | 118 | 0.837 | 0.379 | — | — | — | — |
| migrate_configs | atdd | 1 | 0.0% | no | 24 | 0 | 6.082 | 120 | 0.592 | 0.354 | 100.0% | 100.0% | 0 | 0 |
| migrate_configs | atdd | 2 | 0.0% | no | 28 | 0 | 5.685 | 110 | 0.481 | 0.279 | 100.0% | 100.0% | 0 | 0 |
| migrate_configs | baseline | 1 | 0.0% | no | 27 | 0 | 3.750 | 69 | 0.754 | 0.384 | — | — | — | — |
| migrate_configs | baseline | 2 | 0.0% | no | 27 | 0 | 3.801 | 47 | 0.695 | 0.235 | — | — | — | — |
| mocked_http | atdd | 1 | 0.0% | no | 80 | 1 | 15.665 | 229 | 0.651 | 0.346 | 100.0% | 100.0% | 3 | 0 |
| mocked_http | atdd | 2 | 0.0% | no | 100 | 0 | 14.602 | 279 | 0.554 | 0.297 | 100.0% | 100.0% | 0 | 0 |
| mocked_http | baseline | 1 | 0.0% | no | 81 | 0 | 7.988 | 106 | 0.684 | 0.352 | — | — | — | — |
| mocked_http | baseline | 2 | 0.0% | no | 70 | 0 | 8.662 | 148 | 0.680 | 0.383 | — | — | — | — |
| mvvault | atdd | 1 | 0.0% | no | 14 | 0 | 10.228 | 166 | 0.611 | 0.437 | 100.0% | 100.0% | 0 | 0 |
| mvvault | atdd | 2 | 0.0% | no | 12 | 0 | 9.378 | 192 | 0.602 | 0.424 | 100.0% | 100.0% | 0 | 0 |
| mvvault | baseline | 1 | 0.0% | no | 17 | 0 | 3.480 | 83 | 0.689 | 0.583 | — | — | — | — |
| mvvault | baseline | 2 | 0.0% | no | 19 | 0 | 3.454 | 74 | 0.659 | 0.419 | — | — | — | — |
| pwd_manager | atdd | 1 | 0.0% | no | 161 | 0 | 6.353 | 123 | 0.249 | 0.195 | 100.0% | 100.0% | 0 | 0 |
| pwd_manager | atdd | 2 | 0.0% | no | 169 | 2 | 6.111 | 143 | 0.480 | 0.184 | 100.0% | 100.0% | 0 | 0 |
| pwd_manager | baseline | 1 | 0.0% | no | 145 | 0 | 2.691 | 77 | 0.468 | 0.171 | — | — | — | — |
| pwd_manager | baseline | 2 | 0.0% | no | 158 | 0 | 2.510 | 72 | 0.446 | 0.198 | — | — | — | — |
| recli | atdd | 1 | 0.0% | no | 189 | 41 | 10.531 | 199 | 0.544 | 0.338 | 100.0% | 100.0% | 0 | 0 |
| recli | atdd | 2 | 0.0% | no | 164 | 22 | 10.124 | 208 | 0.519 | 0.181 | 100.0% | 100.0% | 0 | 0 |
| recli | baseline | 1 | 0.0% | no | 207 | 34 | 8.777 | 109 | 0.595 | 0.185 | — | — | — | — |
| recli | baseline | 2 | 0.0% | no | 182 | 39 | 7.666 | 128 | 0.527 | 0.191 | — | — | — | — |
| rejector | atdd | 1 | 20.0% | no | 6 | 1 | 9.898 | 192 | 0.802 | 0.449 | 100.0% | 80.0% | 0 | 0 |
| rejector | atdd | 2 | 0.0% | no | 16 | 1 | 10.776 | 221 | 0.769 | 0.558 | 100.0% | 100.0% | 0 | 0 |
| rejector | baseline | 1 | 20.0% | no | 6 | 0 | 5.166 | 101 | 0.730 | 0.525 | — | — | — | — |
| rejector | baseline | 2 | 20.0% | no | 8 | 1 | 4.694 | 74 | 0.857 | 0.457 | — | — | — | — |
| sheeteval | atdd | 1 | 28.6% | no | 25 | 0 | 10.486 | 227 | 0.612 | 0.356 | 100.0% | 100.0% | 0 | 0 |
| sheeteval | atdd | 2 | 14.3% | no | 35 | 0 | 9.245 | 176 | 0.713 | 0.271 | 100.0% | 100.0% | 0 | 0 |
| sheeteval | baseline | 1 | 0.0% | no | 37 | 0 | 4.374 | 88 | 0.659 | 0.368 | — | — | — | — |
| sheeteval | baseline | 2 | 14.3% | no | 31 | 0 | 4.037 | 88 | 0.693 | 0.291 | — | — | — | — |
| sith | atdd | 1 | 0.0% | no | 44 | 0 | 11.506 | 199 | 0.798 | 0.268 | 100.0% | 100.0% | 0 | 0 |
| sith | atdd | 2 | 0.0% | no | 55 | 0 | 11.400 | 172 | 0.780 | 0.395 | 100.0% | 100.0% | 0 | 0 |
| sith | baseline | 1 | 16.7% | no | 26 | 0 | 12.880 | 157 | 0.840 | 0.335 | — | — | — | — |
| sith | baseline | 2 | 16.7% | no | 39 | 0 | 11.205 | 167 | 0.842 | 0.393 | — | — | — | — |
| textdrop | atdd | 1 | 16.7% | no | 15 | 0 | 6.555 | 118 | 0.534 | 0.226 | 100.0% | 100.0% | 0 | 1 |
| textdrop | atdd | 2 | 16.7% | no | 8 | 0 | 6.048 | 141 | 0.438 | 0.236 | 100.0% | 100.0% | 0 | 0 |
| textdrop | baseline | 1 | 16.7% | no | 34 | 0 | 2.988 | 51 | 0.591 | 0.212 | — | — | — | — |
| textdrop | baseline | 2 | 16.7% | no | 23 | 0 | 3.172 | 65 | 0.429 | 0.297 | — | — | — | — |
| trajectory_api | atdd | 1 | 0.0% | no | 77 | 0 | 8.403 | 163 | 0.688 | 0.361 | 100.0% | 100.0% | 0 | 0 |
| trajectory_api | atdd | 2 | 0.0% | no | 22 | 0 | 8.723 | 163 | 0.750 | 0.355 | 100.0% | 100.0% | 0 | 0 |
| trajectory_api | baseline | 1 | 0.0% | no | 29 | 0 | 3.976 | 52 | 0.678 | 0.375 | — | — | — | — |
| trajectory_api | baseline | 2 | 0.0% | no | 29 | 0 | 4.476 | 53 | 0.732 | 0.402 | — | — | — | — |
| xjq | atdd | 1 | 40.0% | no | 2 | 0 | 2.918 | 88 | 0.708 | 0.538 | 100.0% | 100.0% | 0 | 1 |
| xjq | atdd | 2 | 100.0% | yes | 0 | 0 | 3.142 | 91 | 0.577 | 0.455 | 100.0% | 100.0% | 0 | 1 |
| xjq | baseline | 1 | 20.0% | no | 5 | 0 | 1.190 | 41 | 0.661 | 0.617 | — | — | — | — |
| xjq | baseline | 2 | 20.0% | no | 10 | 0 | 1.123 | 42 | 0.566 | 0.427 | — | — | — | — |

## Checkpoints

| problem | arm | rep | cp | strict | isolated | core | earlier-test failures | breakages | agent status | RED | GREEN | tokens out | est. USD | erosion | verbosity |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| cfgpipe | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 17170 | 0.781 | 0.378 | 0.354 |
| cfgpipe | atdd | 1 | 2 | no | no | yes | 3 | 0 | success | red_behavioral | green | 20634 | 0.959 | 0.481 | 0.451 |
| cfgpipe | atdd | 1 | 3 | no | no | yes | 8 | 0 | success | red_behavioral | green | 22893 | 1.313 | 0.178 | 0.415 |
| cfgpipe | atdd | 1 | 4 | no | no | yes | 12 | 0 | success | red_behavioral | green | 42423 | 1.852 | 0.484 | 0.524 |
| cfgpipe | atdd | 1 | 5 | no | yes | yes | 15 | 0 | success | red_behavioral | green | 31512 | 1.907 | 0.435 | 0.507 |
| cfgpipe | atdd | 1 | 6 | no | no | yes | 15 | 0 | success | red_behavioral | green | 20578 | 1.311 | 0.438 | 0.491 |
| cfgpipe | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 14056 | 0.654 | 0.000 | 0.314 |
| cfgpipe | atdd | 2 | 2 | no | no | yes | 1 | 0 | success | red_behavioral | green | 16630 | 0.788 | 0.411 | 0.452 |
| cfgpipe | atdd | 2 | 3 | no | no | yes | 5 | 0 | success | red_behavioral | green | 19220 | 1.007 | 0.311 | 0.441 |
| cfgpipe | atdd | 2 | 4 | no | no | yes | 11 | 0 | success | red_behavioral | green | 37340 | 1.870 | 0.444 | 0.398 |
| cfgpipe | atdd | 2 | 5 | no | yes | yes | 12 | 0 | success | red_behavioral | green | 30637 | 1.855 | 0.427 | 0.385 |
| cfgpipe | atdd | 2 | 6 | no | yes | yes | 12 | 0 | success | red_behavioral | green | 18244 | 1.075 | 0.429 | 0.388 |
| cfgpipe | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 5231 | 0.192 | 0.000 | 0.321 |
| cfgpipe | baseline | 1 | 2 | no | no | yes | 4 | 0 | success | — | — | 10345 | 0.403 | 0.371 | 0.402 |
| cfgpipe | baseline | 1 | 3 | no | no | yes | 8 | 0 | success | — | — | 6136 | 0.272 | 0.190 | 0.287 |
| cfgpipe | baseline | 1 | 4 | no | no | yes | 12 | 0 | success | — | — | 18015 | 0.618 | 0.539 | 0.365 |
| cfgpipe | baseline | 1 | 5 | no | yes | yes | 13 | 0 | success | — | — | 10246 | 0.455 | 0.477 | 0.356 |
| cfgpipe | baseline | 1 | 6 | no | yes | yes | 13 | 0 | success | — | — | 11046 | 0.494 | 0.537 | 0.385 |
| cfgpipe | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 4719 | 0.194 | 0.524 | 0.385 |
| cfgpipe | baseline | 2 | 2 | no | no | yes | 4 | 0 | success | — | — | 8245 | 0.332 | 0.558 | 0.489 |
| cfgpipe | baseline | 2 | 3 | no | no | yes | 8 | 0 | success | — | — | 7599 | 0.341 | 0.353 | 0.458 |
| cfgpipe | baseline | 2 | 4 | no | no | yes | 12 | 0 | success | — | — | 17968 | 0.664 | 0.546 | 0.443 |
| cfgpipe | baseline | 2 | 5 | no | yes | yes | 14 | 0 | success | — | — | 9432 | 0.441 | 0.571 | 0.468 |
| cfgpipe | baseline | 2 | 6 | no | no | yes | 14 | 0 | success | — | — | 6390 | 0.358 | 0.555 | 0.460 |
| circuit_eval | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 19186 | 0.796 | 0.832 | 0.195 |
| circuit_eval | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17229 | 0.872 | 0.789 | 0.220 |
| circuit_eval | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 29757 | 1.549 | 0.853 | 0.234 |
| circuit_eval | atdd | 1 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 21107 | 1.020 | 0.858 | 0.288 |
| circuit_eval | atdd | 1 | 5 | no | no | yes | 0 | 0 | success | red_behavioral | green | 27614 | 1.349 | 0.866 | 0.328 |
| circuit_eval | atdd | 1 | 6 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 28410 | 1.298 | 0.843 | 0.310 |
| circuit_eval | atdd | 1 | 7 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 32659 | 1.564 | 0.859 | 0.308 |
| circuit_eval | atdd | 1 | 8 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 68266 | 2.843 | 0.830 | 0.316 |
| circuit_eval | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 24241 | 0.914 | 0.817 | 0.177 |
| circuit_eval | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 15706 | 0.785 | 0.759 | 0.177 |
| circuit_eval | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 40297 | 1.750 | 0.829 | 0.197 |
| circuit_eval | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17590 | 0.987 | 0.830 | 0.220 |
| circuit_eval | atdd | 2 | 5 | no | no | yes | 0 | 0 | success | red_behavioral | green | 30906 | 1.405 | 0.813 | 0.229 |
| circuit_eval | atdd | 2 | 6 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 21121 | 1.215 | 0.791 | 0.234 |
| circuit_eval | atdd | 2 | 7 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 27816 | 1.328 | 0.828 | 0.248 |
| circuit_eval | atdd | 2 | 8 | no | no | no | 1 | 0 | success | red_behavioral | green | 54456 | 2.234 | 0.792 | 0.261 |
| circuit_eval | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 11013 | 0.397 | 0.877 | 0.256 |
| circuit_eval | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 9686 | 0.413 | 0.833 | 0.223 |
| circuit_eval | baseline | 1 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 16658 | 0.676 | 0.857 | 0.275 |
| circuit_eval | baseline | 1 | 4 | yes | yes | yes | 0 | 0 | success | — | — | 8850 | 0.503 | 0.825 | 0.313 |
| circuit_eval | baseline | 1 | 5 | yes | yes | yes | 0 | 0 | success | — | — | 13327 | 0.651 | 0.835 | 0.348 |
| circuit_eval | baseline | 1 | 6 | yes | yes | yes | 0 | 0 | success | — | — | 10725 | 0.659 | 0.821 | 0.331 |
| circuit_eval | baseline | 1 | 7 | yes | yes | yes | 0 | 0 | success | — | — | 15630 | 0.798 | 0.832 | 0.317 |
| circuit_eval | baseline | 1 | 8 | no | no | no | 0 | 0 | success | — | — | 53342 | 2.290 | 0.841 | 0.329 |
| circuit_eval | baseline | 2 | 1 | no | no | no | 0 | 0 | success | — | — | 12101 | 0.428 | 0.806 | 0.156 |
| circuit_eval | baseline | 2 | 2 | no | no | no | 1 | 0 | success | — | — | 9673 | 0.424 | 0.755 | 0.134 |
| circuit_eval | baseline | 2 | 3 | no | yes | yes | 2 | 0 | success | — | — | 16879 | 0.753 | 0.797 | 0.168 |
| circuit_eval | baseline | 2 | 4 | no | yes | yes | 2 | 0 | success | — | — | 12784 | 0.634 | 0.785 | 0.192 |
| circuit_eval | baseline | 2 | 5 | no | yes | yes | 2 | 0 | success | — | — | 13244 | 0.671 | 0.828 | 0.270 |
| circuit_eval | baseline | 2 | 6 | no | no | yes | 2 | 0 | success | — | — | 8709 | 0.570 | 0.806 | 0.270 |
| circuit_eval | baseline | 2 | 7 | no | yes | yes | 3 | 0 | success | — | — | 16072 | 0.861 | 0.819 | 0.256 |
| circuit_eval | baseline | 2 | 8 | no | no | no | 3 | 0 | success | — | — | 1332 | 2.407 | 0.791 | 0.277 |
| code_search | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 13905 | 0.596 | 0.866 | 0.801 |
| code_search | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 12774 | 0.705 | 0.867 | 0.775 |
| code_search | atdd | 1 | 3 | no | no | no | 0 | 0 | success | red_behavioral | green | 31725 | 1.348 | 0.650 | 0.423 |
| code_search | atdd | 1 | 4 | no | no | no | 5 | 0 | success | red_behavioral | green | 28420 | 1.298 | 0.718 | 0.398 |
| code_search | atdd | 1 | 5 | no | no | yes | 6 | 0 | success | red_behavioral | green | 38555 | 1.792 | 0.787 | 0.297 |
| code_search | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 13706 | 0.605 | 0.567 | 0.394 |
| code_search | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 11036 | 0.598 | 0.567 | 0.385 |
| code_search | atdd | 2 | 3 | no | no | no | 0 | 0 | success | red_behavioral | green | 51719 | 1.993 | 0.948 | 0.267 |
| code_search | atdd | 2 | 4 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 49560 | 2.087 | 0.929 | 0.280 |
| code_search | atdd | 2 | 5 | no | no | yes | 1 | 0 | success | red_behavioral | green | 45289 | 2.205 | 0.927 | 0.248 |
| code_search | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 3529 | 0.152 | 0.647 | 0.833 |
| code_search | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 2066 | 0.125 | 0.647 | 0.803 |
| code_search | baseline | 1 | 3 | no | no | no | 0 | 0 | success | — | — | 20613 | 0.773 | 0.645 | 0.398 |
| code_search | baseline | 1 | 4 | no | no | no | 2 | 0 | success | — | — | 22463 | 0.866 | 0.778 | 0.396 |
| code_search | baseline | 1 | 5 | no | no | yes | 3 | 0 | success | — | — | 38782 | 1.557 | 0.797 | 0.356 |
| code_search | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 3816 | 0.162 | 0.813 | 0.447 |
| code_search | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 3164 | 0.163 | 0.813 | 0.416 |
| code_search | baseline | 2 | 3 | no | no | no | 0 | 0 | success | — | — | 18139 | 0.668 | 0.706 | 0.226 |
| code_search | baseline | 2 | 4 | no | no | no | 3 | 0 | success | — | — | 22072 | 0.835 | 0.816 | 0.414 |
| code_search | baseline | 2 | 5 | no | no | yes | 5 | 0 | success | — | — | 29474 | 1.265 | 0.875 | 0.362 |
| dag_execution | atdd | 1 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 45269 | 1.658 | 0.749 | 0.388 |
| dag_execution | atdd | 1 | 2 | no | no | no | 2 | 0 | success | red_behavioral | green | 28822 | 1.453 | 0.735 | 0.369 |
| dag_execution | atdd | 1 | 3 | no | no | no | 2 | 0 | success | red_behavioral | green | 21112 | 1.285 | 0.703 | 0.368 |
| dag_execution | atdd | 2 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 58010 | 2.124 | 0.669 | 0.434 |
| dag_execution | atdd | 2 | 2 | no | no | no | 1 | 0 | success | red_behavioral | green | 27774 | 1.342 | 0.697 | 0.432 |
| dag_execution | atdd | 2 | 3 | no | no | no | 1 | 0 | success | red_behavioral | green | 20893 | 1.275 | 0.699 | 0.417 |
| dag_execution | baseline | 1 | 1 | no | no | no | 0 | 0 | success | — | — | 43623 | 1.434 | 0.799 | 0.299 |
| dag_execution | baseline | 1 | 2 | no | no | no | 7 | 0 | success | — | — | 17761 | 0.822 | 0.799 | 0.296 |
| dag_execution | baseline | 1 | 3 | no | yes | yes | 8 | 0 | success | — | — | 16024 | 0.951 | 0.797 | 0.289 |
| dag_execution | baseline | 2 | 1 | no | no | no | 0 | 0 | success | — | — | 42888 | 1.410 | 0.758 | 0.277 |
| dag_execution | baseline | 2 | 2 | no | no | no | 6 | 0 | success | — | — | 18662 | 0.867 | 0.767 | 0.301 |
| dag_execution | baseline | 2 | 3 | no | yes | yes | 6 | 0 | success | — | — | 15329 | 0.870 | 0.776 | 0.289 |
| database_migration | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 16256 | 0.690 | 0.630 | 0.664 |
| database_migration | atdd | 1 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 18308 | 0.898 | 0.737 | 0.589 |
| database_migration | atdd | 1 | 3 | no | yes | yes | 3 | 1 | success | red_behavioral | green | 34080 | 1.574 | 0.666 | 0.516 |
| database_migration | atdd | 1 | 4 | no | no | no | 3 | 0 | success | red_behavioral | green | 33358 | 1.608 | 0.663 | 0.454 |
| database_migration | atdd | 1 | 5 | no | no | no | 6 | 0 | success | red_behavioral | green | 25333 | 1.366 | 0.635 | 0.398 |
| database_migration | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22673 | 0.994 | 0.615 | 0.584 |
| database_migration | atdd | 2 | 2 | no | no | no | 0 | 0 | success | red_behavioral | green | 19695 | 1.037 | 0.712 | 0.513 |
| database_migration | atdd | 2 | 3 | no | yes | yes | 5 | 1 | success | red_behavioral | green | 44878 | 1.947 | 0.618 | 0.482 |
| database_migration | atdd | 2 | 4 | no | no | no | 5 | 0 | success | red_behavioral | green | 36296 | 1.785 | 0.682 | 0.525 |
| database_migration | atdd | 2 | 5 | no | no | no | 10 | 0 | success | red_behavioral | green | 24709 | 1.240 | 0.715 | 0.550 |
| database_migration | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 11301 | 0.403 | 0.626 | 0.410 |
| database_migration | baseline | 1 | 2 | no | no | yes | 0 | 0 | success | — | — | 12504 | 0.510 | 0.713 | 0.359 |
| database_migration | baseline | 1 | 3 | no | yes | yes | 3 | 1 | success | — | — | 24372 | 0.959 | 0.715 | 0.331 |
| database_migration | baseline | 1 | 4 | no | no | no | 3 | 0 | success | — | — | 26829 | 1.162 | 0.800 | 0.332 |
| database_migration | baseline | 1 | 5 | no | no | no | 7 | 0 | success | — | — | 15291 | 0.660 | 0.798 | 0.319 |
| database_migration | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 9596 | 0.351 | 0.670 | 0.362 |
| database_migration | baseline | 2 | 2 | no | no | no | 0 | 0 | success | — | — | 8443 | 0.369 | 0.774 | 0.357 |
| database_migration | baseline | 2 | 3 | no | yes | yes | 13 | 1 | success | — | — | 26690 | 1.019 | 0.780 | 0.281 |
| database_migration | baseline | 2 | 4 | no | no | no | 13 | 0 | success | — | — | 26886 | 1.134 | 0.777 | 0.322 |
| database_migration | baseline | 2 | 5 | no | no | no | 17 | 0 | success | — | — | 24990 | 1.213 | 0.752 | 0.315 |
| datagate | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 9873 | 0.775 | 0.182 | 0.198 |
| datagate | atdd | 1 | 2 | no | no | no | 1 | 0 | success | red_behavioral | green | 20138 | 1.032 | 0.387 | 0.318 |
| datagate | atdd | 1 | 3 | no | no | yes | 4 | 0 | success | red_behavioral | green | 15961 | 0.867 | 0.411 | 0.332 |
| datagate | atdd | 1 | 4 | no | no | no | 5 | 0 | success | red_behavioral | green | 28951 | 1.321 | 0.491 | 0.334 |
| datagate | atdd | 1 | 5 | no | no | yes | 8 | 0 | success | red_behavioral | green | 13506 | 0.834 | 0.472 | 0.331 |
| datagate | atdd | 1 | 6 | no | yes | yes | 13 | 0 | success | red_behavioral | green | 17705 | 1.671 | 0.404 | 0.324 |
| datagate | atdd | 1 | 7 | no | no | yes | 13 | 0 | success | red_behavioral | green | 19611 | 1.086 | 0.445 | 0.313 |
| datagate | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 23845 | 1.087 | 0.454 | 0.235 |
| datagate | atdd | 2 | 2 | no | no | no | 1 | 0 | success | red_behavioral | green | 15481 | 0.801 | 0.520 | 0.311 |
| datagate | atdd | 2 | 3 | no | no | yes | 4 | 0 | success | red_behavioral | green | 15160 | 0.776 | 0.502 | 0.319 |
| datagate | atdd | 2 | 4 | no | no | no | 5 | 0 | success | red_behavioral | green | 33701 | 1.430 | 0.678 | 0.255 |
| datagate | atdd | 2 | 5 | no | no | yes | 8 | 0 | success | red_behavioral | green | 16051 | 0.939 | 0.665 | 0.255 |
| datagate | atdd | 2 | 6 | no | yes | yes | 13 | 0 | success | red_behavioral | green | 13431 | 1.462 | 0.600 | 0.232 |
| datagate | atdd | 2 | 7 | no | yes | yes | 13 | 0 | success | red_behavioral | green | 21064 | 1.173 | 0.620 | 0.230 |
| datagate | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 11702 | 0.418 | 0.627 | 0.211 |
| datagate | baseline | 1 | 2 | no | no | no | 2 | 0 | success | — | — | 6363 | 0.299 | 0.713 | 0.202 |
| datagate | baseline | 1 | 3 | no | no | yes | 5 | 0 | success | — | — | 6731 | 0.331 | 0.703 | 0.197 |
| datagate | baseline | 1 | 4 | no | no | no | 6 | 0 | success | — | — | 12068 | 0.487 | 0.725 | 0.284 |
| datagate | baseline | 1 | 5 | no | no | yes | 11 | 0 | success | — | — | 6134 | 0.346 | 0.737 | 0.280 |
| datagate | baseline | 1 | 6 | no | yes | yes | 16 | 0 | success | — | — | 15500 | 0.640 | 0.698 | 0.241 |
| datagate | baseline | 1 | 7 | no | no | yes | 16 | 0 | success | — | — | 8740 | 0.468 | 0.717 | 0.235 |
| datagate | baseline | 2 | 1 | no | no | no | 0 | 0 | success | — | — | 10566 | 0.373 | 0.332 | 0.224 |
| datagate | baseline | 2 | 2 | no | no | no | 7 | 0 | success | — | — | 4791 | 0.252 | 0.570 | 0.228 |
| datagate | baseline | 2 | 3 | no | no | yes | 10 | 0 | success | — | — | 5659 | 0.287 | 0.574 | 0.224 |
| datagate | baseline | 2 | 4 | no | no | no | 11 | 0 | success | — | — | 11668 | 0.478 | 0.672 | 0.265 |
| datagate | baseline | 2 | 5 | no | no | yes | 19 | 0 | success | — | — | 5782 | 0.339 | 0.684 | 0.262 |
| datagate | baseline | 2 | 6 | no | yes | yes | 24 | 0 | success | — | — | 120 | 0.698 | 0.632 | 0.274 |
| datagate | baseline | 2 | 7 | no | no | yes | 24 | 0 | success | — | — | 8564 | 0.468 | 0.666 | 0.271 |
| dynamic_buffer | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 56913 | 2.049 | 0.851 | 0.177 |
| dynamic_buffer | atdd | 1 | 2 | no | no | no | 0 | 0 | success | red_behavioral | green | 51052 | 2.302 | 0.826 | 0.173 |
| dynamic_buffer | atdd | 1 | 3 | no | no | yes | 8 | 0 | success | red_behavioral | green | 91865 | 3.461 | 0.817 | 0.165 |
| dynamic_buffer | atdd | 1 | 4 | no | no | no | 18 | 0 | success | red_behavioral | green | 77234 | 4.571 | 0.851 | 0.170 |
| dynamic_buffer | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 53122 | 1.885 | 0.675 | 0.274 |
| dynamic_buffer | atdd | 2 | 2 | no | no | no | 4 | 0 | success | red_behavioral | green | 55219 | 2.465 | 0.729 | 0.274 |
| dynamic_buffer | atdd | 2 | 3 | no | no | no | 14 | 0 | success | red_behavioral | green | 104096 | 4.108 | 0.718 | 0.269 |
| dynamic_buffer | atdd | 2 | 4 | no | no | no | 30 | 0 | success | red_behavioral | green | 72580 | 3.150 | 0.749 | 0.252 |
| dynamic_buffer | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 84359 | 2.915 | 0.822 | 0.302 |
| dynamic_buffer | baseline | 1 | 2 | no | no | no | 2 | 0 | success | — | — | 80629 | 3.575 | 0.839 | 0.276 |
| dynamic_buffer | baseline | 1 | 3 | no | no | yes | 8 | 0 | success | — | — | 126643 | 4.779 | 0.829 | 0.268 |
| dynamic_buffer | baseline | 1 | 4 | no | no | yes | 16 | 0 | success | — | — | 89024 | 4.388 | 0.860 | 0.277 |
| dynamic_buffer | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 76293 | 2.520 | 0.867 | 0.147 |
| dynamic_buffer | baseline | 2 | 2 | no | no | yes | 0 | 0 | success | — | — | 70770 | 2.896 | 0.887 | 0.202 |
| dynamic_buffer | baseline | 2 | 3 | no | no | yes | 4 | 0 | success | — | — | 99436 | 3.828 | 0.879 | 0.198 |
| dynamic_buffer | baseline | 2 | 4 | no | no | yes | 8 | 0 | success | — | — | 109757 | 5.417 | 0.880 | 0.217 |
| dynamic_config_service_api | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | setup_error | green | 18260 | 1.360 | 0.544 | 0.442 |
| dynamic_config_service_api | atdd | 1 | 2 | no | no | yes | 6 | 4 | success | red_behavioral | green | 39691 | 1.761 | 0.717 | 0.425 |
| dynamic_config_service_api | atdd | 1 | 3 | no | no | no | 0 | 0 | success | red_behavioral | green | 57231 | 2.835 | 0.658 | 0.380 |
| dynamic_config_service_api | atdd | 1 | 4 | no | no | no | 0 | 0 | success | red_behavioral | green | 66622 | 2.904 | 0.744 | 0.334 |
| dynamic_config_service_api | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | setup_error | green | 30945 | 1.223 | 0.618 | 0.284 |
| dynamic_config_service_api | atdd | 2 | 2 | no | no | yes | 4 | 0 | success | red_behavioral | green | 44804 | 1.910 | 0.781 | 0.386 |
| dynamic_config_service_api | atdd | 2 | 3 | no | no | no | 0 | 0 | success | red_behavioral | green | 61170 | 2.911 | 0.745 | 0.353 |
| dynamic_config_service_api | atdd | 2 | 4 | no | no | no | 0 | 0 | success | red_behavioral | green | 73161 | 2.994 | 0.743 | 0.326 |
| dynamic_config_service_api | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 99 | 0.607 | 0.698 | 0.458 |
| dynamic_config_service_api | baseline | 1 | 2 | no | yes | yes | 6 | 4 | success | — | — | 22244 | 0.889 | 0.727 | 0.420 |
| dynamic_config_service_api | baseline | 1 | 3 | no | no | no | 0 | 0 | success | — | — | 21893 | 0.975 | 0.688 | 0.366 |
| dynamic_config_service_api | baseline | 1 | 4 | no | no | no | 0 | 0 | success | — | — | 68319 | 2.441 | 0.729 | 0.374 |
| dynamic_config_service_api | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 16402 | 0.567 | 0.515 | 0.415 |
| dynamic_config_service_api | baseline | 2 | 2 | no | yes | yes | 2 | 0 | success | — | — | 24542 | 0.921 | 0.638 | 0.433 |
| dynamic_config_service_api | baseline | 2 | 3 | no | no | no | 0 | 0 | success | — | — | 21708 | 0.949 | 0.606 | 0.383 |
| dynamic_config_service_api | baseline | 2 | 4 | no | no | no | 0 | 0 | success | — | — | 173 | 2.640 | 0.730 | 0.368 |
| env_manager | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 22557 | 0.942 | 0.708 | 0.481 |
| env_manager | atdd | 1 | 2 | no | yes | yes | 3 | 0 | success | red_behavioral | green | 24395 | 1.247 | 0.790 | 0.504 |
| env_manager | atdd | 1 | 3 | no | yes | yes | 3 | 0 | success | red_behavioral | green | 24974 | 1.259 | 0.831 | 0.540 |
| env_manager | atdd | 1 | 4 | no | no | yes | 3 | 0 | success | red_behavioral | green | 20681 | 1.085 | 0.801 | 0.509 |
| env_manager | atdd | 1 | 5 | no | no | yes | 5 | 0 | success | red_behavioral | green | 36749 | 1.730 | 0.722 | 0.472 |
| env_manager | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 16208 | 0.706 | 0.905 | 0.418 |
| env_manager | atdd | 2 | 2 | no | no | yes | 8 | 0 | success | red_behavioral | green | 25122 | 1.308 | 0.878 | 0.355 |
| env_manager | atdd | 2 | 3 | no | yes | yes | 9 | 0 | success | red_behavioral | green | 23285 | 1.203 | 0.857 | 0.395 |
| env_manager | atdd | 2 | 4 | no | no | yes | 9 | 0 | success | red_behavioral | green | 21187 | 1.164 | 0.831 | 0.416 |
| env_manager | atdd | 2 | 5 | no | no | yes | 11 | 0 | success | red_behavioral | green | 41138 | 1.965 | 0.808 | 0.393 |
| env_manager | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 8980 | 0.345 | 0.836 | 0.333 |
| env_manager | baseline | 1 | 2 | no | yes | yes | 8 | 0 | success | — | — | 10775 | 0.466 | 0.882 | 0.373 |
| env_manager | baseline | 1 | 3 | no | no | yes | 8 | 0 | success | — | — | 10343 | 0.477 | 0.874 | 0.441 |
| env_manager | baseline | 1 | 4 | no | yes | yes | 11 | 0 | success | — | — | 11125 | 0.525 | 0.844 | 0.380 |
| env_manager | baseline | 1 | 5 | no | yes | yes | 11 | 0 | success | — | — | 21216 | 0.846 | 0.835 | 0.438 |
| env_manager | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 9127 | 0.339 | 0.732 | 0.345 |
| env_manager | baseline | 2 | 2 | no | yes | yes | 6 | 0 | success | — | — | 7819 | 0.362 | 0.812 | 0.354 |
| env_manager | baseline | 2 | 3 | no | yes | yes | 6 | 0 | success | — | — | 10886 | 0.485 | 0.799 | 0.408 |
| env_manager | baseline | 2 | 4 | no | no | yes | 6 | 0 | success | — | — | 8674 | 0.424 | 0.797 | 0.409 |
| env_manager | baseline | 2 | 5 | no | no | yes | 8 | 0 | success | — | — | 14286 | 0.663 | 0.740 | 0.394 |
| etl_pipeline | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 12418 | 0.534 | 0.185 | 0.506 |
| etl_pipeline | atdd | 1 | 2 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 22194 | 1.036 | 0.356 | 0.388 |
| etl_pipeline | atdd | 1 | 3 | no | no | yes | 1 | 0 | success | red_behavioral | green | 16879 | 0.914 | 0.490 | 0.437 |
| etl_pipeline | atdd | 1 | 4 | no | yes | yes | 3 | 0 | success | red_behavioral | green | 19391 | 0.972 | 0.449 | 0.445 |
| etl_pipeline | atdd | 1 | 5 | no | yes | yes | 3 | 0 | success | red_behavioral | green | 20647 | 1.080 | 0.504 | 0.520 |
| etl_pipeline | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 13032 | 0.563 | 0.180 | 0.485 |
| etl_pipeline | atdd | 2 | 2 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 20830 | 1.064 | 0.420 | 0.389 |
| etl_pipeline | atdd | 2 | 3 | no | no | yes | 1 | 0 | success | red_behavioral | green | 15472 | 0.845 | 0.576 | 0.457 |
| etl_pipeline | atdd | 2 | 4 | no | yes | yes | 3 | 0 | success | red_behavioral | green | 21212 | 1.106 | 0.570 | 0.501 |
| etl_pipeline | atdd | 2 | 5 | no | yes | yes | 3 | 0 | success | red_behavioral | green | 17338 | 0.928 | 0.583 | 0.566 |
| etl_pipeline | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 8283 | 0.295 | 0.762 | 0.407 |
| etl_pipeline | baseline | 1 | 2 | no | yes | yes | 2 | 0 | success | — | — | 17656 | 0.628 | 0.741 | 0.379 |
| etl_pipeline | baseline | 1 | 3 | no | no | yes | 2 | 0 | success | — | — | 10037 | 0.443 | 0.730 | 0.443 |
| etl_pipeline | baseline | 1 | 4 | no | yes | yes | 4 | 0 | success | — | — | 11949 | 0.539 | 0.763 | 0.468 |
| etl_pipeline | baseline | 1 | 5 | no | yes | yes | 4 | 0 | success | — | — | 10977 | 0.533 | 0.789 | 0.529 |
| etl_pipeline | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 7980 | 0.293 | 0.716 | 0.375 |
| etl_pipeline | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 13876 | 0.529 | 0.713 | 0.378 |
| etl_pipeline | baseline | 2 | 3 | no | no | yes | 0 | 0 | success | — | — | 8761 | 0.411 | 0.722 | 0.425 |
| etl_pipeline | baseline | 2 | 4 | no | yes | yes | 2 | 0 | success | — | — | 9609 | 0.455 | 0.750 | 0.450 |
| etl_pipeline | baseline | 2 | 5 | no | yes | yes | 2 | 0 | success | — | — | 8501 | 0.431 | 0.792 | 0.515 |
| eve_industry | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 15273 | 0.723 | 0.370 | 0.143 |
| eve_industry | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 25819 | 1.288 | 0.666 | 0.139 |
| eve_industry | atdd | 1 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 12052 | 0.672 | 0.695 | 0.149 |
| eve_industry | atdd | 1 | 4 | no | no | yes | 0 | 0 | success | red_behavioral | green | 20179 | 0.913 | 0.757 | 0.150 |
| eve_industry | atdd | 1 | 5 | no | no | yes | 2 | 0 | success | red_behavioral | green | 28144 | 1.309 | 0.793 | 0.146 |
| eve_industry | atdd | 1 | 6 | no | no | yes | 8 | 0 | success | red_behavioral | green | 46832 | 2.001 | 0.741 | 0.145 |
| eve_industry | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 25106 | 1.152 | 0.504 | 0.226 |
| eve_industry | atdd | 2 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 32240 | 1.765 | 0.679 | 0.288 |
| eve_industry | atdd | 2 | 3 | no | no | yes | 1 | 0 | success | red_behavioral | green | 12810 | 0.760 | 0.634 | 0.275 |
| eve_industry | atdd | 2 | 4 | no | no | yes | 4 | 0 | success | red_behavioral | green | 23092 | 1.105 | 0.736 | 0.351 |
| eve_industry | atdd | 2 | 5 | no | no | yes | 6 | 0 | success | red_behavioral | green | 29708 | 1.393 | 0.704 | 0.394 |
| eve_industry | atdd | 2 | 6 | no | no | yes | 12 | 0 | success | red_behavioral | green | 34487 | 1.595 | 0.731 | 0.412 |
| eve_industry | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 10655 | 0.403 | 0.254 | 0.124 |
| eve_industry | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 12960 | 0.625 | 0.628 | 0.185 |
| eve_industry | baseline | 1 | 3 | no | no | yes | 0 | 0 | success | — | — | 4680 | 0.277 | 0.703 | 0.197 |
| eve_industry | baseline | 1 | 4 | no | no | yes | 3 | 0 | success | — | — | 13440 | 0.564 | 0.785 | 0.292 |
| eve_industry | baseline | 1 | 5 | no | no | yes | 5 | 0 | success | — | — | 16304 | 0.724 | 0.823 | 0.384 |
| eve_industry | baseline | 1 | 6 | no | no | yes | 9 | 0 | success | — | — | 22505 | 0.931 | 0.837 | 0.397 |
| eve_industry | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 10259 | 0.388 | 0.412 | 0.161 |
| eve_industry | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 15387 | 0.683 | 0.675 | 0.186 |
| eve_industry | baseline | 2 | 3 | yes | yes | yes | 0 | 0 | success | — | — | 4415 | 0.255 | 0.694 | 0.183 |
| eve_industry | baseline | 2 | 4 | no | no | yes | 0 | 0 | success | — | — | 10207 | 0.462 | 0.737 | 0.164 |
| eve_industry | baseline | 2 | 5 | no | no | yes | 2 | 0 | success | — | — | 15840 | 0.684 | 0.691 | 0.153 |
| eve_industry | baseline | 2 | 6 | no | no | yes | 8 | 0 | success | — | — | 14800 | 0.656 | 0.718 | 0.186 |
| eve_jump_planner | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 27992 | 1.174 | 0.532 | 0.340 |
| eve_jump_planner | atdd | 1 | 2 | no | no | yes | 2 | 0 | success | red_behavioral | green | 18445 | 0.885 | 0.618 | 0.300 |
| eve_jump_planner | atdd | 1 | 3 | no | no | yes | 5 | 0 | success | red_behavioral | green | 21073 | 1.064 | 0.720 | 0.292 |
| eve_jump_planner | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 29133 | 1.229 | 0.431 | 0.314 |
| eve_jump_planner | atdd | 2 | 2 | no | no | yes | 8 | 0 | success | red_behavioral | green | 25185 | 1.125 | 0.733 | 0.293 |
| eve_jump_planner | atdd | 2 | 3 | no | no | yes | 13 | 0 | success | red_behavioral | green | 26482 | 1.356 | 0.766 | 0.396 |
| eve_jump_planner | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 108 | 1.040 | 0.717 | 0.131 |
| eve_jump_planner | baseline | 1 | 2 | no | no | yes | 8 | 0 | success | — | — | 8602 | 0.378 | 0.718 | 0.155 |
| eve_jump_planner | baseline | 1 | 3 | no | no | yes | 13 | 0 | success | — | — | 10888 | 0.448 | 0.690 | 0.152 |
| eve_jump_planner | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 12640 | 0.492 | 0.727 | 0.162 |
| eve_jump_planner | baseline | 2 | 2 | no | no | yes | 8 | 0 | success | — | — | 9828 | 0.402 | 0.777 | 0.144 |
| eve_jump_planner | baseline | 2 | 3 | no | no | yes | 13 | 0 | success | — | — | 12156 | 0.512 | 0.863 | 0.203 |
| eve_market_tools | atdd | 1 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 35752 | 1.471 | 0.730 | 0.298 |
| eve_market_tools | atdd | 1 | 2 | no | no | no | 9 | 0 | success | red_behavioral | green | 19231 | 1.814 | 0.790 | 0.410 |
| eve_market_tools | atdd | 1 | 3 | no | no | no | 13 | 0 | success | red_behavioral | green | 37534 | 1.749 | 0.846 | 0.480 |
| eve_market_tools | atdd | 1 | 4 | no | no | no | 23 | 0 | success | red_behavioral | green | 52712 | 2.370 | 0.844 | 0.483 |
| eve_market_tools | atdd | 2 | 1 | no | no | no | 0 | 0 | success | setup_error | green | 22452 | 1.784 | 0.747 | 0.218 |
| eve_market_tools | atdd | 2 | 2 | no | no | no | 8 | 0 | success | red_behavioral | green | 35432 | 1.717 | 0.814 | 0.398 |
| eve_market_tools | atdd | 2 | 3 | no | no | yes | 12 | 0 | success | red_behavioral | green | 50209 | 2.335 | 0.916 | 0.472 |
| eve_market_tools | atdd | 2 | 4 | no | no | no | 16 | 0 | success | red_behavioral | green | 43189 | 2.127 | 0.908 | 0.492 |
| eve_market_tools | baseline | 1 | 1 | no | no | no | 0 | 0 | success | — | — | 87 | 1.008 | 0.638 | 0.235 |
| eve_market_tools | baseline | 1 | 2 | no | no | no | 8 | 0 | success | — | — | 17230 | 0.790 | 0.704 | 0.385 |
| eve_market_tools | baseline | 1 | 3 | no | no | yes | 20 | 0 | success | — | — | 17931 | 0.920 | 0.811 | 0.472 |
| eve_market_tools | baseline | 1 | 4 | no | no | no | 37 | 0 | success | — | — | 22512 | 1.046 | 0.828 | 0.449 |
| eve_market_tools | baseline | 2 | 1 | no | no | no | 0 | 0 | success | — | — | 15997 | 0.565 | 0.692 | 0.133 |
| eve_market_tools | baseline | 2 | 2 | no | no | no | 2 | 0 | success | — | — | 14056 | 0.663 | 0.869 | 0.554 |
| eve_market_tools | baseline | 2 | 3 | no | no | yes | 6 | 0 | success | — | — | 224 | 1.041 | 0.891 | 0.456 |
| eve_market_tools | baseline | 2 | 4 | no | no | no | 23 | 0 | success | — | — | 23765 | 1.020 | 0.912 | 0.351 |
| eve_route_planner | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 35417 | 1.471 | 0.750 | 0.044 |
| eve_route_planner | atdd | 1 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 28513 | 1.250 | 0.719 | 0.229 |
| eve_route_planner | atdd | 1 | 3 | no | no | yes | 4 | 0 | success | red_behavioral | green | 33686 | 1.607 | 0.742 | 0.219 |
| eve_route_planner | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 34596 | 1.352 | 0.660 | 0.095 |
| eve_route_planner | atdd | 2 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 31707 | 1.368 | 0.617 | 0.301 |
| eve_route_planner | atdd | 2 | 3 | no | no | yes | 3 | 0 | success | red_behavioral | green | 29443 | 1.452 | 0.664 | 0.320 |
| eve_route_planner | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 9114 | 0.364 | 0.747 | 0.096 |
| eve_route_planner | baseline | 1 | 2 | no | no | yes | 0 | 0 | success | — | — | 21364 | 0.767 | 0.836 | 0.468 |
| eve_route_planner | baseline | 1 | 3 | no | no | yes | 5 | 0 | success | — | — | 12530 | 0.523 | 0.857 | 0.518 |
| eve_route_planner | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 13717 | 0.485 | 0.831 | 0.172 |
| eve_route_planner | baseline | 2 | 2 | no | no | yes | 0 | 0 | success | — | — | 16216 | 0.625 | 0.808 | 0.186 |
| eve_route_planner | baseline | 2 | 3 | no | no | yes | 3 | 0 | success | — | — | 17820 | 0.681 | 0.800 | 0.263 |
| execution_server | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 14998 | 0.623 | 0.570 | 0.278 |
| execution_server | atdd | 1 | 2 | no | yes | yes | 2 | 0 | success | red_behavioral | green | 10722 | 0.632 | 0.614 | 0.349 |
| execution_server | atdd | 1 | 3 | no | no | no | 2 | 0 | success | red_behavioral | green | 13094 | 0.690 | 0.718 | 0.413 |
| execution_server | atdd | 1 | 4 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 16947 | 0.940 | 0.708 | 0.392 |
| execution_server | atdd | 1 | 5 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 7258 | 0.893 | 0.750 | 0.360 |
| execution_server | atdd | 1 | 6 | no | no | no | 1 | 0 | success | red_behavioral | green | 28973 | 1.383 | 0.689 | 0.419 |
| execution_server | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | setup_error | green | 7839 | 0.654 | 0.627 | 0.573 |
| execution_server | atdd | 2 | 2 | no | yes | yes | 2 | 0 | success | red_behavioral | green | 11116 | 0.632 | 0.699 | 0.535 |
| execution_server | atdd | 2 | 3 | no | no | no | 2 | 0 | success | red_behavioral | green | 7267 | 0.945 | 0.657 | 0.428 |
| execution_server | atdd | 2 | 4 | no | yes | yes | 4 | 0 | success | red_behavioral | green | 19824 | 1.069 | 0.708 | 0.414 |
| execution_server | atdd | 2 | 5 | no | yes | yes | 4 | 0 | success | red_behavioral | green | 16659 | 0.945 | 0.679 | 0.398 |
| execution_server | atdd | 2 | 6 | no | no | no | 1 | 0 | success | red_behavioral | green | 29101 | 1.393 | 0.651 | 0.407 |
| execution_server | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 8575 | 0.310 | 0.600 | 0.489 |
| execution_server | baseline | 1 | 2 | no | yes | yes | 2 | 0 | success | — | — | 3341 | 0.197 | 0.567 | 0.471 |
| execution_server | baseline | 1 | 3 | no | no | no | 2 | 0 | success | — | — | 6279 | 0.308 | 0.651 | 0.430 |
| execution_server | baseline | 1 | 4 | no | yes | yes | 5 | 0 | success | — | — | 6668 | 0.343 | 0.698 | 0.382 |
| execution_server | baseline | 1 | 5 | no | yes | yes | 5 | 0 | success | — | — | 6802 | 0.383 | 0.675 | 0.354 |
| execution_server | baseline | 1 | 6 | no | no | no | 0 | 0 | success | — | — | 14132 | 0.624 | 0.687 | 0.432 |
| execution_server | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 64 | 0.368 | 0.717 | 0.605 |
| execution_server | baseline | 2 | 2 | no | yes | yes | 2 | 0 | success | — | — | 5386 | 0.266 | 0.789 | 0.661 |
| execution_server | baseline | 2 | 3 | no | no | no | 2 | 0 | success | — | — | 6631 | 0.278 | 0.782 | 0.562 |
| execution_server | baseline | 2 | 4 | no | yes | yes | 4 | 0 | success | — | — | 16054 | 0.650 | 0.828 | 0.493 |
| execution_server | baseline | 2 | 5 | no | yes | yes | 4 | 0 | success | — | — | 7936 | 0.433 | 0.800 | 0.460 |
| execution_server | baseline | 2 | 6 | no | no | no | 0 | 0 | success | — | — | 14348 | 0.624 | 0.733 | 0.398 |
| file_backup | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 21465 | 0.898 | 0.847 | 0.456 |
| file_backup | atdd | 1 | 2 | no | no | yes | 6 | 0 | success | red_behavioral | green | 17087 | 0.851 | 0.784 | 0.454 |
| file_backup | atdd | 1 | 3 | no | no | yes | 14 | 0 | success | red_behavioral | green | 15779 | 0.910 | 0.788 | 0.475 |
| file_backup | atdd | 1 | 4 | no | no | yes | 20 | 0 | success | red_behavioral | green | 19180 | 0.995 | 0.727 | 0.445 |
| file_backup | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 21258 | 0.911 | 0.756 | 0.315 |
| file_backup | atdd | 2 | 2 | no | no | yes | 6 | 0 | success | red_behavioral | green | 18628 | 0.915 | 0.655 | 0.307 |
| file_backup | atdd | 2 | 3 | no | no | yes | 14 | 0 | success | red_behavioral | green | 19817 | 1.047 | 0.677 | 0.331 |
| file_backup | atdd | 2 | 4 | no | no | yes | 20 | 0 | success | red_behavioral | green | 19738 | 1.075 | 0.625 | 0.334 |
| file_backup | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 8418 | 0.333 | 0.615 | 0.339 |
| file_backup | baseline | 1 | 2 | no | no | yes | 4 | 0 | success | — | — | 8518 | 0.411 | 0.666 | 0.329 |
| file_backup | baseline | 1 | 3 | no | no | yes | 9 | 0 | success | — | — | 6567 | 0.339 | 0.670 | 0.319 |
| file_backup | baseline | 1 | 4 | no | no | yes | 14 | 0 | success | — | — | 9681 | 0.465 | 0.688 | 0.288 |
| file_backup | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 8182 | 0.321 | 0.720 | 0.352 |
| file_backup | baseline | 2 | 2 | no | no | yes | 4 | 0 | success | — | — | 8107 | 0.384 | 0.758 | 0.340 |
| file_backup | baseline | 2 | 3 | no | no | yes | 45 | 36 | success | — | — | 6467 | 0.338 | 0.757 | 0.341 |
| file_backup | baseline | 2 | 4 | no | no | yes | 50 | 0 | success | — | — | 10723 | 0.519 | 0.735 | 0.287 |
| file_merger | atdd | 1 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 26842 | 1.046 | 0.558 | 0.213 |
| file_merger | atdd | 1 | 2 | no | no | no | 2 | 0 | success | red_behavioral | green | 56832 | 2.309 | 0.682 | 0.356 |
| file_merger | atdd | 1 | 3 | no | yes | yes | 19 | 0 | success | red_behavioral | green | 23699 | 1.123 | 0.714 | 0.389 |
| file_merger | atdd | 1 | 4 | no | no | no | 19 | 0 | success | red_behavioral | green | 46683 | 2.270 | 0.769 | 0.387 |
| file_merger | atdd | 2 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 20661 | 0.832 | 0.744 | 0.353 |
| file_merger | atdd | 2 | 2 | no | no | no | 2 | 0 | success | red_behavioral | green | 39624 | 1.698 | 0.659 | 0.403 |
| file_merger | atdd | 2 | 3 | no | yes | yes | 4 | 0 | success | red_behavioral | green | 25139 | 1.329 | 0.684 | 0.382 |
| file_merger | atdd | 2 | 4 | no | no | no | 4 | 0 | success | red_behavioral | green | 36443 | 1.719 | 0.703 | 0.440 |
| file_merger | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 18199 | 0.627 | 0.869 | 0.591 |
| file_merger | baseline | 1 | 2 | no | no | no | 1 | 0 | success | — | — | 29939 | 1.098 | 0.823 | 0.484 |
| file_merger | baseline | 1 | 3 | no | yes | yes | 3 | 0 | success | — | — | 10693 | 0.546 | 0.853 | 0.540 |
| file_merger | baseline | 1 | 4 | no | no | no | 3 | 0 | success | — | — | 22965 | 0.941 | 0.839 | 0.520 |
| file_merger | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 18407 | 0.685 | 0.668 | 0.229 |
| file_merger | baseline | 2 | 2 | no | no | no | 1 | 0 | success | — | — | 33420 | 1.266 | 0.595 | 0.201 |
| file_merger | baseline | 2 | 3 | no | yes | yes | 3 | 0 | success | — | — | 11442 | 0.574 | 0.680 | 0.198 |
| file_merger | baseline | 2 | 4 | no | no | no | 3 | 0 | success | — | — | 23287 | 0.975 | 0.779 | 0.349 |
| file_query_tool | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 47147 | 1.642 | 0.730 | 0.378 |
| file_query_tool | atdd | 1 | 2 | no | no | no | 2 | 0 | success | red_behavioral | green | 41641 | 1.722 | 0.713 | 0.401 |
| file_query_tool | atdd | 1 | 3 | no | yes | yes | 9 | 0 | success | red_behavioral | green | 17032 | 0.908 | 0.717 | 0.397 |
| file_query_tool | atdd | 1 | 4 | no | yes | yes | 9 | 0 | success | red_behavioral | green | 35320 | 1.545 | 0.731 | 0.423 |
| file_query_tool | atdd | 1 | 5 | no | no | no | 7 | 0 | success | red_behavioral | green | 53495 | 2.335 | 0.755 | 0.436 |
| file_query_tool | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 51522 | 1.793 | 0.789 | 0.291 |
| file_query_tool | atdd | 2 | 2 | no | no | yes | 2 | 0 | success | red_behavioral | green | 19081 | 0.954 | 0.758 | 0.289 |
| file_query_tool | atdd | 2 | 3 | no | yes | yes | 4 | 0 | success | red_behavioral | green | 17389 | 0.839 | 0.750 | 0.279 |
| file_query_tool | atdd | 2 | 4 | no | yes | yes | 4 | 0 | success | red_behavioral | green | 38982 | 1.708 | 0.803 | 0.319 |
| file_query_tool | atdd | 2 | 5 | no | no | no | 2 | 0 | success | red_behavioral | green | 50701 | 2.218 | 0.814 | 0.342 |
| file_query_tool | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 27751 | 0.893 | 0.836 | 0.317 |
| file_query_tool | baseline | 1 | 2 | no | no | yes | 0 | 0 | success | — | — | 9154 | 0.384 | 0.817 | 0.315 |
| file_query_tool | baseline | 1 | 3 | no | yes | yes | 2 | 0 | success | — | — | 10352 | 0.444 | 0.827 | 0.318 |
| file_query_tool | baseline | 1 | 4 | no | yes | yes | 2 | 0 | success | — | — | 28168 | 1.256 | 0.834 | 0.311 |
| file_query_tool | baseline | 1 | 5 | no | no | no | 2 | 0 | success | — | — | 54118 | 2.076 | 0.838 | 0.291 |
| file_query_tool | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 23322 | 0.749 | 0.866 | 0.288 |
| file_query_tool | baseline | 2 | 2 | no | no | yes | 0 | 0 | success | — | — | 8950 | 0.493 | 0.855 | 0.290 |
| file_query_tool | baseline | 2 | 3 | no | yes | yes | 3 | 0 | success | — | — | 7367 | 0.360 | 0.854 | 0.284 |
| file_query_tool | baseline | 2 | 4 | no | yes | yes | 4 | 1 | success | — | — | 28353 | 1.144 | 0.878 | 0.304 |
| file_query_tool | baseline | 2 | 5 | no | yes | yes | 3 | 0 | success | — | — | 48887 | 1.972 | 0.884 | 0.297 |
| forge | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 14693 | 0.657 | 0.779 | 0.397 |
| forge | atdd | 1 | 2 | no | yes | yes | 4 | 0 | success | red_behavioral | green | 12115 | 0.630 | 0.717 | 0.395 |
| forge | atdd | 1 | 3 | no | no | yes | 4 | 0 | success | red_behavioral | green | 14400 | 0.749 | 0.822 | 0.536 |
| forge | atdd | 1 | 4 | no | no | yes | 8 | 0 | success | red_behavioral | green | 14530 | 0.756 | 0.797 | 0.557 |
| forge | atdd | 1 | 5 | no | no | yes | 10 | 0 | success | red_behavioral | green | 10508 | 0.680 | 0.767 | 0.558 |
| forge | atdd | 1 | 6 | no | no | yes | 11 | 0 | success | red_behavioral | green | 21290 | 1.084 | 0.662 | 0.584 |
| forge | atdd | 1 | 7 | no | no | yes | 26 | 0 | success | red_behavioral | green | 19602 | 1.128 | 0.593 | 0.537 |
| forge | atdd | 1 | 8 | no | yes | yes | 29 | 0 | success | red_behavioral | green | 23016 | 1.160 | 0.708 | 0.481 |
| forge | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 19699 | 0.902 | 0.324 | 0.243 |
| forge | atdd | 2 | 2 | no | yes | yes | 4 | 0 | success | red_behavioral | green | 13115 | 0.651 | 0.368 | 0.282 |
| forge | atdd | 2 | 3 | no | no | yes | 4 | 0 | success | red_behavioral | green | 11738 | 0.705 | 0.603 | 0.418 |
| forge | atdd | 2 | 4 | no | no | yes | 8 | 0 | success | red_behavioral | green | 13749 | 0.737 | 0.621 | 0.485 |
| forge | atdd | 2 | 5 | no | no | yes | 10 | 0 | success | red_behavioral | green | 10304 | 0.667 | 0.603 | 0.473 |
| forge | atdd | 2 | 6 | no | no | yes | 11 | 0 | success | red_behavioral | green | 19880 | 0.980 | 0.578 | 0.487 |
| forge | atdd | 2 | 7 | no | no | yes | 26 | 0 | success | red_behavioral | green | 21619 | 1.171 | 0.549 | 0.432 |
| forge | atdd | 2 | 8 | no | yes | yes | 28 | 0 | success | red_behavioral | green | 24356 | 1.217 | 0.561 | 0.441 |
| forge | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 5957 | 0.207 | 0.855 | 0.291 |
| forge | baseline | 1 | 2 | no | yes | yes | 2 | 0 | success | — | — | 7287 | 0.295 | 0.790 | 0.433 |
| forge | baseline | 1 | 3 | no | no | yes | 2 | 0 | success | — | — | 4353 | 0.221 | 0.858 | 0.520 |
| forge | baseline | 1 | 4 | no | no | yes | 6 | 0 | success | — | — | 7016 | 0.327 | 0.799 | 0.469 |
| forge | baseline | 1 | 5 | no | no | yes | 8 | 0 | success | — | — | 5096 | 0.282 | 0.766 | 0.471 |
| forge | baseline | 1 | 6 | no | no | yes | 9 | 0 | success | — | — | 12108 | 0.543 | 0.719 | 0.455 |
| forge | baseline | 1 | 7 | no | no | yes | 24 | 0 | success | — | — | 9328 | 0.464 | 0.711 | 0.430 |
| forge | baseline | 1 | 8 | no | yes | yes | 26 | 0 | success | — | — | 10036 | 0.533 | 0.707 | 0.428 |
| forge | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 5626 | 0.234 | 0.191 | 0.326 |
| forge | baseline | 2 | 2 | no | yes | yes | 4 | 0 | success | — | — | 7583 | 0.320 | 0.307 | 0.385 |
| forge | baseline | 2 | 3 | no | no | yes | 4 | 0 | success | — | — | 5461 | 0.273 | 0.566 | 0.501 |
| forge | baseline | 2 | 4 | no | no | yes | 8 | 0 | success | — | — | 4161 | 0.242 | 0.648 | 0.525 |
| forge | baseline | 2 | 5 | no | no | yes | 10 | 0 | success | — | — | 5663 | 0.315 | 0.628 | 0.514 |
| forge | baseline | 2 | 6 | no | no | yes | 11 | 0 | success | — | — | 10732 | 0.483 | 0.596 | 0.493 |
| forge | baseline | 2 | 7 | no | no | yes | 27 | 0 | success | — | — | 9814 | 0.511 | 0.613 | 0.507 |
| forge | baseline | 2 | 8 | no | yes | yes | 30 | 0 | success | — | — | 9502 | 0.534 | 0.590 | 0.489 |
| l2m | atdd | 1 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 10205 | 0.470 | 0.000 | 0.086 |
| l2m | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 13135 | 0.620 | 0.644 | 0.302 |
| l2m | atdd | 1 | 3 | no | no | no | 0 | 0 | success | red_behavioral | green | 15377 | 0.733 | 0.338 | 0.265 |
| l2m | atdd | 1 | 4 | no | no | yes | 0 | 0 | success | red_behavioral | green | 16534 | 0.808 | 0.348 | 0.232 |
| l2m | atdd | 1 | 5 | no | no | yes | 0 | 0 | success | red_behavioral | green | 25681 | 1.279 | 0.347 | 0.204 |
| l2m | atdd | 2 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 11882 | 0.501 | 0.000 | 0.046 |
| l2m | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 12121 | 0.629 | 0.484 | 0.276 |
| l2m | atdd | 2 | 3 | no | no | no | 0 | 0 | success | red_behavioral | green | 14891 | 0.729 | 0.364 | 0.256 |
| l2m | atdd | 2 | 4 | no | no | yes | 0 | 0 | success | red_behavioral | green | 14729 | 0.774 | 0.434 | 0.252 |
| l2m | atdd | 2 | 5 | no | no | yes | 0 | 0 | success | red_behavioral | green | 23256 | 1.206 | 0.489 | 0.244 |
| l2m | baseline | 1 | 1 | no | no | no | 0 | 0 | success | — | — | 4821 | 0.191 | 0.445 | 0.137 |
| l2m | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 7609 | 0.293 | 0.453 | 0.140 |
| l2m | baseline | 1 | 3 | no | no | no | 0 | 0 | success | — | — | 7070 | 0.302 | 0.635 | 0.113 |
| l2m | baseline | 1 | 4 | no | no | yes | 0 | 0 | success | — | — | 9374 | 0.392 | 0.654 | 0.130 |
| l2m | baseline | 1 | 5 | no | no | yes | 0 | 0 | success | — | — | 11274 | 0.478 | 0.703 | 0.129 |
| l2m | baseline | 2 | 1 | no | no | no | 0 | 0 | success | — | — | 5550 | 0.208 | 0.360 | 0.176 |
| l2m | baseline | 2 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 7338 | 0.282 | 0.557 | 0.132 |
| l2m | baseline | 2 | 3 | no | no | no | 0 | 0 | success | — | — | 9355 | 0.361 | 0.346 | 0.122 |
| l2m | baseline | 2 | 4 | no | no | yes | 0 | 0 | success | — | — | 9435 | 0.401 | 0.389 | 0.114 |
| l2m | baseline | 2 | 5 | no | no | no | 0 | 0 | success | — | — | 14670 | 0.599 | 0.550 | 0.136 |
| layered_config_synthesizer | atdd | 1 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 25905 | 1.040 | 0.523 | 0.208 |
| layered_config_synthesizer | atdd | 1 | 2 | no | no | no | 13 | 0 | success | red_behavioral | green | 23989 | 1.227 | 0.542 | 0.195 |
| layered_config_synthesizer | atdd | 1 | 3 | no | no | no | 23 | 0 | success | red_behavioral | green | 30752 | 1.437 | 0.707 | 0.303 |
| layered_config_synthesizer | atdd | 1 | 4 | no | no | no | 33 | 0 | success | red_behavioral | green | 29321 | 1.432 | 0.828 | 0.416 |
| layered_config_synthesizer | atdd | 2 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 22057 | 0.946 | 0.549 | 0.352 |
| layered_config_synthesizer | atdd | 2 | 2 | no | no | no | 10 | 0 | success | red_behavioral | green | 27279 | 1.360 | 0.478 | 0.309 |
| layered_config_synthesizer | atdd | 2 | 3 | no | no | no | 23 | 1 | success | red_behavioral | green | 30965 | 1.501 | 0.573 | 0.361 |
| layered_config_synthesizer | atdd | 2 | 4 | no | no | no | 33 | 0 | success | red_behavioral | green | 33367 | 1.480 | 0.731 | 0.444 |
| layered_config_synthesizer | baseline | 1 | 1 | no | no | no | 0 | 0 | success | — | — | 11436 | 0.399 | 0.718 | 0.343 |
| layered_config_synthesizer | baseline | 1 | 2 | no | no | no | 12 | 0 | success | — | — | 15387 | 0.592 | 0.677 | 0.307 |
| layered_config_synthesizer | baseline | 1 | 3 | no | no | no | 23 | 0 | success | — | — | 13090 | 0.549 | 0.736 | 0.249 |
| layered_config_synthesizer | baseline | 1 | 4 | no | no | no | 33 | 0 | success | — | — | 12338 | 0.596 | 0.774 | 0.268 |
| layered_config_synthesizer | baseline | 2 | 1 | no | no | no | 0 | 0 | success | — | — | 13100 | 0.441 | 0.663 | 0.294 |
| layered_config_synthesizer | baseline | 2 | 2 | no | no | no | 11 | 0 | success | — | — | 12782 | 0.521 | 0.614 | 0.325 |
| layered_config_synthesizer | baseline | 2 | 3 | no | no | no | 23 | 1 | success | — | — | 14031 | 0.599 | 0.730 | 0.288 |
| layered_config_synthesizer | baseline | 2 | 4 | no | no | no | 49 | 16 | success | — | — | 11097 | 0.545 | 0.766 | 0.303 |
| log_query | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 22898 | 0.999 | 0.582 | 0.279 |
| log_query | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27292 | 1.355 | 0.583 | 0.254 |
| log_query | atdd | 1 | 3 | no | no | no | 0 | 0 | success | red_behavioral | green | 31896 | 1.427 | 0.730 | 0.283 |
| log_query | atdd | 1 | 4 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 25809 | 1.295 | 0.751 | 0.273 |
| log_query | atdd | 1 | 5 | no | no | yes | 1 | 0 | success | red_behavioral | green | 39334 | 1.791 | 0.768 | 0.284 |
| log_query | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 17036 | 0.741 | 0.525 | 0.436 |
| log_query | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 28482 | 1.220 | 0.663 | 0.424 |
| log_query | atdd | 2 | 3 | no | no | yes | 0 | 0 | success | red_behavioral | green | 33023 | 1.520 | 0.733 | 0.422 |
| log_query | atdd | 2 | 4 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 32752 | 1.531 | 0.701 | 0.442 |
| log_query | atdd | 2 | 5 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 48547 | 2.047 | 0.801 | 0.457 |
| log_query | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 7445 | 0.279 | 0.564 | 0.257 |
| log_query | baseline | 1 | 2 | no | no | yes | 0 | 0 | success | — | — | 13870 | 0.539 | 0.571 | 0.234 |
| log_query | baseline | 1 | 3 | no | no | yes | 1 | 0 | success | — | — | 17828 | 0.709 | 0.803 | 0.221 |
| log_query | baseline | 1 | 4 | no | yes | yes | 2 | 0 | success | — | — | 19872 | 0.768 | 0.807 | 0.197 |
| log_query | baseline | 1 | 5 | no | yes | yes | 6 | 4 | success | — | — | 29885 | 1.127 | 0.768 | 0.209 |
| log_query | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 6376 | 0.248 | 0.627 | 0.177 |
| log_query | baseline | 2 | 2 | no | no | yes | 0 | 0 | success | — | — | 9214 | 0.378 | 0.701 | 0.170 |
| log_query | baseline | 2 | 3 | no | no | yes | 1 | 0 | success | — | — | 18191 | 0.706 | 0.813 | 0.161 |
| log_query | baseline | 2 | 4 | no | yes | yes | 2 | 0 | success | — | — | 17031 | 0.688 | 0.822 | 0.157 |
| log_query | baseline | 2 | 5 | no | no | yes | 3 | 1 | success | — | — | 30540 | 1.221 | 0.777 | 0.180 |
| meshctl | atdd | 1 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 20648 | 0.861 | 0.712 | 0.575 |
| meshctl | atdd | 1 | 2 | no | no | no | 34 | 0 | success | red_behavioral | green | 24750 | 1.195 | 0.730 | 0.655 |
| meshctl | atdd | 1 | 3 | no | no | no | 66 | 0 | success | red_behavioral | green | 18913 | 1.021 | 0.686 | 0.508 |
| meshctl | atdd | 1 | 4 | no | no | no | 95 | 0 | success | red_behavioral | green | 18330 | 1.051 | 0.775 | 0.570 |
| meshctl | atdd | 1 | 5 | no | no | no | 113 | 0 | success | red_behavioral | green | 25547 | 1.369 | 0.728 | 0.501 |
| meshctl | atdd | 1 | 6 | no | no | no | 0 | 0 | success | red_behavioral | green | 13960 | 1.637 | 0.748 | 0.520 |
| meshctl | atdd | 1 | 7 | no | no | yes | 0 | 0 | success | red_behavioral | green | 16162 | 0.845 | 0.746 | 0.525 |
| meshctl | atdd | 1 | 8 | no | no | no | 0 | 0 | success | red_behavioral | green | 25036 | 1.469 | 0.754 | 0.523 |
| meshctl | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 15156 | 0.655 | 0.649 | 0.521 |
| meshctl | atdd | 2 | 2 | no | no | yes | 6 | 0 | success | red_behavioral | green | 29899 | 1.409 | 0.744 | 0.655 |
| meshctl | atdd | 2 | 3 | no | no | yes | 9 | 0 | success | red_behavioral | green | 16131 | 0.956 | 0.621 | 0.550 |
| meshctl | atdd | 2 | 4 | no | no | yes | 12 | 0 | success | red_behavioral | green | 17248 | 0.905 | 0.697 | 0.474 |
| meshctl | atdd | 2 | 5 | no | no | yes | 15 | 0 | success | red_behavioral | green | 22337 | 1.219 | 0.565 | 0.417 |
| meshctl | atdd | 2 | 6 | no | no | yes | 0 | 0 | success | red_behavioral | green | 29147 | 1.617 | 0.591 | 0.422 |
| meshctl | atdd | 2 | 7 | no | no | yes | 0 | 0 | success | red_behavioral | green | 17880 | 0.960 | 0.621 | 0.447 |
| meshctl | atdd | 2 | 8 | no | no | yes | 0 | 0 | success | red_behavioral | green | 30201 | 1.686 | 0.668 | 0.468 |
| meshctl | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 7854 | 0.302 | 0.819 | 0.546 |
| meshctl | baseline | 1 | 2 | no | no | yes | 6 | 0 | success | — | — | 14206 | 0.543 | 0.772 | 0.517 |
| meshctl | baseline | 1 | 3 | no | no | yes | 8 | 0 | success | — | — | 8740 | 0.413 | 0.803 | 0.483 |
| meshctl | baseline | 1 | 4 | no | no | yes | 12 | 0 | success | — | — | 10267 | 0.491 | 0.840 | 0.402 |
| meshctl | baseline | 1 | 5 | no | no | yes | 15 | 0 | success | — | — | 11936 | 0.585 | 0.710 | 0.388 |
| meshctl | baseline | 1 | 6 | no | no | yes | 0 | 0 | success | — | — | 14668 | 0.755 | 0.727 | 0.379 |
| meshctl | baseline | 1 | 7 | no | no | yes | 0 | 0 | success | — | — | 9191 | 0.567 | 0.753 | 0.369 |
| meshctl | baseline | 1 | 8 | no | no | yes | 0 | 0 | success | — | — | 15793 | 0.860 | 0.789 | 0.352 |
| meshctl | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 8176 | 0.308 | 0.746 | 0.550 |
| meshctl | baseline | 2 | 2 | no | no | yes | 6 | 0 | success | — | — | 21299 | 0.781 | 0.716 | 0.635 |
| meshctl | baseline | 2 | 3 | no | no | yes | 8 | 0 | success | — | — | 11615 | 0.511 | 0.674 | 0.564 |
| meshctl | baseline | 2 | 4 | no | no | yes | 12 | 0 | success | — | — | 9786 | 0.480 | 0.735 | 0.497 |
| meshctl | baseline | 2 | 5 | no | no | yes | 13 | 0 | success | — | — | 12364 | 0.626 | 0.648 | 0.479 |
| meshctl | baseline | 2 | 6 | no | no | yes | 0 | 0 | success | — | — | 14204 | 0.746 | 0.661 | 0.473 |
| meshctl | baseline | 2 | 7 | no | no | yes | 0 | 0 | success | — | — | 9321 | 0.587 | 0.670 | 0.473 |
| meshctl | baseline | 2 | 8 | no | no | yes | 0 | 0 | success | — | — | 14409 | 0.818 | 0.705 | 0.491 |
| metric_transform_lang | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 40610 | 1.490 | 0.761 | 0.691 |
| metric_transform_lang | atdd | 1 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 46527 | 1.961 | 0.803 | 0.692 |
| metric_transform_lang | atdd | 1 | 3 | no | no | yes | 2 | 0 | success | red_behavioral | green | 48777 | 2.345 | 0.786 | 0.632 |
| metric_transform_lang | atdd | 1 | 4 | no | no | yes | 50 | 46 | success | red_behavioral | green | 54270 | 2.352 | 0.800 | 0.577 |
| metric_transform_lang | atdd | 1 | 5 | no | no | yes | 3 | 0 | success | red_behavioral | green | 45856 | 2.236 | 0.792 | 0.542 |
| metric_transform_lang | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 34126 | 1.310 | 0.881 | 0.659 |
| metric_transform_lang | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 44633 | 2.026 | 0.886 | 0.643 |
| metric_transform_lang | atdd | 2 | 3 | no | no | yes | 0 | 0 | success | red_behavioral | green | 52801 | 2.442 | 0.860 | 0.620 |
| metric_transform_lang | atdd | 2 | 4 | no | no | yes | 47 | 46 | success | red_behavioral | green | 57338 | 2.461 | 0.838 | 0.640 |
| metric_transform_lang | atdd | 2 | 5 | no | no | yes | 2 | 0 | success | red_behavioral | green | 49842 | 2.497 | 0.835 | 0.605 |
| metric_transform_lang | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 19847 | 0.649 | 0.763 | 0.320 |
| metric_transform_lang | baseline | 1 | 2 | yes | yes | yes | 0 | 0 | success | — | — | 36079 | 1.426 | 0.838 | 0.291 |
| metric_transform_lang | baseline | 1 | 3 | no | no | yes | 0 | 0 | success | — | — | 27426 | 1.191 | 0.831 | 0.303 |
| metric_transform_lang | baseline | 1 | 4 | no | no | yes | 48 | 46 | success | — | — | 38110 | 1.737 | 0.830 | 0.302 |
| metric_transform_lang | baseline | 1 | 5 | no | no | yes | 2 | 0 | success | — | — | 32851 | 1.564 | 0.817 | 0.328 |
| metric_transform_lang | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 22694 | 0.727 | 0.806 | 0.398 |
| metric_transform_lang | baseline | 2 | 2 | no | no | yes | 0 | 0 | success | — | — | 39096 | 1.757 | 0.852 | 0.378 |
| metric_transform_lang | baseline | 2 | 3 | no | no | yes | 0 | 0 | success | — | — | 29367 | 1.298 | 0.861 | 0.381 |
| metric_transform_lang | baseline | 2 | 4 | no | no | yes | 48 | 46 | success | — | — | 41317 | 1.712 | 0.843 | 0.370 |
| metric_transform_lang | baseline | 2 | 5 | no | no | yes | 2 | 0 | success | — | — | 30219 | 1.462 | 0.826 | 0.366 |
| migrate_configs | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 23009 | 0.981 | 0.572 | 0.296 |
| migrate_configs | atdd | 1 | 2 | no | yes | yes | 2 | 0 | success | red_behavioral | green | 15925 | 0.815 | 0.592 | 0.318 |
| migrate_configs | atdd | 1 | 3 | no | no | yes | 2 | 0 | success | red_behavioral | green | 29972 | 1.411 | 0.502 | 0.348 |
| migrate_configs | atdd | 1 | 4 | no | no | yes | 7 | 0 | success | red_behavioral | green | 30140 | 1.508 | 0.611 | 0.395 |
| migrate_configs | atdd | 1 | 5 | no | no | yes | 13 | 0 | success | red_behavioral | green | 23833 | 1.367 | 0.683 | 0.411 |
| migrate_configs | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 20695 | 0.868 | 0.365 | 0.261 |
| migrate_configs | atdd | 2 | 2 | no | yes | yes | 3 | 0 | success | red_behavioral | green | 20265 | 1.025 | 0.440 | 0.299 |
| migrate_configs | atdd | 2 | 3 | no | no | yes | 3 | 0 | success | red_behavioral | green | 27338 | 1.317 | 0.425 | 0.273 |
| migrate_configs | atdd | 2 | 4 | no | no | yes | 8 | 0 | success | red_behavioral | green | 26929 | 1.385 | 0.548 | 0.281 |
| migrate_configs | atdd | 2 | 5 | no | no | yes | 14 | 0 | success | red_behavioral | green | 17972 | 1.089 | 0.630 | 0.279 |
| migrate_configs | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 23380 | 0.866 | 0.839 | 0.344 |
| migrate_configs | baseline | 1 | 2 | no | yes | yes | 3 | 0 | success | — | — | 10656 | 0.454 | 0.723 | 0.387 |
| migrate_configs | baseline | 1 | 3 | no | no | yes | 3 | 0 | success | — | — | 22976 | 1.019 | 0.709 | 0.385 |
| migrate_configs | baseline | 1 | 4 | no | no | yes | 8 | 0 | success | — | — | 18438 | 0.830 | 0.740 | 0.414 |
| migrate_configs | baseline | 1 | 5 | no | no | yes | 13 | 0 | success | — | — | 9272 | 0.580 | 0.758 | 0.393 |
| migrate_configs | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 15085 | 0.517 | 0.740 | 0.261 |
| migrate_configs | baseline | 2 | 2 | no | yes | yes | 3 | 0 | success | — | — | 9777 | 0.422 | 0.647 | 0.240 |
| migrate_configs | baseline | 2 | 3 | no | no | yes | 3 | 0 | success | — | — | 5522 | 1.519 | 0.662 | 0.217 |
| migrate_configs | baseline | 2 | 4 | no | no | yes | 8 | 0 | success | — | — | 16895 | 0.745 | 0.689 | 0.217 |
| migrate_configs | baseline | 2 | 5 | no | no | yes | 13 | 0 | success | — | — | 10431 | 0.598 | 0.737 | 0.241 |
| mocked_http | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 16238 | 2.154 | 0.655 | 0.333 |
| mocked_http | atdd | 1 | 2 | no | no | no | 4 | 0 | success | red_behavioral | green | 30616 | 1.405 | 0.654 | 0.346 |
| mocked_http | atdd | 1 | 3 | no | no | yes | 9 | 0 | success | red_behavioral | green | 21842 | 1.092 | 0.636 | 0.337 |
| mocked_http | atdd | 1 | 4 | no | no | yes | 10 | 0 | success | red_behavioral | green | 25195 | 1.368 | 0.649 | 0.344 |
| mocked_http | atdd | 1 | 5 | no | no | no | 12 | 1 | success | red_behavioral | green | 36650 | 1.770 | 0.654 | 0.359 |
| mocked_http | atdd | 1 | 6 | no | yes | yes | 12 | 0 | success | red_behavioral | green | 16213 | 2.216 | 0.654 | 0.355 |
| mocked_http | atdd | 1 | 7 | no | no | no | 12 | 0 | success | red_behavioral | green | 21972 | 2.444 | 0.643 | 0.353 |
| mocked_http | atdd | 1 | 8 | no | yes | yes | 21 | 0 | success | red_behavioral | green | 74549 | 3.214 | 0.661 | 0.337 |
| mocked_http | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 53188 | 1.975 | 0.574 | 0.255 |
| mocked_http | atdd | 2 | 2 | no | no | yes | 5 | 0 | success | red_behavioral | green | 26051 | 1.419 | 0.561 | 0.251 |
| mocked_http | atdd | 2 | 3 | no | no | yes | 6 | 0 | success | red_behavioral | green | 23677 | 1.134 | 0.512 | 0.272 |
| mocked_http | atdd | 2 | 4 | no | no | yes | 7 | 0 | success | red_behavioral | green | 32938 | 1.740 | 0.542 | 0.308 |
| mocked_http | atdd | 2 | 5 | no | no | yes | 15 | 0 | success | red_behavioral | green | 34770 | 1.588 | 0.536 | 0.311 |
| mocked_http | atdd | 2 | 6 | no | no | no | 16 | 0 | success | red_behavioral | green | 17650 | 1.867 | 0.551 | 0.318 |
| mocked_http | atdd | 2 | 7 | no | no | no | 19 | 0 | success | already_satisfied | green | 42602 | 1.822 | 0.527 | 0.312 |
| mocked_http | atdd | 2 | 8 | no | no | yes | 32 | 0 | success | red_behavioral | green | 74037 | 3.057 | 0.625 | 0.346 |
| mocked_http | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 134 | 2.556 | 0.719 | 0.351 |
| mocked_http | baseline | 1 | 2 | no | no | no | 4 | 0 | success | — | — | 12566 | 0.555 | 0.694 | 0.325 |
| mocked_http | baseline | 1 | 3 | no | no | yes | 8 | 0 | success | — | — | 13427 | 0.602 | 0.673 | 0.329 |
| mocked_http | baseline | 1 | 4 | no | no | yes | 9 | 0 | success | — | — | 12069 | 0.553 | 0.688 | 0.333 |
| mocked_http | baseline | 1 | 5 | no | no | yes | 11 | 0 | success | — | — | 20004 | 0.863 | 0.674 | 0.343 |
| mocked_http | baseline | 1 | 6 | no | yes | yes | 12 | 0 | success | — | — | 140 | 0.805 | 0.662 | 0.345 |
| mocked_http | baseline | 1 | 7 | no | no | no | 12 | 0 | success | — | — | 19867 | 0.956 | 0.662 | 0.372 |
| mocked_http | baseline | 1 | 8 | no | yes | yes | 25 | 0 | success | — | — | 21389 | 1.098 | 0.703 | 0.419 |
| mocked_http | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 89 | 2.063 | 0.723 | 0.399 |
| mocked_http | baseline | 2 | 2 | no | no | no | 3 | 0 | success | — | — | 13526 | 0.638 | 0.700 | 0.383 |
| mocked_http | baseline | 2 | 3 | no | no | yes | 7 | 0 | success | — | — | 18615 | 0.775 | 0.655 | 0.365 |
| mocked_http | baseline | 2 | 4 | no | no | yes | 8 | 0 | success | — | — | 10525 | 0.576 | 0.672 | 0.360 |
| mocked_http | baseline | 2 | 5 | no | no | yes | 9 | 0 | success | — | — | 22852 | 1.075 | 0.668 | 0.362 |
| mocked_http | baseline | 2 | 6 | no | yes | yes | 10 | 0 | success | — | — | 19638 | 0.945 | 0.670 | 0.359 |
| mocked_http | baseline | 2 | 7 | no | no | no | 10 | 0 | success | — | — | 21301 | 1.028 | 0.664 | 0.400 |
| mocked_http | baseline | 2 | 8 | no | no | yes | 23 | 0 | success | — | — | 131 | 1.563 | 0.684 | 0.438 |
| mvvault | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 24234 | 1.045 | 0.577 | 0.379 |
| mvvault | atdd | 1 | 2 | no | yes | yes | 2 | 0 | success | red_behavioral | green | 25925 | 1.291 | 0.501 | 0.462 |
| mvvault | atdd | 1 | 3 | no | no | yes | 2 | 0 | success | red_behavioral | green | 50625 | 2.547 | 0.610 | 0.407 |
| mvvault | atdd | 1 | 4 | no | no | yes | 4 | 0 | success | red_behavioral | green | 24838 | 2.309 | 0.630 | 0.452 |
| mvvault | atdd | 1 | 5 | no | no | yes | 6 | 0 | success | red_behavioral | green | 13177 | 1.370 | 0.659 | 0.435 |
| mvvault | atdd | 1 | 6 | no | no | no | 0 | 0 | success | red_behavioral | green | 29635 | 1.665 | 0.689 | 0.485 |
| mvvault | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 22829 | 0.974 | 0.622 | 0.354 |
| mvvault | atdd | 2 | 2 | no | yes | yes | 2 | 0 | success | red_behavioral | green | 26254 | 1.317 | 0.436 | 0.431 |
| mvvault | atdd | 2 | 3 | no | no | yes | 2 | 0 | success | red_behavioral | green | 45254 | 2.216 | 0.497 | 0.289 |
| mvvault | atdd | 2 | 4 | no | no | yes | 3 | 0 | success | red_behavioral | green | 17891 | 1.754 | 0.619 | 0.458 |
| mvvault | atdd | 2 | 5 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 29660 | 1.487 | 0.663 | 0.495 |
| mvvault | atdd | 2 | 6 | no | no | yes | 0 | 0 | success | red_behavioral | green | 28908 | 1.630 | 0.773 | 0.516 |
| mvvault | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 8501 | 0.334 | 0.616 | 0.455 |
| mvvault | baseline | 1 | 2 | no | no | yes | 2 | 0 | success | — | — | 10971 | 0.447 | 0.591 | 0.541 |
| mvvault | baseline | 1 | 3 | no | no | yes | 3 | 0 | success | — | — | 15730 | 0.641 | 0.656 | 0.546 |
| mvvault | baseline | 1 | 4 | no | no | yes | 4 | 0 | success | — | — | 15552 | 0.720 | 0.708 | 0.640 |
| mvvault | baseline | 1 | 5 | no | yes | yes | 8 | 0 | success | — | — | 10735 | 0.622 | 0.772 | 0.642 |
| mvvault | baseline | 1 | 6 | no | no | yes | 0 | 0 | success | — | — | 12645 | 0.716 | 0.791 | 0.675 |
| mvvault | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 8476 | 0.326 | 0.686 | 0.445 |
| mvvault | baseline | 2 | 2 | no | no | yes | 2 | 0 | success | — | — | 11778 | 0.493 | 0.611 | 0.544 |
| mvvault | baseline | 2 | 3 | no | no | yes | 3 | 0 | success | — | — | 16436 | 0.679 | 0.712 | 0.414 |
| mvvault | baseline | 2 | 4 | no | no | yes | 4 | 0 | success | — | — | 16610 | 0.730 | 0.622 | 0.374 |
| mvvault | baseline | 2 | 5 | no | yes | yes | 10 | 0 | success | — | — | 9804 | 0.489 | 0.666 | 0.351 |
| mvvault | baseline | 2 | 6 | no | no | yes | 0 | 0 | success | — | — | 15989 | 0.737 | 0.658 | 0.384 |
| pwd_manager | atdd | 1 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 22468 | 0.890 | 0.215 | 0.097 |
| pwd_manager | atdd | 1 | 2 | no | no | no | 8 | 0 | success | red_behavioral | green | 25673 | 1.161 | 0.257 | 0.199 |
| pwd_manager | atdd | 1 | 3 | no | no | no | 26 | 0 | success | red_behavioral | green | 44250 | 1.721 | 0.255 | 0.245 |
| pwd_manager | atdd | 1 | 4 | no | no | yes | 60 | 0 | success | red_behavioral | green | 24363 | 1.323 | 0.265 | 0.215 |
| pwd_manager | atdd | 1 | 5 | no | no | no | 67 | 0 | success | red_behavioral | green | 20374 | 1.258 | 0.254 | 0.217 |
| pwd_manager | atdd | 2 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 21069 | 0.819 | 0.230 | 0.099 |
| pwd_manager | atdd | 2 | 2 | no | no | no | 8 | 0 | success | red_behavioral | green | 24313 | 1.104 | 0.409 | 0.197 |
| pwd_manager | atdd | 2 | 3 | no | no | no | 32 | 0 | success | red_behavioral | green | 38317 | 1.653 | 0.559 | 0.183 |
| pwd_manager | atdd | 2 | 4 | no | no | yes | 61 | 2 | success | red_behavioral | green | 25158 | 1.271 | 0.634 | 0.227 |
| pwd_manager | atdd | 2 | 5 | no | no | no | 68 | 0 | success | red_behavioral | green | 23819 | 1.264 | 0.569 | 0.213 |
| pwd_manager | baseline | 1 | 1 | no | no | no | 0 | 0 | success | — | — | 8127 | 0.319 | 0.349 | 0.110 |
| pwd_manager | baseline | 1 | 2 | no | no | no | 6 | 0 | success | — | — | 12381 | 0.508 | 0.471 | 0.183 |
| pwd_manager | baseline | 1 | 3 | no | no | no | 24 | 0 | success | — | — | 14877 | 0.649 | 0.485 | 0.196 |
| pwd_manager | baseline | 1 | 4 | no | no | yes | 53 | 0 | success | — | — | 12904 | 0.600 | 0.520 | 0.192 |
| pwd_manager | baseline | 1 | 5 | no | no | no | 62 | 0 | success | — | — | 13254 | 0.615 | 0.513 | 0.174 |
| pwd_manager | baseline | 2 | 1 | no | no | no | 0 | 0 | success | — | — | 7146 | 0.281 | 0.247 | 0.114 |
| pwd_manager | baseline | 2 | 2 | no | no | no | 7 | 0 | success | — | — | 10773 | 0.451 | 0.396 | 0.227 |
| pwd_manager | baseline | 2 | 3 | no | no | no | 30 | 0 | success | — | — | 13718 | 0.588 | 0.516 | 0.181 |
| pwd_manager | baseline | 2 | 4 | no | no | yes | 57 | 0 | success | — | — | 10337 | 0.505 | 0.533 | 0.237 |
| pwd_manager | baseline | 2 | 5 | no | no | no | 64 | 0 | success | — | — | 13882 | 0.685 | 0.535 | 0.228 |
| recli | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 16272 | 0.667 | 0.725 | 0.309 |
| recli | atdd | 1 | 2 | no | no | yes | 3 | 0 | success | red_behavioral | green | 27272 | 1.188 | 0.610 | 0.403 |
| recli | atdd | 1 | 3 | no | no | no | 4 | 0 | success | red_behavioral | green | 40081 | 1.746 | 0.590 | 0.357 |
| recli | atdd | 1 | 4 | no | no | no | 12 | 0 | success | red_behavioral | green | 17267 | 0.936 | 0.543 | 0.350 |
| recli | atdd | 1 | 5 | no | no | no | 15 | 0 | success | red_behavioral | green | 14262 | 0.738 | 0.522 | 0.342 |
| recli | atdd | 1 | 6 | no | no | no | 21 | 0 | success | red_behavioral | green | 12581 | 0.731 | 0.494 | 0.333 |
| recli | atdd | 1 | 7 | no | no | no | 42 | 0 | success | red_behavioral | green | 29483 | 1.372 | 0.425 | 0.311 |
| recli | atdd | 1 | 8 | no | no | no | 92 | 41 | success | red_behavioral | green | 61394 | 3.153 | 0.447 | 0.297 |
| recli | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 13690 | 0.597 | 0.564 | 0.146 |
| recli | atdd | 2 | 2 | no | no | yes | 5 | 0 | success | red_behavioral | green | 27584 | 1.239 | 0.541 | 0.170 |
| recli | atdd | 2 | 3 | no | no | yes | 7 | 0 | success | red_behavioral | green | 27545 | 1.252 | 0.567 | 0.179 |
| recli | atdd | 2 | 4 | no | no | no | 14 | 0 | success | red_behavioral | green | 15703 | 0.842 | 0.530 | 0.183 |
| recli | atdd | 2 | 5 | no | yes | yes | 16 | 0 | success | red_behavioral | green | 10625 | 0.649 | 0.513 | 0.176 |
| recli | atdd | 2 | 6 | no | no | no | 16 | 0 | success | red_behavioral | green | 16191 | 0.896 | 0.470 | 0.181 |
| recli | atdd | 2 | 7 | no | no | no | 37 | 0 | success | red_behavioral | green | 27558 | 1.462 | 0.457 | 0.196 |
| recli | atdd | 2 | 8 | no | no | no | 69 | 22 | success | red_behavioral | green | 62665 | 3.188 | 0.511 | 0.217 |
| recli | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 27780 | 0.907 | 0.558 | 0.195 |
| recli | baseline | 1 | 2 | no | no | yes | 6 | 0 | success | — | — | 30392 | 1.205 | 0.680 | 0.180 |
| recli | baseline | 1 | 3 | no | no | no | 9 | 0 | success | — | — | 39455 | 1.785 | 0.639 | 0.172 |
| recli | baseline | 1 | 4 | no | no | no | 17 | 0 | success | — | — | 16328 | 0.739 | 0.609 | 0.177 |
| recli | baseline | 1 | 5 | no | no | no | 19 | 0 | success | — | — | 6088 | 0.307 | 0.598 | 0.175 |
| recli | baseline | 1 | 6 | no | no | no | 25 | 0 | success | — | — | 11397 | 0.571 | 0.581 | 0.188 |
| recli | baseline | 1 | 7 | no | no | no | 40 | 0 | success | — | — | 23672 | 1.088 | 0.545 | 0.194 |
| recli | baseline | 1 | 8 | no | no | no | 91 | 34 | success | — | — | 187 | 2.176 | 0.552 | 0.197 |
| recli | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 22279 | 0.704 | 0.442 | 0.156 |
| recli | baseline | 2 | 2 | no | no | yes | 2 | 0 | success | — | — | 19924 | 0.869 | 0.478 | 0.202 |
| recli | baseline | 2 | 3 | no | no | no | 6 | 1 | success | — | — | 34570 | 1.409 | 0.612 | 0.170 |
| recli | baseline | 2 | 4 | no | no | no | 14 | 0 | success | — | — | 16032 | 0.787 | 0.569 | 0.187 |
| recli | baseline | 2 | 5 | no | yes | yes | 17 | 0 | success | — | — | 5941 | 0.301 | 0.555 | 0.185 |
| recli | baseline | 2 | 6 | no | no | no | 17 | 0 | success | — | — | 12607 | 0.716 | 0.538 | 0.197 |
| recli | baseline | 2 | 7 | no | no | no | 38 | 0 | success | — | — | 27399 | 1.264 | 0.512 | 0.213 |
| recli | baseline | 2 | 8 | no | no | no | 88 | 38 | success | — | — | 36812 | 1.614 | 0.512 | 0.220 |
| rejector | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 30991 | 1.263 | 0.778 | 0.474 |
| rejector | atdd | 1 | 2 | no | no | no | 0 | 0 | success | red_behavioral | green | 35686 | 1.573 | 0.786 | 0.444 |
| rejector | atdd | 1 | 3 | no | no | yes | 1 | 0 | success | red_behavioral | green | 29884 | 1.562 | 0.811 | 0.438 |
| rejector | atdd | 1 | 4 | no | yes | yes | 2 | 0 | success | red_behavioral | green | 41420 | 2.123 | 0.827 | 0.471 |
| rejector | atdd | 1 | 5 | no | no | yes | 3 | 1 | max_turns | red_behavioral | nondeterministic | 68146 | 3.379 | 0.808 | 0.417 |
| rejector | atdd | 2 | 1 | no | no | no | 0 | 0 | success | red_behavioral | green | 42295 | 1.813 | 0.717 | 0.561 |
| rejector | atdd | 2 | 2 | no | no | no | 1 | 0 | success | red_behavioral | green | 48637 | 2.407 | 0.759 | 0.587 |
| rejector | atdd | 2 | 3 | no | no | yes | 4 | 0 | success | red_behavioral | green | 25578 | 1.375 | 0.767 | 0.598 |
| rejector | atdd | 2 | 4 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 42859 | 2.083 | 0.800 | 0.572 |
| rejector | atdd | 2 | 5 | no | no | yes | 6 | 1 | success | red_behavioral | green | 63860 | 3.098 | 0.803 | 0.473 |
| rejector | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 17502 | 0.597 | 0.655 | 0.518 |
| rejector | baseline | 1 | 2 | no | no | no | 0 | 0 | success | — | — | 19191 | 0.776 | 0.712 | 0.537 |
| rejector | baseline | 1 | 3 | no | no | yes | 1 | 0 | success | — | — | 14103 | 0.726 | 0.696 | 0.517 |
| rejector | baseline | 1 | 4 | no | no | no | 2 | 0 | success | — | — | 25486 | 1.196 | 0.787 | 0.540 |
| rejector | baseline | 1 | 5 | no | no | no | 3 | 0 | success | — | — | 40625 | 1.872 | 0.798 | 0.514 |
| rejector | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 13904 | 0.517 | 0.821 | 0.330 |
| rejector | baseline | 2 | 2 | no | no | no | 0 | 0 | success | — | — | 20657 | 0.814 | 0.837 | 0.494 |
| rejector | baseline | 2 | 3 | no | no | yes | 2 | 1 | success | — | — | 16402 | 0.715 | 0.869 | 0.484 |
| rejector | baseline | 2 | 4 | no | yes | yes | 3 | 0 | success | — | — | 24083 | 1.084 | 0.897 | 0.511 |
| rejector | baseline | 2 | 5 | no | no | yes | 3 | 0 | success | — | — | 37434 | 1.564 | 0.863 | 0.466 |
| sheeteval | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 27786 | 1.189 | 0.518 | 0.228 |
| sheeteval | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 23947 | 1.199 | 0.530 | 0.139 |
| sheeteval | atdd | 1 | 3 | no | no | yes | 0 | 0 | success | red_behavioral | green | 50004 | 2.157 | 0.589 | 0.342 |
| sheeteval | atdd | 1 | 4 | no | no | yes | 2 | 0 | success | red_behavioral | green | 26759 | 1.454 | 0.624 | 0.453 |
| sheeteval | atdd | 1 | 5 | no | no | yes | 5 | 0 | success | red_behavioral | green | 25181 | 1.380 | 0.633 | 0.451 |
| sheeteval | atdd | 1 | 6 | no | no | yes | 7 | 0 | success | red_behavioral | green | 31345 | 1.563 | 0.679 | 0.429 |
| sheeteval | atdd | 1 | 7 | no | no | no | 11 | 0 | success | red_behavioral | green | 26779 | 1.544 | 0.708 | 0.447 |
| sheeteval | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18763 | 0.835 | 0.534 | 0.195 |
| sheeteval | atdd | 2 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 22664 | 1.006 | 0.786 | 0.333 |
| sheeteval | atdd | 2 | 3 | no | no | yes | 1 | 0 | success | red_behavioral | green | 33690 | 1.471 | 0.673 | 0.288 |
| sheeteval | atdd | 2 | 4 | no | no | yes | 4 | 0 | success | red_behavioral | green | 25150 | 1.242 | 0.707 | 0.290 |
| sheeteval | atdd | 2 | 5 | no | no | yes | 7 | 0 | success | red_behavioral | green | 27788 | 1.476 | 0.725 | 0.274 |
| sheeteval | atdd | 2 | 6 | no | no | yes | 9 | 0 | success | red_behavioral | green | 33900 | 1.684 | 0.778 | 0.251 |
| sheeteval | atdd | 2 | 7 | no | no | no | 14 | 0 | success | red_behavioral | green | 28030 | 1.532 | 0.790 | 0.265 |
| sheeteval | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 7743 | 0.295 | 0.599 | 0.184 |
| sheeteval | baseline | 1 | 2 | no | no | yes | 1 | 0 | success | — | — | 12435 | 0.486 | 0.582 | 0.199 |
| sheeteval | baseline | 1 | 3 | no | no | yes | 3 | 0 | success | — | — | 19806 | 0.717 | 0.643 | 0.383 |
| sheeteval | baseline | 1 | 4 | no | no | yes | 5 | 0 | success | — | — | 17416 | 0.842 | 0.660 | 0.424 |
| sheeteval | baseline | 1 | 5 | no | no | yes | 8 | 0 | success | — | — | 10919 | 0.604 | 0.686 | 0.463 |
| sheeteval | baseline | 1 | 6 | no | no | yes | 9 | 0 | success | — | — | 20611 | 0.967 | 0.723 | 0.436 |
| sheeteval | baseline | 1 | 7 | no | no | no | 11 | 0 | success | — | — | 8602 | 0.463 | 0.724 | 0.490 |
| sheeteval | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 7189 | 0.280 | 0.388 | 0.229 |
| sheeteval | baseline | 2 | 2 | no | no | yes | 0 | 0 | success | — | — | 8808 | 0.358 | 0.673 | 0.193 |
| sheeteval | baseline | 2 | 3 | no | no | yes | 2 | 0 | success | — | — | 20926 | 0.731 | 0.711 | 0.327 |
| sheeteval | baseline | 2 | 4 | no | no | yes | 4 | 0 | success | — | — | 10239 | 0.468 | 0.723 | 0.307 |
| sheeteval | baseline | 2 | 5 | no | no | yes | 7 | 0 | success | — | — | 11039 | 0.506 | 0.731 | 0.403 |
| sheeteval | baseline | 2 | 6 | no | no | yes | 8 | 0 | success | — | — | 24342 | 0.990 | 0.811 | 0.267 |
| sheeteval | baseline | 2 | 7 | no | no | no | 10 | 0 | success | — | — | 14925 | 0.703 | 0.810 | 0.314 |
| sith | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 40110 | 1.439 | 0.741 | 0.377 |
| sith | atdd | 1 | 2 | no | no | yes | 1 | 0 | success | red_behavioral | green | 62752 | 2.396 | 0.799 | 0.222 |
| sith | atdd | 1 | 3 | no | no | yes | 2 | 0 | success | red_behavioral | green | 29915 | 1.475 | 0.792 | 0.225 |
| sith | atdd | 1 | 4 | no | no | no | 3 | 0 | success | red_behavioral | green | 49652 | 2.343 | 0.811 | 0.254 |
| sith | atdd | 1 | 5 | no | no | no | 18 | 0 | success | red_behavioral | green | 52524 | 2.114 | 0.826 | 0.270 |
| sith | atdd | 1 | 6 | no | no | no | 20 | 0 | success | red_behavioral | green | 34616 | 1.739 | 0.820 | 0.260 |
| sith | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 40924 | 1.435 | 0.794 | 0.399 |
| sith | atdd | 2 | 2 | no | no | no | 1 | 0 | success | red_behavioral | green | 59869 | 2.355 | 0.781 | 0.424 |
| sith | atdd | 2 | 3 | no | no | yes | 6 | 0 | success | red_behavioral | green | 34026 | 1.742 | 0.757 | 0.400 |
| sith | atdd | 2 | 4 | no | no | no | 7 | 0 | success | red_behavioral | green | 53179 | 2.416 | 0.762 | 0.388 |
| sith | atdd | 2 | 5 | no | no | no | 16 | 0 | success | red_behavioral | green | 39953 | 1.604 | 0.801 | 0.374 |
| sith | atdd | 2 | 6 | no | no | no | 25 | 0 | success | red_behavioral | green | 40405 | 1.848 | 0.786 | 0.383 |
| sith | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 72554 | 2.420 | 0.795 | 0.344 |
| sith | baseline | 1 | 2 | no | no | yes | 0 | 0 | success | — | — | 93936 | 3.846 | 0.846 | 0.354 |
| sith | baseline | 1 | 3 | no | no | yes | 1 | 0 | success | — | — | 23356 | 1.207 | 0.855 | 0.352 |
| sith | baseline | 1 | 4 | no | no | no | 3 | 0 | success | — | — | 53987 | 2.465 | 0.850 | 0.338 |
| sith | baseline | 1 | 5 | no | no | no | 10 | 0 | success | — | — | 38199 | 1.433 | 0.854 | 0.314 |
| sith | baseline | 1 | 6 | no | no | no | 12 | 0 | success | — | — | 34079 | 1.509 | 0.840 | 0.310 |
| sith | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 42987 | 1.406 | 0.862 | 0.459 |
| sith | baseline | 2 | 2 | no | no | no | 0 | 0 | success | — | — | 87883 | 3.241 | 0.828 | 0.385 |
| sith | baseline | 2 | 3 | no | no | yes | 5 | 0 | success | — | — | 23359 | 1.193 | 0.821 | 0.371 |
| sith | baseline | 2 | 4 | no | no | no | 6 | 0 | success | — | — | 47916 | 2.489 | 0.841 | 0.390 |
| sith | baseline | 2 | 5 | no | no | no | 13 | 0 | success | — | — | 39244 | 1.478 | 0.854 | 0.381 |
| sith | baseline | 2 | 6 | no | no | no | 15 | 0 | success | — | — | 27357 | 1.399 | 0.846 | 0.373 |
| textdrop | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 14320 | 0.631 | 0.000 | 0.204 |
| textdrop | atdd | 1 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 10300 | 1.268 | 0.653 | 0.229 |
| textdrop | atdd | 1 | 3 | no | no | yes | 2 | 0 | success | red_behavioral | green | 14151 | 1.353 | 0.684 | 0.240 |
| textdrop | atdd | 1 | 4 | no | no | yes | 3 | 0 | success | red_behavioral | green | 22227 | 1.068 | 0.650 | 0.223 |
| textdrop | atdd | 1 | 5 | no | yes | yes | 5 | 0 | success | red_behavioral | green | 9328 | 0.932 | 0.628 | 0.229 |
| textdrop | atdd | 1 | 6 | no | no | yes | 5 | 0 | success | red_behavioral | green | 27129 | 1.303 | 0.591 | 0.230 |
| textdrop | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 7216 | 0.601 | 0.000 | 0.218 |
| textdrop | atdd | 2 | 2 | no | no | yes | 0 | 0 | success | red_behavioral | green | 26097 | 1.141 | 0.445 | 0.249 |
| textdrop | atdd | 2 | 3 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 19761 | 1.019 | 0.530 | 0.229 |
| textdrop | atdd | 2 | 4 | no | no | yes | 1 | 0 | success | red_behavioral | green | 20022 | 0.948 | 0.543 | 0.224 |
| textdrop | atdd | 2 | 5 | no | yes | yes | 3 | 0 | success | red_behavioral | green | 16585 | 0.827 | 0.583 | 0.219 |
| textdrop | atdd | 2 | 6 | no | no | yes | 3 | 0 | success | red_behavioral | green | 34576 | 1.513 | 0.526 | 0.275 |
| textdrop | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 567 | 0.299 | 0.241 | 0.202 |
| textdrop | baseline | 1 | 2 | no | no | yes | 0 | 0 | success | — | — | 15989 | 0.595 | 0.700 | 0.200 |
| textdrop | baseline | 1 | 3 | no | no | yes | 6 | 0 | success | — | — | 10964 | 0.532 | 0.667 | 0.181 |
| textdrop | baseline | 1 | 4 | no | no | yes | 8 | 0 | success | — | — | 12115 | 0.520 | 0.628 | 0.208 |
| textdrop | baseline | 1 | 5 | no | yes | yes | 10 | 0 | success | — | — | 106 | 0.522 | 0.675 | 0.207 |
| textdrop | baseline | 1 | 6 | no | no | yes | 10 | 0 | success | — | — | 12152 | 0.520 | 0.635 | 0.273 |
| textdrop | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 116 | 0.276 | 0.000 | 0.195 |
| textdrop | baseline | 2 | 2 | no | no | yes | 0 | 0 | success | — | — | 130 | 0.528 | 0.456 | 0.361 |
| textdrop | baseline | 2 | 3 | no | no | yes | 4 | 0 | success | — | — | 13014 | 0.544 | 0.477 | 0.355 |
| textdrop | baseline | 2 | 4 | no | no | yes | 5 | 0 | success | — | — | 14238 | 0.605 | 0.530 | 0.287 |
| textdrop | baseline | 2 | 5 | no | yes | yes | 7 | 0 | success | — | — | 8989 | 0.457 | 0.579 | 0.284 |
| textdrop | baseline | 2 | 6 | no | no | yes | 7 | 0 | success | — | — | 18308 | 0.762 | 0.533 | 0.298 |
| trajectory_api | atdd | 1 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 29779 | 1.264 | 0.694 | 0.354 |
| trajectory_api | atdd | 1 | 2 | no | no | yes | 2 | 0 | success | red_behavioral | green | 24454 | 1.335 | 0.571 | 0.332 |
| trajectory_api | atdd | 1 | 3 | no | no | yes | 4 | 0 | success | red_behavioral | green | 29288 | 1.574 | 0.701 | 0.395 |
| trajectory_api | atdd | 1 | 4 | no | no | no | 6 | 0 | success | red_behavioral | green | 47114 | 2.164 | 0.696 | 0.335 |
| trajectory_api | atdd | 1 | 5 | no | no | no | 65 | 0 | success | red_behavioral | green | 45753 | 2.067 | 0.778 | 0.391 |
| trajectory_api | atdd | 2 | 1 | no | no | yes | 0 | 0 | success | red_behavioral | green | 36048 | 1.497 | 0.714 | 0.299 |
| trajectory_api | atdd | 2 | 2 | no | no | yes | 2 | 0 | success | red_behavioral | green | 28183 | 1.461 | 0.689 | 0.325 |
| trajectory_api | atdd | 2 | 3 | no | no | yes | 4 | 0 | success | red_behavioral | green | 26134 | 1.463 | 0.744 | 0.404 |
| trajectory_api | atdd | 2 | 4 | no | no | yes | 5 | 0 | success | red_behavioral | green | 37950 | 1.815 | 0.784 | 0.362 |
| trajectory_api | atdd | 2 | 5 | no | no | no | 11 | 0 | success | red_behavioral | green | 53624 | 2.487 | 0.818 | 0.384 |
| trajectory_api | baseline | 1 | 1 | no | no | yes | 0 | 0 | success | — | — | 13648 | 0.515 | 0.638 | 0.345 |
| trajectory_api | baseline | 1 | 2 | no | no | yes | 2 | 0 | success | — | — | 14350 | 0.618 | 0.582 | 0.323 |
| trajectory_api | baseline | 1 | 3 | no | no | yes | 4 | 0 | success | — | — | 100 | 0.576 | 0.686 | 0.407 |
| trajectory_api | baseline | 1 | 4 | no | no | yes | 8 | 0 | success | — | — | 24131 | 0.943 | 0.725 | 0.378 |
| trajectory_api | baseline | 1 | 5 | no | no | no | 15 | 0 | success | — | — | 31747 | 1.325 | 0.757 | 0.421 |
| trajectory_api | baseline | 2 | 1 | no | no | yes | 0 | 0 | success | — | — | 140 | 0.578 | 0.760 | 0.431 |
| trajectory_api | baseline | 2 | 2 | no | no | yes | 2 | 0 | success | — | — | 14498 | 0.627 | 0.651 | 0.352 |
| trajectory_api | baseline | 2 | 3 | no | no | yes | 4 | 0 | success | — | — | 175 | 0.647 | 0.738 | 0.434 |
| trajectory_api | baseline | 2 | 4 | no | no | yes | 8 | 0 | success | — | — | 28719 | 1.227 | 0.741 | 0.381 |
| trajectory_api | baseline | 2 | 5 | no | no | no | 15 | 0 | success | — | — | 33336 | 1.398 | 0.770 | 0.413 |
| xjq | atdd | 1 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 8190 | 0.392 | 0.586 | 0.780 |
| xjq | atdd | 1 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 12825 | 0.599 | 0.832 | 0.515 |
| xjq | atdd | 1 | 3 | no | no | yes | 0 | 0 | success | red_behavioral | green | 14251 | 0.705 | 0.684 | 0.442 |
| xjq | atdd | 1 | 4 | no | yes | yes | 1 | 0 | success | red_behavioral | green | 11611 | 0.639 | 0.724 | 0.485 |
| xjq | atdd | 1 | 5 | no | no | yes | 1 | 0 | success | red_behavioral | green | 10744 | 0.583 | 0.713 | 0.470 |
| xjq | atdd | 2 | 1 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 9091 | 0.420 | 0.000 | 0.764 |
| xjq | atdd | 2 | 2 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 18247 | 0.749 | 0.697 | 0.377 |
| xjq | atdd | 2 | 3 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 13327 | 0.641 | 0.709 | 0.355 |
| xjq | atdd | 2 | 4 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 12334 | 0.641 | 0.740 | 0.380 |
| xjq | atdd | 2 | 5 | yes | yes | yes | 0 | 0 | success | red_behavioral | green | 13733 | 0.692 | 0.740 | 0.401 |
| xjq | baseline | 1 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 3150 | 0.138 | 0.500 | 0.479 |
| xjq | baseline | 1 | 2 | no | no | yes | 0 | 0 | success | — | — | 7140 | 0.337 | 0.734 | 0.758 |
| xjq | baseline | 1 | 3 | no | no | yes | 1 | 0 | success | — | — | 4522 | 0.209 | 0.670 | 0.609 |
| xjq | baseline | 1 | 4 | no | yes | yes | 2 | 0 | success | — | — | 4661 | 0.217 | 0.696 | 0.624 |
| xjq | baseline | 1 | 5 | no | no | yes | 2 | 0 | success | — | — | 6361 | 0.290 | 0.706 | 0.615 |
| xjq | baseline | 2 | 1 | yes | yes | yes | 0 | 0 | success | — | — | 4003 | 0.162 | 0.375 | 0.409 |
| xjq | baseline | 2 | 2 | no | no | no | 0 | 0 | success | — | — | 5547 | 0.229 | 0.686 | 0.420 |
| xjq | baseline | 2 | 3 | no | yes | yes | 3 | 0 | success | — | — | 4621 | 0.204 | 0.537 | 0.398 |
| xjq | baseline | 2 | 4 | no | no | yes | 3 | 0 | success | — | — | 6472 | 0.313 | 0.588 | 0.447 |
| xjq | baseline | 2 | 5 | no | no | yes | 4 | 0 | success | — | — | 4556 | 0.214 | 0.645 | 0.459 |

## Secondary comparisons (B − A, per-problem means)

| metric | Δ_global | 95% CI |
|---|---|---|
| strict_vs_reference_itt | 0.004 | [-0.030, 0.045] |
| strict_rate_evaluated | 0.004 | [-0.030, 0.045] |
| isolated_rate_itt | -0.008 | [-0.051, 0.036] |
| core_rate_itt | -0.042 | [-0.091, 0.002] |
| regression_failures | 2.657 | [-4.129, 12.286] |
| regression_breakages | -0.914 | [-2.186, -0.029] |
| estimated_api_equivalent_usd | 3.270 | [2.642, 3.846] |
| output_tokens | 63262.800 | [48695.629, 76272.914] |
| total_turns | 75.629 | [64.571, 86.557] |
| wall_seconds | 911.224 | [677.120, 1150.572] |
| cost_slope_per_checkpoint | 0.054 | [0.027, 0.081] |
| mean_erosion | -0.056 | [-0.082, -0.034] |
| mean_verbosity | 0.028 | [0.003, 0.055] |
| final_erosion | -0.050 | [-0.073, -0.030] |
| final_verbosity | 0.025 | [-0.003, 0.053] |

## Notes
- `est. API-equiv. USD` is the CLI's client-side estimate at API list prices — **not** the subscription bill; incremental subscription cost is not observable.
- Erosion/verbosity: `scb-check` 0.1.3 on production code only (test files removed by the same rule for both arms).
- RED/GREEN measure workflow adherence on the agent's own tests, not correctness.
- `earlier-test failures` (upstream `regression_failures`): failing hidden tests from earlier checkpoints, so one miss is counted again at every later checkpoint. `breakages`: earlier hidden tests that passed at the previous checkpoint and fail now (something that worked was broken).
- Threats to validity and limits: see docs/protocol.md and docs/security.md.
