# scb-atdd report — `scb-atdd-pilot`

## Method
- Protocol 0.1.0, model `claude-opus-5-5`, CLI 2.1.317, effort medium, subscription-only `claude -p`.
- Runner `af5a9cbc3116`, problems `9cd9ca3a51c3`, prompt set `70e87a177294`, config `412c1d45214c`.
- Unit = trajectory (problem, arm, repetition). Primary outcome: strict-pass rate over **planned** checkpoints (censored/unreached = not passed).

## Flow
- Trajectories: 36; evaluated checkpoints: 192; censored or unreached checkpoints: {'atdd': 0, 'baseline': 0}.
- Trajectory status: code_search/atdd/rep-01=complete, code_search/atdd/rep-02=complete, code_search/atdd/rep-03=complete, code_search/baseline/rep-01=complete, code_search/baseline/rep-02=complete, code_search/baseline/rep-03=complete, eve_industry/atdd/rep-01=complete, eve_industry/atdd/rep-02=complete, eve_industry/atdd/rep-03=complete, eve_industry/baseline/rep-01=complete, eve_industry/baseline/rep-02=complete, eve_industry/baseline/rep-03=complete, file_query_tool/atdd/rep-01=complete, file_query_tool/atdd/rep-02=complete, file_query_tool/atdd/rep-03=complete, file_query_tool/baseline/rep-01=complete, file_query_tool/baseline/rep-02=complete, file_query_tool/baseline/rep-03=complete, migrate_configs/atdd/rep-01=complete, migrate_configs/atdd/rep-02=complete, migrate_configs/atdd/rep-03=complete, migrate_configs/baseline/rep-01=complete, migrate_configs/baseline/rep-02=complete, migrate_configs/baseline/rep-03=complete, pwd_manager/atdd/rep-01=complete, pwd_manager/atdd/rep-02=complete, pwd_manager/atdd/rep-03=complete, pwd_manager/baseline/rep-01=complete, pwd_manager/baseline/rep-02=complete, pwd_manager/baseline/rep-03=complete, sith/atdd/rep-01=complete, sith/atdd/rep-02=complete, sith/atdd/rep-03=complete, sith/baseline/rep-01=complete, sith/baseline/rep-02=complete, sith/baseline/rep-03=complete

## Primary result (B − A, strict-pass rate, ITT)
- Δ_global = **-2.4%** over 6 problem(s) with both arms; 95% problem-bootstrap CI: [-10.0%, 4.6%].
- No statistical significance claim is made; a non-significant difference does not show equivalence.

| problem | Δ strict (ITT) |
|---|---|
| code_search | 0.0% |
| eve_industry | 11.1% |
| file_query_tool | -20.0% |
| migrate_configs | 0.0% |
| pwd_manager | 0.0% |
| sith | -5.6% |

## Trajectories

