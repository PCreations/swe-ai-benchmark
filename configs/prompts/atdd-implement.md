
## Your task: implementation phase

This is the second phase of this checkpoint. Acceptance tests for it were written before any implementation, in `tests/acceptance/`. Their verified initial outcomes are:

$red_summary

- Implement the specification above and make the whole cumulative acceptance suite pass.
- The checkpoint is accepted only when `$acceptance_test_command` exits with code 0 in $gate_runs consecutive harness runs with identical results, in $acceptance_environment. If it does not, you will receive the failing tests and continue within the remaining budget. Each test is stopped after $test_time_limit seconds and the whole suite after $suite_time_limit seconds; a stopped test fails.
- Refactor as needed without changing the public behavior those tests describe.
- You may add meaningful tests. The specification is the reference: if you are convinced a test contradicts it, correct the test to match the specification and justify the change in your summary. Do not delete tests, and do not skip or xfail them. All changes to tests are recorded.
- This phase may use the remaining $phase_turn_budget turns of the checkpoint budget.
- Finish with a concise summary of what changed.
