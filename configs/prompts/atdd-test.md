
## Your task: test-first phase

This checkpoint is done in two phases. In this first phase you write acceptance tests only. The implementation is done in the next phase.

- Read the specification above and the existing code.
- Write executable acceptance tests for the new or changed externally observable behavior. Use only the program's public interface (`$entry_command`), not internal functions.
- Tests must be deterministic: no dependence on the current time, randomness, network, execution order or timing. The harness runs `$acceptance_test_command` $gate_runs times in $acceptance_environment, and any difference between runs counts as a failure.
- Every test must finish on its own. The harness stops any test after $test_time_limit seconds (the test fails) and the whole suite after $suite_time_limit seconds. Give every subprocess interaction a timeout, and never wait for input or output that may not come.
- Put the tests in `tests/acceptance/` and use pytest. Data files needed by these tests also go in `tests/acceptance/`.
- Do not edit production source code, dependency files, or anything outside `tests/acceptance/`. Changes outside that directory are detected automatically and rejected.
- Keep the acceptance tests from earlier checkpoints. Change them only where this specification explicitly changes the public behavior.
- Run the new tests against the current, unchanged code with `$acceptance_test_command`. For each new test, state whether it fails for the expected behavioral reason or whether the behavior is already satisfied.
- This phase may use at most $phase_turn_budget turns of the checkpoint budget.