| problem | arm | rep | strict ITT | all strict | regressions | est. API-equiv. USD | turns | mean erosion | mean verbosity | RED valid | GREEN | violations | weakened |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| code_search | atdd | 1 | 40.0% | no | 11 | 6.842 | 146 | 0.601 | 0.368 | 100.0% | 20.0% | 0 | 0 |
| code_search | atdd | 2 | 40.0% | no | 9 | 6.526 | 135 | 0.498 | 0.324 | 100.0% | 20.0% | 0 | 0 |
| code_search | atdd | 3 | 40.0% | no | 12 | 5.716 | 135 | 0.540 | 0.329 | 100.0% | 40.0% | 0 | 0 |
| code_search | baseline | 1 | 40.0% | no | 10 | 3.074 | 62 | 0.852 | 0.573 | — | — | — | — |
| code_search | baseline | 2 | 40.0% | no | 10 | 2.860 | 57 | 0.769 | 0.547 | — | — | — | — |
| code_search | baseline | 3 | 40.0% | no | 9 | 2.703 | 64 | 0.787 | 0.599 | — | — | — | — |
| eve_industry | atdd | 1 | 50.0% | no | 7 | 6.278 | 145 | 0.625 | 0.156 | 100.0% | 83.3% | 0 | 0 |
| eve_industry | atdd | 2 | 50.0% | no | 5 | 6.852 | 145 | 0.593 | 0.181 | 100.0% | 66.7% | 0 | 0 |
| eve_industry | atdd | 3 | 50.0% | no | 10 | 7.196 | 151 | 0.506 | 0.218 | 100.0% | 83.3% | 0 | 0 |
| eve_industry | baseline | 1 | 16.7% | no | 16 | 3.201 | 61 | 0.666 | 0.264 | — | — | — | — |
| eve_industry | baseline | 2 | 50.0% | no | 16 | 3.588 | 79 | 0.640 | 0.206 | — | — | — | — |
| eve_industry | baseline | 3 | 50.0% | no | 14 | 3.260 | 63 | 0.615 | 0.209 | — | — | — | — |
| file_query_tool | atdd | 1 | 0.0% | no | 6 | 7.306 | 135 | 0.620 | 0.233 | 100.0% | 20.0% | 0 | 0 |
| file_query_tool | atdd | 2 | 0.0% | no | 13 | 7.023 | 132 | 0.771 | 0.254 | 100.0% | 80.0% | 0 | 0 |
| file_query_tool | atdd | 3 | 0.0% | no | 16 | 8.113 | 151 | 0.699 | 0.284 | 100.0% | 80.0% | 0 | 0 |
| file_query_tool | baseline | 1 | 20.0% | no | 8 | 5.414 | 85 | 0.873 | 0.240 | — | — | — | — |
| file_query_tool | baseline | 2 | 20.0% | no | 6 | 5.495 | 98 | 0.800 | 0.279 | — | — | — | — |
| file_query_tool | baseline | 3 | 20.0% | no | 6 | 4.749 | 63 | 0.814 | 0.283 | — | — | — | — |
| migrate_configs | atdd | 1 | 0.0% | no | 27 | 5.878 | 121 | 0.773 | 0.468 | 100.0% | 100.0% | 0 | 0 |
| migrate_configs | atdd | 2 | 0.0% | no | 24 | 5.711 | 119 | 0.659 | 0.311 | 100.0% | 100.0% | 0 | 0 |
| migrate_configs | atdd | 3 | 0.0% | no | 23 | 5.992 | 122 | 0.559 | 0.333 | 100.0% | 100.0% | 0 | 0 |
| migrate_configs | baseline | 1 | 0.0% | no | 20 | 2.751 | 57 | 0.709 | 0.305 | — | — | — | — |
| migrate_configs | baseline | 2 | 0.0% | no | 20 | 2.906 | 54 | 0.717 | 0.272 | — | — | — | — |
| migrate_configs | baseline | 3 | 0.0% | no | 23 | 3.342 | 61 | 0.691 | 0.412 | — | — | — | — |
| pwd_manager | atdd | 1 | 0.0% | no | 154 | 6.598 | 151 | 0.251 | 0.193 | 100.0% | 100.0% | 0 | 0 |
| pwd_manager | atdd | 2 | 0.0% | no | 163 | 6.252 | 148 | 0.248 | 0.158 | 100.0% | 80.0% | 0 | 0 |
| pwd_manager | atdd | 3 | 0.0% | no | 151 | 6.618 | 143 | 0.360 | 0.222 | 100.0% | 20.0% | 0 | 0 |
| pwd_manager | baseline | 1 | 0.0% | no | 164 | 2.276 | 51 | 0.472 | 0.243 | — | — | — | — |
| pwd_manager | baseline | 2 | 0.0% | no | 93 | 2.358 | 67 | 0.515 | 0.185 | — | — | — | — |
| pwd_manager | baseline | 3 | 0.0% | no | 143 | 2.487 | 70 | 0.335 | 0.173 | — | — | — | — |
| sith | atdd | 1 | 16.7% | no | 54 | 12.098 | 197 | 0.694 | 0.209 | 100.0% | 33.3% | 0 | 0 |
| sith | atdd | 2 | 0.0% | no | 57 | 10.994 | 166 | 0.768 | 0.369 | 100.0% | 66.7% | 0 | 0 |
| sith | atdd | 3 | 0.0% | no | 37 | 12.127 | 218 | 0.805 | 0.241 | 100.0% | 100.0% | 0 | 0 |
| sith | baseline | 1 | 16.7% | no | 27 | 10.517 | 124 | 0.803 | 0.283 | — | — | — | — |
| sith | baseline | 2 | 16.7% | no | 35 | 10.679 | 148 | 0.816 | 0.417 | — | — | — | — |
| sith | baseline | 3 | 0.0% | no | 44 | 11.265 | 181 | 0.849 | 0.381 | — | — | — | — |

## Checkpoints

