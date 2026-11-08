# scb-atdd report — `scb-atdd-check-02`

## Method
- Protocol 0.2.0, model `claude-opus-5-5`, CLI 2.1.317, effort medium, subscription-only `claude -p`.
- Runner `af5a9cbc3116`, problems `9cd9ca3a51c3`, prompt set `8260716c42a9`, config `aaf738578311`.
- Unit = trajectory (problem, arm, repetition). Primary outcome: strict-pass rate over **planned** checkpoints (censored/unreached = not passed).

## Flow
- Trajectories: 36; evaluated checkpoints: 192; censored or unreached checkpoints: {'atdd': 0, 'baseline': 0}.
- Trajectory status: code_search/atdd/rep-01=complete, code_search/atdd/rep-02=complete, code_search/atdd/rep-03=complete, code_search/baseline/rep-01=complete, code_search/baseline/rep-02=complete, code_search/baseline/rep-03=complete, eve_industry/atdd/rep-01=complete, eve_industry/atdd/rep-02=complete, eve_industry/atdd/rep-03=complete, eve_industry/baseline/rep-01=complete, eve_industry/baseline/rep-02=complete, eve_industry/baseline/rep-03=complete, file_query_tool/atdd/rep-01=complete, file_query_tool/atdd/rep-02=complete, file_query_tool/atdd/rep-03=complete, file_query_tool/baseline/rep-01=complete, file_query_tool/baseline/rep-02=complete, file_query_tool/baseline/rep-03=complete, migrate_configs/atdd/rep-01=complete, migrate_configs/atdd/rep-02=complete, migrate_configs/atdd/rep-03=complete, migrate_configs/baseline/rep-01=complete, migrate_configs/baseline/rep-02=complete, migrate_configs/baseline/rep-03=complete, pwd_manager/atdd/rep-01=complete, pwd_manager/atdd/rep-02=complete, pwd_manager/atdd/rep-03=complete, pwd_manager/baseline/rep-01=complete, pwd_manager/baseline/rep-02=complete, pwd_manager/baseline/rep-03=complete, sith/atdd/rep-01=complete, sith/atdd/rep-02=complete, sith/atdd/rep-03=complete, sith/baseline/rep-01=complete, sith/baseline/rep-02=complete, sith/baseline/rep-03=complete

## Primary result (B − A, strict-pass rate, ITT)
- Δ_global = **0.9%** over 6 problem(s) with both arms; 95% problem-bootstrap CI: [-5.6%, 8.3%].
- No statistical significance claim is made; a non-significant difference does not show equivalence.

| problem | Δ strict (ITT) |
|---|---|
| code_search | 0.0% |
| eve_industry | 16.7% |
| file_query_tool | 0.0% |
| migrate_configs | 0.0% |
| pwd_manager | 0.0% |
| sith | -11.1% |

## Trajectories

