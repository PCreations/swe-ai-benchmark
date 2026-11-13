
## Your task: QA feedback, implementation phase

QA rejected your delivery of this checkpoint. QA report:

$qa_report

Acceptance tests reproducing the reported problems were written first, in `tests/acceptance/`. Their verified initial outcomes are:

$red_summary

- Fix the implementation so that the reported problems are solved and the whole cumulative acceptance suite passes, keeping it faithful to the specification above.
- The fix is accepted only when `$acceptance_test_command` exits with code 0 in $gate_runs consecutive harness runs with identical results, in $acceptance_environment. If it does not, you will receive the failing tests and continue within the remaining budget. Each test is stopped after $test_time_limit seconds and the whole suite after $suite_time_limit seconds; a stopped test fails.
- The specification is the reference: if you are convinced a test contradicts it, correct the test to match the specification and justify the change in your summary. Do not delete tests, and do not skip or xfail them. All changes to tests are recorded.
- This is QA round $qa_round of at most $qa_max_rounds. This phase may use the remaining $phase_turn_budget turns.
- Finish with a concise summary of what changed.