| problem | arm | rep | cp | strict | isolated | core | regr. fail | agent status | RED | GREEN | tokens out | est. USD | erosion | verbosity |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| code_search | atdd | 1 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 18991 | 0.736 | 0.567 | 0.451 |
| code_search | atdd | 1 | 2 | yes | yes | yes | 0 | success | red_behavioral | red_remaining | 11893 | 0.643 | 0.569 | 0.442 |
| code_search | atdd | 1 | 3 | no | no | no | 0 | success | red_behavioral | red_remaining | 37675 | 1.535 | 0.431 | 0.337 |
| code_search | atdd | 1 | 4 | no | no | no | 5 | success | red_behavioral | red_remaining | 40903 | 1.714 | 0.679 | 0.343 |
| code_search | atdd | 1 | 5 | no | no | yes | 6 | success | red_behavioral | red_remaining | 47357 | 2.214 | 0.759 | 0.265 |
| code_search | atdd | 2 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 15053 | 0.659 | 0.556 | 0.480 |
| code_search | atdd | 2 | 2 | yes | yes | yes | 0 | success | red_behavioral | red_remaining | 11937 | 0.628 | 0.556 | 0.451 |
| code_search | atdd | 2 | 3 | no | no | no | 0 | success | red_behavioral | red_remaining | 27106 | 1.168 | 0.547 | 0.302 |
| code_search | atdd | 2 | 4 | no | no | no | 4 | success | red_behavioral | red_remaining | 33484 | 1.397 | 0.436 | 0.222 |
| code_search | atdd | 2 | 5 | no | no | yes | 5 | success | red_behavioral | red_remaining | 58993 | 2.674 | 0.396 | 0.166 |
| code_search | atdd | 3 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 14313 | 0.608 | 0.498 | 0.470 |
| code_search | atdd | 3 | 2 | yes | yes | yes | 0 | success | red_behavioral | green | 10736 | 0.556 | 0.490 | 0.427 |
| code_search | atdd | 3 | 3 | no | no | no | 0 | success | red_behavioral | red_remaining | 28911 | 1.205 | 0.578 | 0.295 |
| code_search | atdd | 3 | 4 | no | no | no | 5 | success | red_behavioral | red_remaining | 36193 | 1.658 | 0.538 | 0.243 |
| code_search | atdd | 3 | 5 | no | no | yes | 7 | success | red_behavioral | red_remaining | 31866 | 1.688 | 0.598 | 0.210 |
| code_search | baseline | 1 | 1 | yes | yes | yes | 0 | success | — | — | 3847 | 0.158 | 0.867 | 0.808 |
| code_search | baseline | 1 | 2 | yes | yes | yes | 0 | success | — | — | 1669 | 0.110 | 0.867 | 0.782 |
| code_search | baseline | 1 | 3 | no | no | no | 0 | success | — | — | 21263 | 0.808 | 0.826 | 0.478 |
| code_search | baseline | 1 | 4 | no | no | no | 4 | success | — | — | 21006 | 0.865 | 0.844 | 0.421 |
| code_search | baseline | 1 | 5 | no | no | yes | 6 | success | — | — | 28063 | 1.132 | 0.855 | 0.377 |
| code_search | baseline | 2 | 1 | yes | yes | yes | 0 | success | — | — | 3764 | 0.157 | 0.861 | 0.796 |
| code_search | baseline | 2 | 2 | yes | yes | yes | 0 | success | — | — | 2208 | 0.126 | 0.861 | 0.770 |
| code_search | baseline | 2 | 3 | no | no | no | 0 | success | — | — | 18137 | 0.690 | 0.784 | 0.501 |
| code_search | baseline | 2 | 4 | no | no | no | 4 | success | — | — | 23565 | 0.951 | 0.698 | 0.366 |
| code_search | baseline | 2 | 5 | no | no | yes | 6 | success | — | — | 21816 | 0.936 | 0.638 | 0.304 |
| code_search | baseline | 3 | 1 | yes | yes | yes | 0 | success | — | — | 3748 | 0.155 | 0.884 | 0.818 |
| code_search | baseline | 3 | 2 | yes | yes | yes | 0 | success | — | — | 2623 | 0.151 | 0.884 | 0.792 |
| code_search | baseline | 3 | 3 | no | no | no | 0 | success | — | — | 18240 | 0.681 | 0.588 | 0.610 |
| code_search | baseline | 3 | 4 | no | no | no | 4 | success | — | — | 19963 | 0.782 | 0.757 | 0.440 |
| code_search | baseline | 3 | 5 | no | no | yes | 5 | success | — | — | 20382 | 0.933 | 0.823 | 0.334 |
| eve_industry | atdd | 1 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 15901 | 0.739 | 0.381 | 0.102 |
| eve_industry | atdd | 1 | 2 | yes | yes | yes | 0 | success | red_behavioral | green | 30186 | 1.339 | 0.634 | 0.101 |
| eve_industry | atdd | 1 | 3 | yes | yes | yes | 0 | success | red_behavioral | green | 13202 | 0.747 | 0.581 | 0.141 |
| eve_industry | atdd | 1 | 4 | no | no | yes | 0 | success | red_behavioral | green | 21725 | 0.979 | 0.686 | 0.192 |
| eve_industry | atdd | 1 | 5 | no | no | yes | 2 | success | red_behavioral | green | 18988 | 0.937 | 0.727 | 0.200 |
| eve_industry | atdd | 1 | 6 | no | no | yes | 5 | success | red_behavioral | red_remaining | 37975 | 1.536 | 0.741 | 0.201 |
| eve_industry | atdd | 2 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 14849 | 0.667 | 0.421 | 0.101 |
| eve_industry | atdd | 2 | 2 | yes | yes | yes | 0 | success | red_behavioral | green | 25282 | 1.255 | 0.617 | 0.108 |
| eve_industry | atdd | 2 | 3 | yes | yes | yes | 0 | success | red_behavioral | green | 12709 | 0.723 | 0.561 | 0.145 |
| eve_industry | atdd | 2 | 4 | no | no | yes | 0 | success | red_behavioral | green | 25388 | 1.055 | 0.653 | 0.239 |
| eve_industry | atdd | 2 | 5 | no | no | yes | 1 | success | red_behavioral | red_remaining | 24487 | 1.198 | 0.681 | 0.248 |
| eve_industry | atdd | 2 | 6 | no | no | yes | 4 | success | red_behavioral | red_remaining | 44928 | 1.956 | 0.627 | 0.245 |
| eve_industry | atdd | 3 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 17345 | 0.773 | 0.313 | 0.169 |
| eve_industry | atdd | 3 | 2 | yes | yes | yes | 0 | success | red_behavioral | green | 33526 | 1.655 | 0.474 | 0.206 |
| eve_industry | atdd | 3 | 3 | yes | yes | yes | 0 | success | red_behavioral | green | 13059 | 0.818 | 0.443 | 0.214 |
| eve_industry | atdd | 3 | 4 | no | no | yes | 0 | success | red_behavioral | green | 18530 | 0.869 | 0.529 | 0.258 |
| eve_industry | atdd | 3 | 5 | no | no | yes | 2 | success | red_behavioral | green | 26581 | 1.305 | 0.618 | 0.238 |
| eve_industry | atdd | 3 | 6 | no | no | yes | 8 | success | red_behavioral | red_remaining | 41673 | 1.776 | 0.660 | 0.223 |
| eve_industry | baseline | 1 | 1 | yes | yes | yes | 0 | success | — | — | 10030 | 0.372 | 0.424 | 0.179 |
| eve_industry | baseline | 1 | 2 | no | no | yes | 0 | success | — | — | 12067 | 0.543 | 0.756 | 0.214 |
| eve_industry | baseline | 1 | 3 | no | yes | yes | 1 | success | — | — | 2970 | 0.200 | 0.710 | 0.222 |
| eve_industry | baseline | 1 | 4 | no | no | yes | 1 | success | — | — | 12418 | 0.529 | 0.688 | 0.285 |
| eve_industry | baseline | 1 | 5 | no | no | yes | 4 | success | — | — | 15041 | 0.659 | 0.679 | 0.319 |
| eve_industry | baseline | 1 | 6 | no | no | yes | 10 | success | — | — | 21679 | 0.897 | 0.739 | 0.367 |
| eve_industry | baseline | 2 | 1 | yes | yes | yes | 0 | success | — | — | 6444 | 0.286 | 0.260 | 0.122 |
| eve_industry | baseline | 2 | 2 | yes | yes | yes | 0 | success | — | — | 12159 | 0.834 | 0.588 | 0.161 |
| eve_industry | baseline | 2 | 3 | yes | yes | yes | 0 | success | — | — | 5532 | 0.299 | 0.650 | 0.182 |
| eve_industry | baseline | 2 | 4 | no | no | yes | 0 | success | — | — | 14901 | 0.713 | 0.745 | 0.195 |
| eve_industry | baseline | 2 | 5 | no | no | yes | 5 | success | — | — | 15146 | 0.719 | 0.796 | 0.194 |
| eve_industry | baseline | 2 | 6 | no | no | yes | 11 | success | — | — | 15851 | 0.737 | 0.803 | 0.383 |
| eve_industry | baseline | 3 | 1 | yes | yes | yes | 0 | success | — | — | 10816 | 0.425 | 0.303 | 0.185 |
| eve_industry | baseline | 3 | 2 | yes | yes | yes | 0 | success | — | — | 12263 | 0.571 | 0.620 | 0.190 |
| eve_industry | baseline | 3 | 3 | yes | yes | yes | 0 | success | — | — | 4722 | 0.258 | 0.652 | 0.191 |
| eve_industry | baseline | 3 | 4 | no | no | yes | 0 | success | — | — | 8647 | 0.402 | 0.661 | 0.200 |
| eve_industry | baseline | 3 | 5 | no | no | yes | 4 | success | — | — | 16838 | 0.723 | 0.674 | 0.212 |
| eve_industry | baseline | 3 | 6 | no | no | yes | 10 | success | — | — | 22231 | 0.881 | 0.779 | 0.280 |
| file_query_tool | atdd | 1 | 1 | no | no | yes | 0 | success | red_behavioral | green | 46420 | 1.608 | 0.646 | 0.232 |
| file_query_tool | atdd | 1 | 2 | no | yes | yes | 2 | success | red_behavioral | red_remaining | 9091 | 1.186 | 0.604 | 0.236 |
| file_query_tool | atdd | 1 | 3 | no | yes | yes | 2 | success | red_behavioral | red_remaining | 17231 | 0.835 | 0.596 | 0.233 |
| file_query_tool | atdd | 1 | 4 | no | yes | yes | 2 | success | red_behavioral | red_remaining | 31412 | 1.490 | 0.618 | 0.227 |
| file_query_tool | atdd | 1 | 5 | no | no | no | 0 | success | red_behavioral | red_remaining | 47715 | 2.186 | 0.637 | 0.239 |
| file_query_tool | atdd | 2 | 1 | no | no | yes | 0 | success | red_behavioral | green | 36113 | 1.285 | 0.814 | 0.266 |
| file_query_tool | atdd | 2 | 2 | no | no | yes | 2 | success | red_behavioral | green | 9892 | 1.155 | 0.759 | 0.263 |
| file_query_tool | atdd | 2 | 3 | no | no | no | 3 | success | red_behavioral | green | 12526 | 0.637 | 0.749 | 0.262 |
| file_query_tool | atdd | 2 | 4 | no | yes | yes | 5 | success | red_behavioral | green | 38988 | 1.707 | 0.750 | 0.239 |
| file_query_tool | atdd | 2 | 5 | no | no | no | 3 | success | red_behavioral | red_remaining | 52154 | 2.240 | 0.784 | 0.239 |
| file_query_tool | atdd | 3 | 1 | no | no | yes | 0 | success | red_behavioral | green | 46452 | 1.576 | 0.725 | 0.276 |
| file_query_tool | atdd | 3 | 2 | no | no | yes | 2 | success | red_behavioral | green | 10233 | 1.242 | 0.684 | 0.279 |
| file_query_tool | atdd | 3 | 3 | no | no | no | 4 | success | red_behavioral | green | 15395 | 0.762 | 0.681 | 0.272 |
| file_query_tool | atdd | 3 | 4 | no | yes | yes | 6 | success | red_behavioral | green | 42072 | 1.820 | 0.698 | 0.284 |
| file_query_tool | atdd | 3 | 5 | no | no | no | 4 | success | red_behavioral | red_remaining | 63898 | 2.713 | 0.706 | 0.307 |
| file_query_tool | baseline | 1 | 1 | yes | yes | yes | 0 | success | — | — | 23780 | 0.754 | 0.892 | 0.218 |
| file_query_tool | baseline | 1 | 2 | no | no | yes | 0 | success | — | — | 8361 | 0.472 | 0.868 | 0.230 |
| file_query_tool | baseline | 1 | 3 | no | yes | yes | 2 | success | — | — | 9105 | 0.406 | 0.869 | 0.225 |
| file_query_tool | baseline | 1 | 4 | no | yes | yes | 3 | success | — | — | 20817 | 0.912 | 0.880 | 0.257 |
| file_query_tool | baseline | 1 | 5 | no | no | no | 3 | success | — | — | 72926 | 2.869 | 0.856 | 0.273 |
| file_query_tool | baseline | 2 | 1 | yes | yes | yes | 0 | success | — | — | 26039 | 0.823 | 0.802 | 0.264 |
| file_query_tool | baseline | 2 | 2 | no | no | yes | 0 | success | — | — | 232 | 0.594 | 0.810 | 0.289 |
| file_query_tool | baseline | 2 | 3 | no | yes | yes | 2 | success | — | — | 8257 | 0.351 | 0.794 | 0.283 |
| file_query_tool | baseline | 2 | 4 | no | yes | yes | 2 | success | — | — | 21055 | 0.900 | 0.821 | 0.269 |
| file_query_tool | baseline | 2 | 5 | no | yes | yes | 2 | success | — | — | 67539 | 2.826 | 0.775 | 0.290 |
| file_query_tool | baseline | 3 | 1 | yes | yes | yes | 0 | success | — | — | 25120 | 0.761 | 0.799 | 0.270 |
| file_query_tool | baseline | 3 | 2 | no | no | yes | 0 | success | — | — | 137 | 0.581 | 0.780 | 0.275 |
| file_query_tool | baseline | 3 | 3 | no | yes | yes | 2 | success | — | — | 9823 | 0.430 | 0.795 | 0.266 |
| file_query_tool | baseline | 3 | 4 | no | yes | yes | 2 | success | — | — | 23706 | 0.976 | 0.842 | 0.280 |
| file_query_tool | baseline | 3 | 5 | no | no | no | 2 | success | — | — | 52301 | 2.001 | 0.854 | 0.323 |
| migrate_configs | atdd | 1 | 1 | no | no | yes | 0 | success | red_behavioral | green | 29136 | 1.135 | 0.736 | 0.422 |
| migrate_configs | atdd | 1 | 2 | no | yes | yes | 3 | success | red_behavioral | green | 19251 | 0.942 | 0.717 | 0.453 |
| migrate_configs | atdd | 1 | 3 | no | no | yes | 3 | success | red_behavioral | green | 26449 | 1.230 | 0.746 | 0.492 |
| migrate_configs | atdd | 1 | 4 | no | no | yes | 8 | success | red_behavioral | green | 32080 | 1.509 | 0.825 | 0.497 |
| migrate_configs | atdd | 1 | 5 | no | no | yes | 13 | success | red_behavioral | green | 20371 | 1.062 | 0.843 | 0.476 |
| migrate_configs | atdd | 2 | 1 | no | no | yes | 0 | success | red_behavioral | green | 23389 | 0.909 | 0.658 | 0.328 |
| migrate_configs | atdd | 2 | 2 | no | yes | yes | 2 | success | red_behavioral | green | 17807 | 0.901 | 0.576 | 0.320 |
| migrate_configs | atdd | 2 | 3 | no | no | yes | 2 | success | red_behavioral | green | 28725 | 1.333 | 0.640 | 0.325 |
| migrate_configs | atdd | 2 | 4 | no | no | yes | 7 | success | red_behavioral | green | 27508 | 1.444 | 0.703 | 0.297 |
| migrate_configs | atdd | 2 | 5 | no | no | yes | 13 | success | red_behavioral | green | 18895 | 1.124 | 0.717 | 0.286 |
| migrate_configs | atdd | 3 | 1 | no | no | yes | 0 | success | red_behavioral | green | 23256 | 0.931 | 0.383 | 0.275 |
| migrate_configs | atdd | 3 | 2 | no | yes | yes | 2 | success | red_behavioral | green | 18634 | 0.906 | 0.510 | 0.333 |
| migrate_configs | atdd | 3 | 3 | no | no | yes | 2 | success | red_behavioral | green | 29402 | 1.372 | 0.548 | 0.361 |
| migrate_configs | atdd | 3 | 4 | no | no | yes | 7 | success | red_behavioral | green | 34205 | 1.677 | 0.653 | 0.337 |
| migrate_configs | atdd | 3 | 5 | no | no | yes | 12 | success | red_behavioral | green | 18935 | 1.106 | 0.699 | 0.357 |
| migrate_configs | baseline | 1 | 1 | no | no | yes | 0 | success | — | — | 10909 | 0.354 | 0.673 | 0.300 |
| migrate_configs | baseline | 1 | 2 | no | yes | yes | 2 | success | — | — | 6901 | 0.291 | 0.656 | 0.357 |
| migrate_configs | baseline | 1 | 3 | no | no | yes | 2 | success | — | — | 18561 | 0.734 | 0.695 | 0.318 |
| migrate_configs | baseline | 1 | 4 | no | no | yes | 7 | success | — | — | 19075 | 0.853 | 0.752 | 0.277 |
| migrate_configs | baseline | 1 | 5 | no | no | yes | 9 | success | — | — | 8949 | 0.519 | 0.771 | 0.271 |
| migrate_configs | baseline | 2 | 1 | no | no | yes | 0 | success | — | — | 13876 | 0.473 | 0.736 | 0.245 |
| migrate_configs | baseline | 2 | 2 | no | yes | yes | 2 | success | — | — | 10504 | 0.442 | 0.646 | 0.268 |
| migrate_configs | baseline | 2 | 3 | no | no | yes | 2 | success | — | — | 14620 | 0.633 | 0.679 | 0.262 |
| migrate_configs | baseline | 2 | 4 | no | no | yes | 7 | success | — | — | 18479 | 0.805 | 0.754 | 0.283 |
| migrate_configs | baseline | 2 | 5 | no | no | yes | 9 | success | — | — | 7295 | 0.552 | 0.771 | 0.300 |
| migrate_configs | baseline | 3 | 1 | no | no | yes | 0 | success | — | — | 16892 | 0.560 | 0.759 | 0.448 |
| migrate_configs | baseline | 3 | 2 | no | yes | yes | 2 | success | — | — | 9647 | 0.412 | 0.627 | 0.443 |
| migrate_configs | baseline | 3 | 3 | no | no | yes | 2 | success | — | — | 21065 | 0.846 | 0.638 | 0.398 |
| migrate_configs | baseline | 3 | 4 | no | no | yes | 7 | success | — | — | 19841 | 0.877 | 0.697 | 0.398 |
| migrate_configs | baseline | 3 | 5 | no | no | yes | 12 | success | — | — | 10431 | 0.648 | 0.732 | 0.372 |
| pwd_manager | atdd | 1 | 1 | no | no | no | 0 | success | red_behavioral | green | 21580 | 0.842 | 0.257 | 0.082 |
| pwd_manager | atdd | 1 | 2 | no | no | no | 7 | success | red_behavioral | green | 38121 | 1.544 | 0.291 | 0.207 |
| pwd_manager | atdd | 1 | 3 | no | no | no | 26 | success | red_behavioral | green | 38062 | 1.600 | 0.226 | 0.231 |
| pwd_manager | atdd | 1 | 4 | no | no | yes | 57 | success | red_behavioral | green | 26027 | 1.363 | 0.242 | 0.229 |
| pwd_manager | atdd | 1 | 5 | no | no | no | 64 | success | red_behavioral | green | 21558 | 1.249 | 0.241 | 0.215 |
| pwd_manager | atdd | 2 | 1 | no | no | no | 0 | success | red_behavioral | green | 23537 | 0.923 | 0.192 | 0.077 |
| pwd_manager | atdd | 2 | 2 | no | no | no | 8 | success | red_behavioral | green | 26931 | 1.264 | 0.246 | 0.198 |
| pwd_manager | atdd | 2 | 3 | no | no | no | 30 | success | red_behavioral | green | 36198 | 1.533 | 0.240 | 0.175 |
| pwd_manager | atdd | 2 | 4 | no | no | yes | 59 | success | red_behavioral | green | 24801 | 1.236 | 0.259 | 0.170 |
| pwd_manager | atdd | 2 | 5 | no | no | no | 66 | success | red_behavioral | timeout | 24572 | 1.297 | 0.305 | 0.170 |
| pwd_manager | atdd | 3 | 1 | no | no | no | 0 | success | red_behavioral | green | 17546 | 0.734 | 0.299 | 0.121 |
| pwd_manager | atdd | 3 | 2 | no | no | no | 4 | success | red_behavioral | red_remaining | 33184 | 1.399 | 0.298 | 0.267 |
| pwd_manager | atdd | 3 | 3 | no | no | no | 24 | success | red_behavioral | red_remaining | 43990 | 1.832 | 0.356 | 0.266 |
| pwd_manager | atdd | 3 | 4 | no | no | yes | 58 | success | red_behavioral | red_remaining | 25026 | 1.300 | 0.414 | 0.238 |
| pwd_manager | atdd | 3 | 5 | no | no | no | 65 | success | red_behavioral | red_remaining | 23467 | 1.354 | 0.431 | 0.217 |
| pwd_manager | baseline | 1 | 1 | no | no | no | 0 | success | — | — | 9228 | 0.331 | 0.261 | 0.127 |
| pwd_manager | baseline | 1 | 2 | no | no | no | 7 | success | — | — | 7701 | 0.352 | 0.423 | 0.227 |
| pwd_manager | baseline | 1 | 3 | no | no | no | 30 | success | — | — | 12826 | 0.551 | 0.514 | 0.222 |
| pwd_manager | baseline | 1 | 4 | no | no | yes | 60 | success | — | — | 12110 | 0.533 | 0.579 | 0.329 |
| pwd_manager | baseline | 1 | 5 | no | no | no | 67 | success | — | — | 10411 | 0.508 | 0.581 | 0.311 |
| pwd_manager | baseline | 2 | 1 | no | no | no | 0 | success | — | — | 8059 | 0.308 | 0.332 | 0.128 |
| pwd_manager | baseline | 2 | 2 | no | no | no | 4 | success | — | — | 10032 | 0.410 | 0.463 | 0.182 |
| pwd_manager | baseline | 2 | 3 | no | no | yes | 21 | success | — | — | 12460 | 0.513 | 0.535 | 0.206 |
| pwd_manager | baseline | 2 | 4 | no | no | yes | 32 | success | — | — | 13645 | 0.596 | 0.595 | 0.185 |
| pwd_manager | baseline | 2 | 5 | no | no | yes | 36 | success | — | — | 11184 | 0.531 | 0.652 | 0.222 |
| pwd_manager | baseline | 3 | 1 | no | no | no | 0 | success | — | — | 8881 | 0.321 | 0.260 | 0.100 |
| pwd_manager | baseline | 3 | 2 | no | no | no | 5 | success | — | — | 13239 | 0.543 | 0.284 | 0.212 |
| pwd_manager | baseline | 3 | 3 | no | no | no | 26 | success | — | — | 10718 | 0.451 | 0.393 | 0.174 |
| pwd_manager | baseline | 3 | 4 | no | no | yes | 53 | success | — | — | 12906 | 0.565 | 0.377 | 0.191 |
| pwd_manager | baseline | 3 | 5 | no | no | no | 59 | success | — | — | 11652 | 0.607 | 0.362 | 0.187 |
| sith | atdd | 1 | 1 | yes | yes | yes | 0 | success | red_behavioral | green | 39218 | 1.379 | 0.640 | 0.254 |
| sith | atdd | 1 | 2 | no | no | no | 0 | success | red_behavioral | green | 62162 | 2.409 | 0.665 | 0.194 |
| sith | atdd | 1 | 3 | no | no | yes | 4 | success | red_behavioral | red_remaining | 40607 | 2.135 | 0.700 | 0.198 |
| sith | atdd | 1 | 4 | no | no | no | 6 | success | red_behavioral | red_remaining | 56915 | 2.369 | 0.689 | 0.206 |
| sith | atdd | 1 | 5 | no | no | no | 21 | success | red_behavioral | red_remaining | 51416 | 2.089 | 0.733 | 0.203 |
| sith | atdd | 1 | 6 | no | no | no | 23 | success | red_behavioral | red_remaining | 34710 | 1.717 | 0.738 | 0.197 |
| sith | atdd | 2 | 1 | no | no | yes | 0 | success | red_behavioral | green | 32491 | 1.197 | 0.745 | 0.431 |
| sith | atdd | 2 | 2 | no | no | no | 1 | success | red_behavioral | green | 55492 | 2.302 | 0.763 | 0.407 |
| sith | atdd | 2 | 3 | no | no | yes | 5 | success | red_behavioral | green | 32411 | 1.622 | 0.767 | 0.376 |
| sith | atdd | 2 | 4 | no | no | no | 6 | success | red_behavioral | green | 55140 | 2.303 | 0.743 | 0.344 |
| sith | atdd | 2 | 5 | no | no | no | 21 | success | red_behavioral | red_remaining | 53247 | 2.076 | 0.794 | 0.335 |
| sith | atdd | 2 | 6 | no | no | no | 24 | success | red_behavioral | red_remaining | 32721 | 1.494 | 0.795 | 0.322 |
| sith | atdd | 3 | 1 | no | no | yes | 0 | success | red_behavioral | green | 28361 | 1.046 | 0.777 | 0.245 |
| sith | atdd | 3 | 2 | no | no | no | 1 | success | red_behavioral | green | 75240 | 2.966 | 0.804 | 0.256 |
| sith | atdd | 3 | 3 | no | no | yes | 5 | success | red_behavioral | green | 43670 | 2.103 | 0.796 | 0.230 |
| sith | atdd | 3 | 4 | no | no | no | 6 | success | red_behavioral | green | 49467 | 2.324 | 0.805 | 0.231 |
| sith | atdd | 3 | 5 | no | no | no | 11 | success | red_behavioral | green | 46299 | 1.843 | 0.831 | 0.240 |
| sith | atdd | 3 | 6 | no | no | no | 14 | success | red_behavioral | green | 37949 | 1.844 | 0.814 | 0.246 |
| sith | baseline | 1 | 1 | yes | yes | yes | 0 | success | — | — | 67598 | 2.068 | 0.735 | 0.244 |
| sith | baseline | 1 | 2 | no | no | no | 0 | success | — | — | 66371 | 2.632 | 0.794 | 0.280 |
| sith | baseline | 1 | 3 | no | no | yes | 4 | success | — | — | 29708 | 1.666 | 0.795 | 0.269 |
| sith | baseline | 1 | 4 | no | no | yes | 5 | success | — | — | 42303 | 1.872 | 0.818 | 0.286 |
| sith | baseline | 1 | 5 | no | no | no | 8 | success | — | — | 35339 | 1.303 | 0.840 | 0.307 |
| sith | baseline | 1 | 6 | no | no | no | 10 | success | — | — | 21387 | 0.976 | 0.835 | 0.315 |
| sith | baseline | 2 | 1 | yes | yes | yes | 0 | success | — | — | 42796 | 1.403 | 0.779 | 0.509 |
| sith | baseline | 2 | 2 | no | no | yes | 0 | success | — | — | 59138 | 2.324 | 0.811 | 0.447 |
| sith | baseline | 2 | 3 | no | no | yes | 1 | success | — | — | 29386 | 1.550 | 0.826 | 0.413 |
| sith | baseline | 2 | 4 | no | no | no | 2 | success | — | — | 55496 | 2.596 | 0.824 | 0.384 |
| sith | baseline | 2 | 5 | no | no | no | 15 | success | — | — | 44281 | 1.847 | 0.831 | 0.373 |
| sith | baseline | 2 | 6 | no | no | no | 17 | success | — | — | 19463 | 0.960 | 0.824 | 0.377 |
| sith | baseline | 3 | 1 | no | no | yes | 0 | success | — | — | 35609 | 1.129 | 0.791 | 0.303 |
| sith | baseline | 3 | 2 | no | no | no | 1 | success | — | — | 69298 | 2.512 | 0.855 | 0.396 |
| sith | baseline | 3 | 3 | no | no | yes | 5 | success | — | — | 25851 | 1.252 | 0.853 | 0.411 |
| sith | baseline | 3 | 4 | no | no | no | 6 | success | — | — | 58357 | 2.578 | 0.861 | 0.397 |
| sith | baseline | 3 | 5 | no | no | no | 15 | success | — | — | 49015 | 1.846 | 0.869 | 0.382 |
| sith | baseline | 3 | 6 | no | no | no | 17 | success | — | — | 36882 | 1.948 | 0.863 | 0.395 |

