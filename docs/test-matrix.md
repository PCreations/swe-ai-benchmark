# Plan §12 harness test requirements → tests

All tests are model-free (`uv run pytest`). The `fake_claude` fixture is a fake `claude` executable. The integration tests use the **real** pinned SlopCodeBench evaluator, and bubblewrap when it is installed.

| # | Requirement (plan §12) | Covered by | Status |
|---|---|---|---|
| 1 | valid JSON, extra text, missing field, malformed JSON | `test_claude_print.py`: `test_success_parses_usage_and_records_contract`, `test_extra_text_around_json_is_tolerated`, `test_single_json_object_output_format`, `test_missing_fields_become_null_not_zero`, `test_malformed_output_is_infra_censored_not_fatal` | ✅ |
| 2 | auth failure, API key, third-party provider, quota, timeout, SIGINT/SIGTERM | `test_auth.py` (provider/API key/settings), `test_fatal_conditions_stop_cleanly_without_retry_or_fallback`, `test_timeout_kills_whole_process_group`, `test_interrupt_kills_child_persists_artifacts_and_reraises` | ✅ |
| 3 | no API fallback when the CLI fails | `test_fatal_conditions_stop_cleanly_without_retry_or_fallback` (exactly one call, no `--fallback-model`/`--continue`), `test_api_key_in_parent_env_blocks_before_any_call` | ✅ |
| 4 | test-only editing, then forbidden production edit during TEST | `test_production_edits_during_test_phase_are_reverted_and_flagged` | ✅ |
| 5 | behavioral RED, already satisfied, import failure, empty collection, skip, xfail | `test_red_status_classification` (6 cases), `test_junit_classification_with_real_pytest` | ✅ |
| 6 | existing tests deleted or weakened at the next checkpoint | `test_weakened_or_deleted_tests_are_flagged`, `test_test_phase_modifying_existing_tests_is_flagged`, `test_weakening_analysis_ast` | ✅ |
| 7 | code persists CPn→CPn+1, conversation does not | `test_code_and_venv_persist_but_no_conversation_and_no_eval_feedback`, `test_crash_in_implement_retries_whole_checkpoint` (cumulative tests restored) | ✅ |
| 8 | A's workspace inaccessible to B and vice versa | `test_run_study_isolates_trajectories`, `test_other_arm_workspace_can_be_protected` | ✅ (one live workspace at a time) |
| 9 | hidden tests and solutions physically unreadable | `test_bwrap_sandbox_masks_protected_paths_and_blocks_writes_and_network` (harness test runs), `test_hidden_content_in_workspace_blocks_the_study`, `test_verbatim_reference_solution_in_workspace_blocks_the_study`, `test_malicious_test_copying_hidden_tests_is_caught_without_os_sandbox` | ✅ + real `doctor --probe-isolation` PASS in the hosted container ([smoke test](smoke-test-2026-11-02.md)). Re-run it on any new machine |
| 10 | official eval feedback never in prompts | `test_code_and_venv_persist_but_no_conversation_and_no_eval_feedback`, `test_implement_prompt_carries_harness_red_summary_and_no_hidden_feedback` | ✅ |
| 11 | resume after a crash in TEST, IMPLEMENT and EVAL | `test_crash_in_implement_retries_whole_checkpoint`, `test_quota_during_test_phase_stops_cleanly`, `test_crash_mid_agent_resumes_on_reset_workspace`, `test_crash_during_evaluation_resumes_without_model_call` | ✅ |
| 12 | idempotent outputs, no duplicates | `test_rerun_is_idempotent`, end-to-end tests (re-run: no call, same row count) | ✅ |
| 13 | aggregation of both B phases | `test_atdd_trajectory_enforces_test_red_implement_green` (tokens and cost ×2, `invocations == 2`), e2e ATDD | ✅ |
| 14 | structural metrics unchanged when only `tests/acceptance/` is added | `test_metrics_unchanged_when_only_tests_are_added`, `test_real_scb_check_ignores_test_files_for_both_arms` (real scb-check 0.1.3), `test_report_quality_pass_strips_acceptance_tests` | ✅ |
| 15 | counterbalanced order, identical invariants | `test_schedule_is_deterministic_and_counterbalanced`, `test_settings_identical_for_both_arms_except_workspace`, `test_shared_prefix_is_byte_identical_across_arms` | ✅ |
| 16 | simulated experiments with manually verified statistics | `test_paired_deltas_and_bootstrap_by_problem` (hand-computed Δ_p, missing arm, deterministic bootstrap), `test_itt_counts_unreached_checkpoints_as_failures`, `test_single_problem_gives_no_fake_interval`, `test_report_from_frozen_artifacts_both_arms` | ✅ |
| 17 | network off in the program sandbox; Claude keeps service connectivity | `test_bwrap_sandbox_masks_protected_paths_and_blocks_writes_and_network` (agent tests: no network, loopback OK). Official evaluator network policy = upstream Docker env | ⚠️ partial |
| 18 | no unnoticed upstream or prompt updates | `test_any_template_edit_is_detected_and_blocks_rendering`, `test_verify_pins`, `test_changed_invariants_refuse_resume`, `test_study_manifest_mismatch_blocks_rerun` | ✅ |

## Plan §12.1 integration test

Fake two-checkpoint problem, A writes code directly, B writes a failing test and then code: `test_trajectory.py` and `test_atdd.py` cover this on a toy problem. The `test_end_to_end_*` tests do the same on the **real** `file_backup` problem through the official evaluator.