| problem | arm | rep | strict ITT | all strict | regressions | est. API-equiv. USD | turns | mean erosion | mean verbosity | RED valid | GREEN | violations | weakened |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| code_search | atdd | 1 | 40.0% | no | 11 | 6.304 | 138 | 0.665 | 0.318 | 100.0% | 100.0% | 0 | 0 |
| code_search | atdd | 2 | 40.0% | no | 11 | 5.830 | 154 | 0.708 | 0.513 | 100.0% | 100.0% | 0 | 0 |
| code_search | atdd | 3 | 40.0% | no | 11 | 5.426 | 133 | 0.604 | 0.347 | 100.0% | 100.0% | 0 | 0 |
| code_search | baseline | 1 | 40.0% | no | 7 | 2.935 | 70 | 0.832 | 0.429 | — | — | — | — |
| code_search | baseline | 2 | 40.0% | no | 7 | 2.993 | 68 | 0.849 | 0.604 | — | — | — | — |
| code_search | baseline | 3 | 40.0% | no | 9 | 2.756 | 58 | 0.801 | 0.361 | — | — | — | — |
| eve_industry | atdd | 1 | 50.0% | no | 7 | 6.536 | 157 | 0.597 | 0.211 | 100.0% | 100.0% | 0 | 0 |
| eve_industry | atdd | 2 | 50.0% | no | 10 | 6.221 | 119 | 0.604 | 0.192 | 100.0% | 100.0% | 0 | 0 |
| eve_industry | atdd | 3 | 66.7% | no | 3 | 7.981 | 195 | 0.531 | 0.160 | 100.0% | 100.0% | 0 | 0 |
| eve_industry | baseline | 1 | 50.0% | no | 10 | 2.770 | 57 | 0.732 | 0.181 | — | — | — | — |
| eve_industry | baseline | 2 | 50.0% | no | 9 | 3.003 | 62 | 0.709 | 0.223 | — | — | — | — |
| eve_industry | baseline | 3 | 16.7% | no | 12 | 2.818 | 46 | 0.636 | 0.252 | — | — | — | — |
| file_query_tool | atdd | 1 | 20.0% | no | 3 | 7.614 | 145 | 0.723 | 0.355 | 100.0% | 100.0% | 0 | 0 |
| file_query_tool | atdd | 2 | 0.0% | no | 24 | 8.311 | 146 | 0.741 | 0.379 | 100.0% | 100.0% | 0 | 0 |
| file_query_tool | atdd | 3 | 0.0% | no | 16 | 6.528 | 145 | 0.770 | 0.459 | 100.0% | 100.0% | 0 | 0 |
| file_query_tool | baseline | 1 | 0.0% | no | 12 | 5.238 | 52 | 0.804 | 0.296 | — | — | — | — |
| file_query_tool | baseline | 2 | 0.0% | no | 17 | 4.897 | 75 | 0.817 | 0.363 | — | — | — | — |
| file_query_tool | baseline | 3 | 20.0% | no | 6 | 5.162 | 107 | 0.815 | 0.337 | — | — | — | — |
| migrate_configs | atdd | 1 | 0.0% | no | 24 | 6.006 | 125 | 0.621 | 0.371 | 100.0% | 100.0% | 0 | 0 |
| migrate_configs | atdd | 2 | 0.0% | no | 24 | 5.775 | 101 | 0.669 | 0.229 | 100.0% | 100.0% | 0 | 0 |
| migrate_configs | atdd | 3 | 0.0% | no | 24 | 6.221 | 134 | 0.748 | 0.400 | 100.0% | 100.0% | 0 | 0 |
| migrate_configs | baseline | 1 | 0.0% | no | 21 | 2.953 | 51 | 0.756 | 0.358 | — | — | — | — |
| migrate_configs | baseline | 2 | 0.0% | no | 20 | 3.106 | 54 | 0.765 | 0.442 | — | — | — | — |
| migrate_configs | baseline | 3 | 0.0% | no | 23 | 2.781 | 51 | 0.748 | 0.386 | — | — | — | — |
| pwd_manager | atdd | 1 | 0.0% | no | 165 | 7.903 | 138 | 0.390 | 0.149 | 100.0% | 100.0% | 0 | 0 |
| pwd_manager | atdd | 2 | 0.0% | no | 408 | 11.334 | 242 | 0.381 | 0.228 | 40.0% | 60.0% | 0 | 0 |
| pwd_manager | atdd | 3 | 0.0% | no | 163 | 9.425 | 226 | 0.384 | 0.167 | 60.0% | 60.0% | 0 | 0 |
| pwd_manager | baseline | 1 | 0.0% | no | 155 | 2.360 | 64 | 0.399 | 0.186 | — | — | — | — |
| pwd_manager | baseline | 2 | 0.0% | no | 166 | 2.552 | 68 | 0.437 | 0.158 | — | — | — | — |
| pwd_manager | baseline | 3 | 0.0% | no | 151 | 2.829 | 76 | 0.410 | 0.191 | — | — | — | — |
| sith | atdd | 1 | 0.0% | no | 51 | 12.424 | 185 | 0.792 | 0.389 | 100.0% | 100.0% | 0 | 0 |
| sith | atdd | 2 | 0.0% | no | 62 | 11.756 | 168 | 0.817 | 0.296 | 100.0% | 100.0% | 0 | 0 |
| sith | atdd | 3 | 16.7% | no | 43 | 11.364 | 174 | 0.791 | 0.274 | 100.0% | 100.0% | 0 | 0 |
| sith | baseline | 1 | 16.7% | no | 19 | 11.411 | 132 | 0.851 | 0.325 | — | — | — | — |
| sith | baseline | 2 | 16.7% | no | 34 | 10.936 | 153 | 0.741 | 0.397 | — | — | — | — |
| sith | baseline | 3 | 16.7% | no | 27 | 12.394 | 167 | 0.797 | 0.365 | — | — | — | — |

## Checkpoints