## Secondary comparisons (B − A, per-problem means)

| metric | Δ_global | 95% CI |
|---|---|---|
| strict_rate_evaluated | -0.024 | [-0.100, 0.046] |
| isolated_rate_itt | -0.056 | [-0.176, 0.019] |
| core_rate_itt | -0.074 | [-0.141, -0.019] |
| regression_failures | 6.389 | [-0.889, 14.667] |
| estimated_api_equivalent_usd | 2.844 | [1.979, 3.586] |
| output_tokens | 55659.667 | [34709.722, 73879.500] |
| total_turns | 67.500 | [55.389, 78.444] |
| wall_seconds | 1235.179 | [771.854, 1916.548] |
| cost_slope_per_checkpoint | 0.032 | [-0.058, 0.105] |
| mean_erosion | -0.120 | [-0.183, -0.069] |
| mean_verbosity | -0.057 | [-0.132, 0.003] |
| final_erosion | -0.112 | [-0.167, -0.056] |
| final_verbosity | -0.061 | [-0.106, -0.004] |

## Notes
- `est. API-equiv. USD` is the CLI's client-side estimate at API list prices — **not** the subscription bill; incremental subscription cost is not observable.
- Erosion/verbosity: `scb-check` 0.1.3 on production code only (test files removed by the same rule for both arms).
- RED/GREEN measure workflow adherence on the agent's own tests, not correctness.
- Threats to validity and limits: see docs/protocol.md and docs/security.md.
