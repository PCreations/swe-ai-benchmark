
## Your task: QA feedback, test-first phase

QA tested your delivery of this checkpoint against the specification above and rejected it. QA report:

$qa_report

This QA round is done in two phases, like a checkpoint. In this first phase you write acceptance tests only; the fix is done in the next phase.

- For each reported problem, write an acceptance test that reproduces it through the program's public interface (`$entry_command`). These tests must fail on the current code. The report describes QA's scenarios and observations; QA's own tests are not available to you.
- Tests must be deterministic: no dependence on the current time, randomness, network, execution order or timing. The harness runs `$acceptance_test_command` $gate_runs times in $acceptance_environment, and any difference between runs counts as a failure.
- Every test must finish on its own. The harness stops any test after $test_time_limit seconds (the test fails) and the whole suite after $suite_time_limit seconds. Give every subprocess interaction a timeout, and never wait for input or output that may not come.
- Put the tests in `tests/acceptance/` and use pytest. Do not edit production source code, dependency files, or anything outside `tests/acceptance/`. Changes outside that directory are detected automatically and rejected.
- Keep the existing acceptance tests. If QA's report shows that one of them contradicts the specification, correct it and justify the change.
- Run the new tests against the current code with `$acceptance_test_command` and state, for each, whether it fails as expected.
- This is QA round $qa_round of at most $qa_max_rounds. This phase may use at most $phase_turn_budget turns.