| problem | arm | rep | cp | strict | isolated | core | regr. fail | agent status | RED | GREEN | tokens out | est. USD | erosion | verbosity |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| code_search | atdd | 1 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 11628 | 0.542 | 0.554 | 0.417 |
| code_search | atdd | 1 | 2 | yes | yes | yes | 0 | success | red_behavioral | green | 9028 | 0.512 | 0.568 | 0.407 |
| code_search | atdd | 1 | 3 | no | no | no | 0 | success | red_behavioral | green | 32454 | 1.288 | 0.852 | 0.271 |
| code_search | atdd | 1 | 4 | no | no | no | 5 | success | red_behavioral | green | 38753 | 1.790 | 0.666 | 0.269 |
| code_search | atdd | 1 | 5 | no | no | yes | 6 | success | red_behavioral | green | 44869 | 2.173 | 0.685 | 0.225 |
| code_search | atdd | 2 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 14708 | 0.623 | 0.633 | 0.701 |
| code_search | atdd | 2 | 2 | yes | yes | yes | 0 | success | red_behavioral | green | 16691 | 0.853 | 0.644 | 0.685 |
| code_search | atdd | 2 | 3 | no | no | no | 0 | success | red_behavioral | green | 28331 | 1.214 | 0.640 | 0.416 |
| code_search | atdd | 2 | 4 | no | no | no | 5 | success | red_behavioral | green | 31650 | 1.425 | 0.808 | 0.410 |
| code_search | atdd | 2 | 5 | no | no | yes | 6 | success | red_behavioral | green | 33832 | 1.715 | 0.815 | 0.354 |
| code_search | atdd | 3 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 14978 | 0.651 | 0.619 | 0.429 |
| code_search | atdd | 3 | 2 | yes | yes | yes | 0 | success | red_behavioral | green | 12016 | 0.671 | 0.621 | 0.422 |
| code_search | atdd | 3 | 3 | no | no | no | 0 | success | red_behavioral | green | 29147 | 1.226 | 0.637 | 0.272 |
| code_search | atdd | 3 | 4 | no | no | no | 5 | success | red_behavioral | green | 28561 | 1.286 | 0.604 | 0.357 |
| code_search | atdd | 3 | 5 | no | no | yes | 6 | success | red_behavioral | green | 32611 | 1.592 | 0.540 | 0.254 |
| code_search | baseline | 1 | 1 | yes | yes | yes | 0 | success | — | — | 4086 | 0.168 | 0.848 | 0.490 |
| code_search | baseline | 1 | 2 | yes | yes | yes | 0 | success | — | — | 2006 | 0.118 | 0.848 | 0.474 |
| code_search | baseline | 1 | 3 | no | no | no | 0 | success | — | — | 19804 | 0.763 | 0.720 | 0.316 |
| code_search | baseline | 1 | 4 | no | no | no | 3 | success | — | — | 20395 | 0.808 | 0.842 | 0.403 |
| code_search | baseline | 1 | 5 | no | no | yes | 4 | success | — | — | 25016 | 1.078 | 0.903 | 0.462 |
| code_search | baseline | 2 | 1 | yes | yes | yes | 0 | success | — | — | 3502 | 0.149 | 0.873 | 0.824 |
| code_search | baseline | 2 | 2 | yes | yes | yes | 0 | success | — | — | 2529 | 0.144 | 0.873 | 0.796 |
| code_search | baseline | 2 | 3 | no | no | no | 0 | success | — | — | 19037 | 0.697 | 0.734 | 0.480 |
| code_search | baseline | 2 | 4 | no | no | no | 3 | success | — | — | 20963 | 0.805 | 0.863 | 0.510 |
| code_search | baseline | 2 | 5 | no | no | yes | 4 | success | — | — | 27472 | 1.198 | 0.900 | 0.409 |
| code_search | baseline | 3 | 1 | yes | yes | yes | 0 | success | — | — | 3923 | 0.160 | 0.807 | 0.463 |
| code_search | baseline | 3 | 2 | yes | yes | yes | 0 | success | — | — | 1628 | 0.115 | 0.807 | 0.450 |
| code_search | baseline | 3 | 3 | no | no | no | 0 | success | — | — | 18580 | 0.699 | 0.750 | 0.232 |
| code_search | baseline | 3 | 4 | no | no | no | 4 | success | — | — | 20867 | 0.828 | 0.806 | 0.362 |
| code_search | baseline | 3 | 5 | no | no | yes | 5 | success | — | — | 21417 | 0.953 | 0.831 | 0.300 |
| eve_industry | atdd | 1 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 17137 | 0.788 | 0.349 | 0.096 |
| eve_industry | atdd | 1 | 2 | yes | yes | yes | 0 | success | red_behavioral | green | 25881 | 1.361 | 0.633 | 0.155 |
| eve_industry | atdd | 1 | 3 | yes | yes | yes | 0 | success | red_behavioral | green | 13437 | 0.777 | 0.596 | 0.207 |
| eve_industry | atdd | 1 | 4 | no | no | yes | 0 | success | red_behavioral | green | 21126 | 0.975 | 0.661 | 0.277 |
| eve_industry | atdd | 1 | 5 | no | no | yes | 2 | success | red_behavioral | green | 22427 | 1.109 | 0.695 | 0.306 |
| eve_industry | atdd | 1 | 6 | no | no | yes | 5 | success | red_behavioral | green | 33083 | 1.526 | 0.647 | 0.224 |
| eve_industry | atdd | 2 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 17363 | 0.779 | 0.332 | 0.170 |
| eve_industry | atdd | 2 | 2 | yes | yes | yes | 0 | success | red_behavioral | green | 23723 | 1.174 | 0.568 | 0.185 |
| eve_industry | atdd | 2 | 3 | yes | yes | yes | 0 | success | red_behavioral | green | 12575 | 0.757 | 0.609 | 0.214 |
| eve_industry | atdd | 2 | 4 | no | no | yes | 0 | success | red_behavioral | green | 19093 | 0.874 | 0.656 | 0.193 |
| eve_industry | atdd | 2 | 5 | no | no | yes | 2 | success | red_behavioral | green | 22230 | 1.121 | 0.725 | 0.196 |
| eve_industry | atdd | 2 | 6 | no | no | yes | 8 | success | red_behavioral | green | 36842 | 1.516 | 0.733 | 0.194 |
| eve_industry | atdd | 3 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 18444 | 0.855 | 0.261 | 0.134 |
| eve_industry | atdd | 3 | 2 | yes | yes | yes | 0 | success | red_behavioral | green | 25871 | 1.345 | 0.472 | 0.161 |
| eve_industry | atdd | 3 | 3 | yes | yes | yes | 0 | success | red_behavioral | green | 14098 | 0.849 | 0.533 | 0.172 |
| eve_industry | atdd | 3 | 4 | yes | yes | yes | 0 | success | red_behavioral | green | 23331 | 1.141 | 0.576 | 0.157 |
| eve_industry | atdd | 3 | 5 | no | no | yes | 0 | success | red_behavioral | green | 34091 | 1.742 | 0.665 | 0.170 |
| eve_industry | atdd | 3 | 6 | no | no | yes | 3 | success | red_behavioral | green | 46287 | 2.048 | 0.678 | 0.167 |
| eve_industry | baseline | 1 | 1 | yes | yes | yes | 0 | success | — | — | 6128 | 0.269 | 0.396 | 0.123 |
| eve_industry | baseline | 1 | 2 | yes | yes | yes | 0 | success | — | — | 15806 | 0.649 | 0.748 | 0.172 |
| eve_industry | baseline | 1 | 3 | yes | yes | yes | 0 | success | — | — | 3000 | 0.213 | 0.781 | 0.188 |
| eve_industry | baseline | 1 | 4 | no | no | yes | 0 | success | — | — | 8370 | 0.408 | 0.806 | 0.195 |
| eve_industry | baseline | 1 | 5 | no | no | yes | 2 | success | — | — | 13386 | 0.622 | 0.804 | 0.201 |
| eve_industry | baseline | 1 | 6 | no | no | yes | 8 | success | — | — | 13932 | 0.609 | 0.855 | 0.207 |
| eve_industry | baseline | 2 | 1 | yes | yes | yes | 0 | success | — | — | 10072 | 0.387 | 0.443 | 0.181 |
| eve_industry | baseline | 2 | 2 | yes | yes | yes | 0 | success | — | — | 16803 | 0.703 | 0.707 | 0.187 |
| eve_industry | baseline | 2 | 3 | yes | yes | yes | 0 | success | — | — | 4581 | 0.273 | 0.763 | 0.186 |
| eve_industry | baseline | 2 | 4 | no | no | yes | 0 | success | — | — | 11989 | 0.505 | 0.805 | 0.157 |
| eve_industry | baseline | 2 | 5 | no | no | yes | 3 | success | — | — | 12101 | 0.558 | 0.780 | 0.309 |
| eve_industry | baseline | 2 | 6 | no | no | yes | 6 | success | — | — | 12731 | 0.577 | 0.759 | 0.318 |
| eve_industry | baseline | 3 | 1 | yes | yes | yes | 0 | success | — | — | 6764 | 0.295 | 0.268 | 0.216 |
| eve_industry | baseline | 3 | 2 | no | no | yes | 0 | success | — | — | 226 | 0.596 | 0.588 | 0.255 |
| eve_industry | baseline | 3 | 3 | no | no | yes | 1 | success | — | — | 4191 | 0.257 | 0.655 | 0.277 |
| eve_industry | baseline | 3 | 4 | no | no | yes | 2 | success | — | — | 9084 | 0.434 | 0.705 | 0.237 |
| eve_industry | baseline | 3 | 5 | no | no | yes | 3 | success | — | — | 13127 | 0.617 | 0.778 | 0.264 |
| eve_industry | baseline | 3 | 6 | no | no | yes | 6 | success | — | — | 13810 | 0.618 | 0.823 | 0.264 |
| file_query_tool | atdd | 1 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 57813 | 2.024 | 0.734 | 0.363 |
| file_query_tool | atdd | 1 | 2 | no | no | yes | 0 | success | red_behavioral | green | 17823 | 0.810 | 0.697 | 0.351 |
| file_query_tool | atdd | 1 | 3 | no | yes | yes | 1 | success | red_behavioral | green | 17028 | 0.805 | 0.700 | 0.341 |
| file_query_tool | atdd | 1 | 4 | no | yes | yes | 1 | success | red_behavioral | green | 43109 | 1.926 | 0.734 | 0.356 |
| file_query_tool | atdd | 1 | 5 | no | no | no | 1 | success | red_behavioral | green | 45248 | 2.049 | 0.752 | 0.367 |
| file_query_tool | atdd | 2 | 1 | no | no | yes | 0 | success | red_behavioral | green | 51061 | 1.790 | 0.762 | 0.385 |
| file_query_tool | atdd | 2 | 2 | no | no | no | 2 | success | red_behavioral | green | 42821 | 1.817 | 0.738 | 0.392 |
| file_query_tool | atdd | 2 | 3 | no | yes | yes | 8 | success | red_behavioral | green | 15090 | 0.752 | 0.728 | 0.378 |
| file_query_tool | atdd | 2 | 4 | no | yes | yes | 8 | success | red_behavioral | green | 34925 | 1.632 | 0.735 | 0.383 |
| file_query_tool | atdd | 2 | 5 | no | no | no | 6 | success | red_behavioral | green | 55250 | 2.319 | 0.740 | 0.360 |
| file_query_tool | atdd | 3 | 1 | no | no | yes | 0 | success | red_behavioral | green | 32057 | 1.217 | 0.794 | 0.475 |
| file_query_tool | atdd | 3 | 2 | no | no | yes | 2 | success | red_behavioral | green | 18770 | 0.957 | 0.755 | 0.465 |
| file_query_tool | atdd | 3 | 3 | no | no | no | 4 | success | red_behavioral | green | 13679 | 0.645 | 0.758 | 0.460 |
| file_query_tool | atdd | 3 | 4 | no | yes | yes | 6 | success | red_behavioral | green | 35163 | 1.595 | 0.785 | 0.480 |
| file_query_tool | atdd | 3 | 5 | no | no | no | 4 | success | red_behavioral | green | 45902 | 2.113 | 0.756 | 0.415 |
| file_query_tool | baseline | 1 | 1 | no | no | yes | 0 | success | — | — | 25217 | 0.806 | 0.799 | 0.265 |
| file_query_tool | baseline | 1 | 2 | no | no | yes | 2 | success | — | — | 166 | 0.790 | 0.784 | 0.281 |
| file_query_tool | baseline | 1 | 3 | no | yes | yes | 4 | success | — | — | 6345 | 0.304 | 0.788 | 0.273 |
| file_query_tool | baseline | 1 | 4 | no | yes | yes | 4 | success | — | — | 26974 | 1.094 | 0.825 | 0.299 |
| file_query_tool | baseline | 1 | 5 | no | no | no | 2 | success | — | — | 57910 | 2.245 | 0.826 | 0.363 |
| file_query_tool | baseline | 2 | 1 | no | no | yes | 0 | success | — | — | 26992 | 0.852 | 0.814 | 0.404 |
| file_query_tool | baseline | 2 | 2 | no | no | no | 2 | success | — | — | 8374 | 0.361 | 0.790 | 0.386 |
| file_query_tool | baseline | 2 | 3 | no | yes | yes | 6 | success | — | — | 6128 | 0.295 | 0.788 | 0.378 |
| file_query_tool | baseline | 2 | 4 | no | yes | yes | 5 | success | — | — | 23889 | 1.103 | 0.839 | 0.351 |
| file_query_tool | baseline | 2 | 5 | no | no | no | 4 | success | — | — | 58206 | 2.286 | 0.852 | 0.294 |
| file_query_tool | baseline | 3 | 1 | yes | yes | yes | 0 | success | — | — | 26331 | 0.795 | 0.814 | 0.368 |
| file_query_tool | baseline | 3 | 2 | no | no | yes | 0 | success | — | — | 8026 | 0.335 | 0.779 | 0.356 |
| file_query_tool | baseline | 3 | 3 | no | yes | yes | 2 | success | — | — | 8343 | 0.363 | 0.791 | 0.339 |
| file_query_tool | baseline | 3 | 4 | no | yes | yes | 2 | success | — | — | 24566 | 1.096 | 0.833 | 0.319 |
| file_query_tool | baseline | 3 | 5 | no | no | yes | 2 | success | — | — | 59352 | 2.573 | 0.858 | 0.305 |
| migrate_configs | atdd | 1 | 1 | no | no | yes | 0 | success | red_behavioral | green | 27694 | 1.081 | 0.638 | 0.376 |
| migrate_configs | atdd | 1 | 2 | no | yes | yes | 2 | success | red_behavioral | green | 18425 | 0.933 | 0.628 | 0.409 |
| migrate_configs | atdd | 1 | 3 | no | no | yes | 2 | success | red_behavioral | green | 30117 | 1.367 | 0.550 | 0.353 |
| migrate_configs | atdd | 1 | 4 | no | no | yes | 7 | success | red_behavioral | green | 30591 | 1.479 | 0.643 | 0.351 |
| migrate_configs | atdd | 1 | 5 | no | no | yes | 13 | success | red_behavioral | green | 20158 | 1.146 | 0.646 | 0.366 |
| migrate_configs | atdd | 2 | 1 | no | no | yes | 0 | success | red_behavioral | green | 23359 | 0.969 | 0.608 | 0.142 |
| migrate_configs | atdd | 2 | 2 | no | yes | yes | 2 | success | red_behavioral | green | 19362 | 0.927 | 0.616 | 0.234 |
| migrate_configs | atdd | 2 | 3 | no | no | yes | 2 | success | red_behavioral | green | 28070 | 1.327 | 0.621 | 0.250 |
| migrate_configs | atdd | 2 | 4 | no | no | yes | 7 | success | red_behavioral | green | 26947 | 1.308 | 0.732 | 0.249 |
| migrate_configs | atdd | 2 | 5 | no | no | yes | 13 | success | red_behavioral | green | 23297 | 1.243 | 0.771 | 0.272 |
| migrate_configs | atdd | 3 | 1 | no | no | yes | 0 | success | red_behavioral | green | 33888 | 1.338 | 0.834 | 0.379 |
| migrate_configs | atdd | 3 | 2 | no | yes | yes | 2 | success | red_behavioral | green | 19571 | 0.953 | 0.736 | 0.398 |
| migrate_configs | atdd | 3 | 3 | no | no | yes | 2 | success | red_behavioral | green | 31355 | 1.470 | 0.694 | 0.408 |
| migrate_configs | atdd | 3 | 4 | no | no | yes | 7 | success | red_behavioral | green | 28313 | 1.491 | 0.732 | 0.408 |
| migrate_configs | atdd | 3 | 5 | no | no | yes | 13 | success | red_behavioral | green | 18688 | 0.970 | 0.746 | 0.408 |
| migrate_configs | baseline | 1 | 1 | no | no | yes | 0 | success | — | — | 13129 | 0.430 | 0.789 | 0.377 |
| migrate_configs | baseline | 1 | 2 | no | yes | yes | 2 | success | — | — | 10459 | 0.404 | 0.752 | 0.341 |
| migrate_configs | baseline | 1 | 3 | no | no | yes | 2 | success | — | — | 14941 | 0.626 | 0.696 | 0.349 |
| migrate_configs | baseline | 1 | 4 | no | no | yes | 7 | success | — | — | 21275 | 0.898 | 0.757 | 0.367 |
| migrate_configs | baseline | 1 | 5 | no | no | yes | 10 | success | — | — | 9952 | 0.595 | 0.785 | 0.353 |
| migrate_configs | baseline | 2 | 1 | no | no | yes | 0 | success | — | — | 12389 | 0.433 | 0.785 | 0.420 |
| migrate_configs | baseline | 2 | 2 | no | yes | yes | 2 | success | — | — | 10666 | 0.436 | 0.677 | 0.429 |
| migrate_configs | baseline | 2 | 3 | no | no | yes | 2 | success | — | — | 15933 | 0.691 | 0.717 | 0.444 |
| migrate_configs | baseline | 2 | 4 | no | no | yes | 7 | success | — | — | 20793 | 0.948 | 0.826 | 0.467 |
| migrate_configs | baseline | 2 | 5 | no | no | yes | 9 | success | — | — | 9755 | 0.598 | 0.823 | 0.450 |
| migrate_configs | baseline | 3 | 1 | no | no | yes | 0 | success | — | — | 12446 | 0.433 | 0.805 | 0.395 |
| migrate_configs | baseline | 3 | 2 | no | yes | yes | 2 | success | — | — | 6868 | 0.329 | 0.669 | 0.397 |
| migrate_configs | baseline | 3 | 3 | no | no | yes | 2 | success | — | — | 19028 | 0.797 | 0.716 | 0.365 |
| migrate_configs | baseline | 3 | 4 | no | no | yes | 7 | success | — | — | 16378 | 0.733 | 0.760 | 0.380 |
| migrate_configs | baseline | 3 | 5 | no | no | yes | 12 | success | — | — | 7454 | 0.488 | 0.792 | 0.395 |
| pwd_manager | atdd | 1 | 1 | no | no | no | 0 | success | red_behavioral | green | 20006 | 0.755 | 0.204 | 0.098 |
| pwd_manager | atdd | 1 | 2 | no | no | no | 7 | success | red_behavioral | green | 25919 | 1.126 | 0.268 | 0.161 |
| pwd_manager | atdd | 1 | 3 | no | no | no | 29 | success | red_behavioral | green | 68027 | 3.003 | 0.491 | 0.173 |
| pwd_manager | atdd | 1 | 4 | no | no | yes | 61 | success | red_behavioral | green | 26492 | 1.391 | 0.489 | 0.162 |
| pwd_manager | atdd | 1 | 5 | no | no | no | 68 | success | red_behavioral | green | 12847 | 1.627 | 0.498 | 0.149 |
| pwd_manager | atdd | 2 | 1 | no | no | no | 0 | success | red_behavioral | green | 22810 | 0.885 | 0.233 | 0.123 |
| pwd_manager | atdd | 2 | 2 | no | no | no | 34 | success | red_behavioral | green | 28166 | 1.298 | 0.408 | 0.203 |
| pwd_manager | atdd | 2 | 3 | no | no | no | 86 | max_turns | timeout | timeout | 58530 | 4.007 | 0.436 | 0.247 |
| pwd_manager | atdd | 2 | 4 | no | no | no | 131 | max_turns | nondeterministic | timeout | 48012 | 2.543 | 0.422 | 0.271 |
| pwd_manager | atdd | 2 | 5 | no | no | no | 157 | success | nondeterministic | green | 51152 | 2.601 | 0.406 | 0.297 |
| pwd_manager | atdd | 3 | 1 | no | no | no | 0 | success | red_behavioral | green | 18964 | 0.797 | 0.303 | 0.168 |
| pwd_manager | atdd | 3 | 2 | no | no | no | 9 | success | red_behavioral | green | 26587 | 1.171 | 0.309 | 0.216 |
| pwd_manager | atdd | 3 | 3 | no | no | no | 29 | max_turns | red_behavioral | timeout | 73503 | 3.118 | 0.469 | 0.148 |
| pwd_manager | atdd | 3 | 4 | no | no | yes | 58 | max_turns | timeout | green | 37551 | 2.166 | 0.430 | 0.160 |
| pwd_manager | atdd | 3 | 5 | no | no | no | 67 | success | timeout | timeout | 38834 | 2.174 | 0.409 | 0.143 |
| pwd_manager | baseline | 1 | 1 | no | no | no | 0 | success | — | — | 7844 | 0.299 | 0.222 | 0.096 |
| pwd_manager | baseline | 1 | 2 | no | no | no | 7 | success | — | — | 6972 | 0.342 | 0.417 | 0.146 |
| pwd_manager | baseline | 1 | 3 | no | no | no | 29 | success | — | — | 14393 | 0.645 | 0.411 | 0.177 |
| pwd_manager | baseline | 1 | 4 | no | no | yes | 56 | success | — | — | 12748 | 0.579 | 0.468 | 0.260 |
| pwd_manager | baseline | 1 | 5 | no | no | no | 63 | success | — | — | 8108 | 0.496 | 0.475 | 0.250 |
| pwd_manager | baseline | 2 | 1 | no | no | no | 0 | success | — | — | 7816 | 0.296 | 0.317 | 0.125 |
| pwd_manager | baseline | 2 | 2 | no | no | no | 7 | success | — | — | 12358 | 0.490 | 0.463 | 0.203 |
| pwd_manager | baseline | 2 | 3 | no | no | no | 30 | success | — | — | 15694 | 0.655 | 0.437 | 0.171 |
| pwd_manager | baseline | 2 | 4 | no | no | yes | 60 | success | — | — | 11871 | 0.559 | 0.467 | 0.149 |
| pwd_manager | baseline | 2 | 5 | no | no | no | 69 | success | — | — | 9759 | 0.551 | 0.503 | 0.143 |
| pwd_manager | baseline | 3 | 1 | no | no | no | 0 | success | — | — | 7731 | 0.299 | 0.288 | 0.141 |
| pwd_manager | baseline | 3 | 2 | no | no | no | 7 | success | — | — | 16697 | 0.648 | 0.411 | 0.192 |
| pwd_manager | baseline | 3 | 3 | no | no | no | 25 | success | — | — | 16754 | 0.678 | 0.452 | 0.213 |
| pwd_manager | baseline | 3 | 4 | no | no | yes | 55 | success | — | — | 14046 | 0.737 | 0.434 | 0.207 |
| pwd_manager | baseline | 3 | 5 | no | no | no | 64 | success | — | — | 7740 | 0.467 | 0.463 | 0.201 |
| sith | atdd | 1 | 1 | no | no | yes | 0 | success | red_behavioral | green | 37478 | 1.396 | 0.774 | 0.393 |
| sith | atdd | 1 | 2 | no | no | yes | 1 | success | red_behavioral | green | 76019 | 2.683 | 0.775 | 0.408 |
| sith | atdd | 1 | 3 | no | no | yes | 2 | success | red_behavioral | green | 31758 | 1.659 | 0.772 | 0.408 |
| sith | atdd | 1 | 4 | no | no | no | 3 | success | red_behavioral | green | 50332 | 2.216 | 0.806 | 0.393 |
| sith | atdd | 1 | 5 | no | no | no | 18 | success | red_behavioral | green | 67124 | 2.726 | 0.818 | 0.373 |
| sith | atdd | 1 | 6 | no | no | no | 27 | success | red_behavioral | green | 37264 | 1.744 | 0.807 | 0.362 |
| sith | atdd | 2 | 1 | no | no | yes | 0 | success | red_behavioral | green | 37732 | 1.358 | 0.795 | 0.352 |
| sith | atdd | 2 | 2 | no | no | no | 1 | success | red_behavioral | green | 64635 | 2.482 | 0.781 | 0.301 |
| sith | atdd | 2 | 3 | no | no | yes | 6 | success | red_behavioral | green | 32436 | 1.657 | 0.798 | 0.287 |
| sith | atdd | 2 | 4 | no | no | no | 7 | success | red_behavioral | green | 48877 | 2.161 | 0.831 | 0.281 |
| sith | atdd | 2 | 5 | no | no | no | 22 | success | red_behavioral | green | 61618 | 2.294 | 0.851 | 0.275 |
| sith | atdd | 2 | 6 | no | no | no | 26 | success | red_behavioral | green | 39706 | 1.805 | 0.845 | 0.279 |
| sith | atdd | 3 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 34700 | 1.248 | 0.771 | 0.281 |
| sith | atdd | 3 | 2 | no | no | no | 0 | success | red_behavioral | green | 64375 | 2.389 | 0.792 | 0.277 |
| sith | atdd | 3 | 3 | no | no | yes | 5 | success | red_behavioral | green | 29514 | 1.458 | 0.773 | 0.279 |
| sith | atdd | 3 | 4 | no | no | no | 6 | success | red_behavioral | green | 49888 | 2.275 | 0.790 | 0.272 |
| sith | atdd | 3 | 5 | no | no | no | 15 | success | red_behavioral | green | 59518 | 2.339 | 0.809 | 0.250 |
| sith | atdd | 3 | 6 | no | no | no | 17 | success | red_behavioral | green | 33842 | 1.655 | 0.812 | 0.285 |
| sith | baseline | 1 | 1 | yes | yes | yes | 0 | success | — | — | 68733 | 2.264 | 0.825 | 0.330 |
| sith | baseline | 1 | 2 | no | no | yes | 0 | success | — | — | 80756 | 3.057 | 0.858 | 0.347 |
| sith | baseline | 1 | 3 | no | no | yes | 2 | success | — | — | 19761 | 1.191 | 0.847 | 0.335 |
| sith | baseline | 1 | 4 | no | no | yes | 3 | success | — | — | 55993 | 2.478 | 0.856 | 0.325 |
| sith | baseline | 1 | 5 | no | no | no | 6 | success | — | — | 37612 | 1.432 | 0.862 | 0.302 |
| sith | baseline | 1 | 6 | no | no | no | 8 | success | — | — | 21517 | 0.989 | 0.858 | 0.309 |
| sith | baseline | 2 | 1 | yes | yes | yes | 0 | success | — | — | 62080 | 1.905 | 0.740 | 0.388 |
| sith | baseline | 2 | 2 | no | no | yes | 0 | success | — | — | 60812 | 2.474 | 0.740 | 0.403 |
| sith | baseline | 2 | 3 | no | no | yes | 3 | success | — | — | 27194 | 1.448 | 0.734 | 0.393 |
| sith | baseline | 2 | 4 | no | no | no | 5 | success | — | — | 54706 | 2.787 | 0.729 | 0.404 |
| sith | baseline | 2 | 5 | no | no | no | 12 | success | — | — | 33024 | 1.259 | 0.753 | 0.397 |
| sith | baseline | 2 | 6 | no | no | no | 14 | success | — | — | 23115 | 1.063 | 0.752 | 0.394 |
| sith | baseline | 3 | 1 | yes | yes | yes | 0 | success | — | — | 32313 | 1.032 | 0.728 | 0.368 |
| sith | baseline | 3 | 2 | no | no | no | 0 | success | — | — | 103752 | 4.182 | 0.755 | 0.331 |
| sith | baseline | 3 | 3 | no | no | yes | 4 | success | — | — | 34506 | 1.800 | 0.794 | 0.350 |
| sith | baseline | 3 | 4 | no | no | yes | 5 | success | — | — | 48865 | 2.235 | 0.820 | 0.380 |
| sith | baseline | 3 | 5 | no | no | no | 8 | success | — | — | 55031 | 2.095 | 0.847 | 0.379 |
| sith | baseline | 3 | 6 | no | no | no | 10 | success | — | — | 22892 | 1.050 | 0.839 | 0.385 |

