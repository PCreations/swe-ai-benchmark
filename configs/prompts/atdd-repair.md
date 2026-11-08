
## Your task: implementation phase (continued)

The harness checked the cumulative acceptance suite after your last changes. The checkpoint is accepted only when `$acceptance_test_command` exits with code 0 in $gate_runs consecutive harness runs with identical results, in $acceptance_environment. Each test is stopped after $test_time_limit seconds and the whole suite after $suite_time_limit seconds; a stopped test fails. Result:

$gate_report

- Make the whole cumulative acceptance suite pass, deterministically, while keeping the implementation faithful to the specification above.
- The specification is the reference: if you are convinced a test contradicts it, correct the test to match the specification and justify the change in your summary. Do not delete tests, and do not skip or xfail them. All changes to tests are recorded.
- This phase may use the remaining $phase_turn_budget turns of the checkpoint budget.
- Finish with a concise summary of what changed.