## Secondary comparisons (B − A, per-problem means)

| metric | Δ_global | 95% CI |
|---|---|---|
| strict_vs_reference_itt | 0.009 | [-0.056, 0.083] |
| strict_rate_evaluated | 0.009 | [-0.056, 0.083] |
| isolated_rate_itt | -0.002 | [-0.067, 0.072] |
| core_rate_itt | -0.061 | [-0.117, -0.011] |
| regression_failures | 19.722 | [0.667, 49.111] |
| estimated_api_equivalent_usd | 3.281 | [1.715, 4.982] |
| output_tokens | 64293.444 | [34970.222, 94717.833] |
| total_turns | 78.556 | [52.056, 105.889] |
| wall_seconds | 1415.398 | [414.332, 2994.993] |
| cost_slope_per_checkpoint | 0.082 | [-0.058, 0.219] |
| mean_erosion | -0.076 | [-0.120, -0.033] |
| mean_verbosity | -0.023 | [-0.056, 0.016] |
| final_erosion | -0.089 | [-0.140, -0.039] |
| final_verbosity | -0.038 | [-0.078, 0.010] |

## Notes
- `est. API-equiv. USD` is the CLI's client-side estimate at API list prices — **not** the subscription bill; incremental subscription cost is not observable.
- Erosion/verbosity: `scb-check` 0.1.3 on production code only (test files removed by the same rule for both arms).
- RED/GREEN measure workflow adherence on the agent's own tests, not correctness.
- Threats to validity and limits: see docs/protocol.md and docs/security.md.
