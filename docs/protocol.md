# Protocol (current: protocol_version 0.3.0)

## Decision (2026-11-02)

Approved option: **shared factual preamble + one instruction block per arm**. We do *not* use upstream `just-solve.jinja` verbatim for arm A. The reason is that pairing it with the plan's B prompts would make the arms differ in more than the ATDD workflow:

- B would get additional instructions (preserve prior behavior, workspace and hidden-test rules, final summary). "Preserve prior behavior" alone could reduce regressions, which would confound H2.
- `just-solve`'s "That is all you need to do." pushes towards minimal work and may discourage the spontaneous tests that A is allowed to write.

We keep from `just-solve.jinja` its execution conventions (virtual environment, `requirements.txt`, first/continuation wording). The official evaluator depends on them (`uv add -r requirements.txt`).

## Structure

```
prompt = SHARED PREFIX (byte-identical for A, B/TEST, B/IMPLEMENT at a given checkpoint)
       + ARM BLOCK    (baseline.md | atdd-test.md | atdd-implement.md)
```

| Shared prefix (`shared-context.md`) | Source |
|---|---|
| Workspace state: first checkpoint vs continuation | `workspace-{first,continuation}.md` |
| Working rules: workspace only, hidden material inaccessible, PyPI-only network, total per-checkpoint turn budget | plan §5.5 |
| Conventions: venv + `requirements.txt`; at continuation, also "previous behavior must keep working" | `just-solve.jinja` + plan baseline |
| Program interface: `entry_file`, `entry_command` | upstream `EnvironmentSpec` (official env YAML) |
| Specification, prepared **exactly like upstream**: same canary-stripping and `%%%ENTRYPOINT:…%%%` regexes | `src/slop_code/common/render.py` |

Arm blocks contain only workflow instructions:

- **A:** free approach; tests allowed, not required.
- **B/TEST:** acceptance tests in `tests/acceptance/` through the public interface; production changes forbidden (enforced by the harness); declare red or already-satisfied.
- **B/IMPLEMENT:** harness-generated RED summary (never hidden-evaluator output); make the cumulative suite pass; do not delete or weaken tests.

## Integrity

- Templates: `configs/prompts/*.md`, locked by `configs/prompts/prompts.lock.json`. `prompt_set_sha256` = `70e87a17…2a6c9`.
- `scb_atdd.prompts.render` refuses to render if any template differs from the lock, and `doctor` fails as well. Each rendered prompt records `prompt_sha256`, `shared_prefix_sha256` and `prompt_set_sha256`.
- Changing a template requires regenerating the lock **and** bumping `protocol_version`. This must never be done after seeing hidden-test results without declaring a new protocol version.

## Execution rules (P2)

- **Budget outcomes:** `max_turns` and the wall-clock `timeout` → the code is submitted and evaluated.
- **Infrastructure outcomes** (malformed output, overload, CLI error, interruption) → `INTERRUPTED_INFRA`. The checkpoint is retried on a workspace reset to the previous snapshot, at most `max_attempts_per_checkpoint` times in total; after that it becomes `INVALID_RUN`, and the trajectory is censored and reported, never dropped.
- **Quota / auth / paid-credit outcomes** → clean stop of the whole run. These do not count as attempts.
- **Interruption after submission** → only the official evaluation is re-run (no model call).
- **Invariants:** a study manifest freezes upstream SHAs, model, CLI version, prompt set, config hash and protocol version. Resuming with any change is refused.

## ATDD arm (P3), decisions taken 2026-11-02

**Budget, identical in total to A.**
- TEST is capped at `floor(max_turns × 1/3)` turns (20 of 60) and 1/3 of the wall clock.
- IMPLEMENT receives `max_turns − turns actually used by TEST`, and likewise for the wall clock (carry-over).
- Turns of agent-run tests count; harness-run RED/GREEN runs are infrastructure, like the official evaluation.

**TEST phase.**
- The pre-change workspace is frozen (`attempt-N/pre-test/`).
- After the call, **every change outside `tests/acceptance/` is reverted** (added files deleted; modified and deleted files restored), whatever the model claims. The production fingerprint is then re-checked; a mismatch aborts.
- A revert is a `protocol_violation` (`test_phase_changed_production`). It is recorded and the trajectory continues (intention to treat).
- Changes to *pre-existing* acceptance tests during TEST are flagged (`test_phase_modified_existing`).

**RED (harness-verified).**
- The cumulative suite runs against the frozen pre-change code. A test is "new" if its id was not in the previous checkpoint's GREEN suite.
- `red_behavioral`: at least one new test failed for a behavioral reason (assertion, or any runtime error of the program under test).
- `already_satisfied`: every runnable new test passed. The agent's final text is kept as its explanation.
- `setup_error`: only import/syntax/name or fixture errors.
- `collection_error`: the new test files cannot be collected.
- `no_new_test`: nothing new, or only skipped/xfailed tests.
- `timeout` / `runner_error`: the second is harness infrastructure, so the checkpoint is retried.
- `not_testable` is not auto-detected; it is assigned in manual review from the stored agent explanation.
- `red_valid` = `red_behavioral` or `already_satisfied`.

**IMPLEMENT** receives `red_summary`: a bounded, deterministic text generated from the RED run (agent tests only, never hidden-evaluator output).

**GREEN** runs the cumulative suite after IMPLEMENT:
- `green`: no failure or error, at least one test passed;
- `red_remaining`: includes import or collection errors;
- `no_tests`, `timeout`, `infra_error`.

Skips are counted, not treated as failures.

**Test-intent protection.** AST comparison of the tests handed to IMPLEMENT (`frozen-tests/`) with the final ones. Flags `deleted_test`, `deleted_file`, `fewer_assertions`, `added_skip`, `added_xfail`, `became_trivial` go to review (`tests_weakened`). They are not auto-rejected, because a later spec may legitimately change the contract.

**Harness-run agent tests.** These are untrusted code. They run:
- on a throw-away copy of the workspace;
- in a fresh venv (Python 3.12, `pytest==8.3.5`, the workspace's `requirements.txt`, **wheels only**);
- inside bubblewrap or Seatbelt: no network except loopback, protected paths masked, host read-only.

**Resume.** Any interruption before submission retries the **whole** checkpoint (TEST included) from the previous snapshot. TEST and IMPLEMENT never come from different attempts.

**Accounting.** B's tokens, turns, wall clock and estimated cost sum **both** invocations. The TEST-phase share is reported separately (`test_phase_turn_fraction`, `test_phase_estimated_api_equivalent_usd`).

## Measurement and analysis (P4)

- **Structural metrics:** `scb-check==0.1.3` (upstream's tool and version) on a copy of each submitted snapshot with test files removed. The rule is the same for both arms: any `tests/` or `test/` directory component, and any `test_*.py`, `*_test.py` or `conftest.py`. Results are cached in `quality.json`; failures are never cached.
- **Unit:** the trajectory. **Primary outcome:** strict passes / **planned** checkpoints (intention to treat; censored or unreached = not passed). The sensitivity analysis divides by evaluated checkpoints instead.
- **Effect:** `Δ_p = mean_reps(B) − mean_reps(A)` per problem; `Δ_global = mean_p Δ_p` over problems that have both arms. Problems missing an arm are counted and reported.
- **Uncertainty:** 95% percentile bootstrap resampling **problems** (10,000 draws, seed = `run_order_seed`). With fewer than 2 problems, no interval is produced.
- **Secondary outcomes:** isolated/core rates, regression failures (upstream: every failing hidden test from an earlier checkpoint, so one miss is counted again at each later checkpoint), regression breakages (added after the control pilot: earlier hidden tests that passed at checkpoint k−1 and fail at k), estimated API-equivalent cost, tokens, turns, wall clock, the per-trajectory OLS slope of cost vs checkpoint index (H3), and mean/final erosion and verbosity. For B only: RED-valid fraction, GREEN fraction, violations, weakened checkpoints, and TEST share of turns.
- **Token breakdown (descriptive, added 2026-11-13):** `scb-atdd tokens` splits every call's exact API usage (new input, cache reads, output) and time between activities: the harness prompt, Claude Code's system context, thinking, messages, and each tool, Bash being split by what the command does (test, run, edit through the shell, explore, install, git). The split is an estimate (`scb_atdd/tokens.py` documents how); totals reconcile exactly with each call's usage. Costs use per-token prices fitted to the CLI's own cost estimates.
- **No significance claims.** A non-significant result is never presented as equivalence.
- `scb-atdd report` recomputes everything from frozen artifacts and never calls a model.

## Deterministic green gate (protocol 0.2.0, decided after pilot 01)

In pilot 01, B ended 31 of 96 checkpoints with its own acceptance tests knowingly red. The harness only recorded GREEN, and the IMPLEMENT prompt discouraged correcting tests. The user decided that B must keep working code at every checkpoint, through a **deterministic gate based on the exit code of the test command**.

- **GREEN** ⇔ `python -m pytest -q tests/acceptance` exits with code **0** in `atdd.gate_runs` (default 2) consecutive harness runs with **identical** per-test results. These runs use a fresh Python 3.12 venv with the program's declared dependencies, no network, and an OS sandbox. A timeout, a test whose outcome differs between runs, or any non-zero exit is RED.
- **Repair loop.** While RED, IMPLEMENT is re-invoked (`atdd-repair.md`) with a bounded harness failure report, within the **same** per-checkpoint budget as the baseline: turns and wall clock left after TEST and the previous calls, at most `atdd.max_repair_rounds` (default 5). A checkpoint is submitted RED only when that budget is exhausted, and the reason is recorded (`gate_stop_reason`).
- **RED reproducibility.** RED also runs twice. A new test whose outcome changes between runs makes the evidence `nondeterministic` (not valid).
- **Prompts.**
  - Tests must be deterministic.
  - The exact command and environment of the check are stated.
  - The specification is the reference: a test the agent believes contradicts it must be corrected, with a justification.
  - Deleting, skipping or xfailing tests is forbidden.
  - All test changes stay recorded and flagged.

  The shared preamble and the baseline prompt are unchanged.
- **Hidden tests.** The benchmark's tests cannot be modified. `calibrate` runs each reference solution `evaluation.calibration_repeats` (default 2) times, and `run` refuses a study that contains an uncalibrated or non-deterministic checkpoint (`design.require_deterministic_problems`). In the pilot, `pwd_manager` would be excluded.
- **Mechanism caveat (H5).** The repair loop adds invocations and executable feedback to B within an equal budget. That is part of the plan's definition of the ATDD treatment, but the study cannot separate test-first from feedback loop; control D addresses this.

## Time limits for agent tests (protocol 0.3.0, decided after the control pilot)

In the control pilot (`scb-atdd-check-02`), the 4 B checkpoints that ended non-green were all pwd_manager suites that hung until the 600 s suite limit. The repair report only said "The suite did not finish within the harness time limit", so the agent could not tell which test hung and spent its repairs guessing.

- **Per-test limit.** A harness pytest plugin (loaded with `-p`, from outside the workspace copy) stops any single test after `atdd.per_test_timeout_seconds` (default 60 s; the longest legitimate test in both pilots took 30 s). The stopped test fails with a `[harness per-test time limit]` message and the suite continues. Setup and call share one deadline; teardown has its own.
- **Suite limit** unchanged: `atdd.test_run_timeout_seconds` (600 s); a suite killed at that limit is still a gate `timeout`.
- **Named in the reports.** The plugin logs which test is running. The repair report and the RED summary give the limits, the test that was running when the suite was killed, how many tests had finished, and the tests stopped by the per-test limit. The run described is the first one that did not complete.
- **RED.** A new test stopped by the per-test limit counts as a behavioral failure (the old code does not produce the expected interaction); a whole-suite timeout still voids the RED evidence.
- **Prompts.** TEST, IMPLEMENT and REPAIR state both limits; TEST also asks for a timeout on every subprocess interaction and for never waiting on input or output that may not come. The shared preamble and the baseline prompt are unchanged.

## Parallel trajectories (`--workers N`, added with protocol 0.3.0)

Execution only; the treatment is unchanged.

- Trajectories start in schedule order; at most N run at once. Each worker keeps one persistent, arm-neutral workspace slot (`<workspaces_dir>/<study>/slot-K/workspace`), and every other slot is a protected path for the agent's sandbox and for the agent-test sandbox. Slots exist before any worker starts and are never deleted, so a masked slot stays masked while its workspace is recreated.
- **Only the agents run in parallel.** Official evaluations and agent-test runs (RED, gate) share one lock: test execution never overlaps. Calibration on 2026-11-10 showed why: with 4 evaluations at once, the reference solution of pwd_manager (interactive tests with deadlines) became non-deterministic, while the same Mac calibrated it as fully deterministic, with no failure, sequentially.
- The usage ledger is shared and thread-safe: the call cap holds across workers.
- The first clean stop (quota, auth, infrastructure) stops the other workers before their next checkpoint; the checkpoint they are in finishes normally. Ctrl-C/SIGTERM cancels the running calls and agent-test runs of every worker; each is recorded as interrupted and is retried on resume.
- Each checkpoint record has `parallel_workers`. Wall-clock outcomes are affected by machine load and are not comparable between runs with different N; the agents' outcomes are not.
- `calibrate --workers N` evaluates N checkpoints at once (repeats of one checkpoint stay sequential). It is a fast first pass only: a problem it flags as non-deterministic must be recalibrated sequentially (`--workers 1`) before it is excluded, because the study evaluates one checkpoint at a time.

## Reference calibration (added after the pilot, protocol 0.2.0)

`scb-atdd calibrate` evaluates the official reference solution of every scheduled checkpoint in the study's evaluation environment, without any model call.

In the pilot, `pwd_manager` checkpoints 3–5 were not strictly passable even by the reference solution. The strict outcome is therefore floored for both arms there.

The report adds `strict_vs_reference`: a checkpoint counts as passed when the agent fails no test that the reference passes. It is a **secondary** outcome. Run `calibrate` before the main study, in Docker, and keep the strict ITT rate as the primary outcome, as preregistered.

## Main study problem set (frozen 2026-11-11, before any model call)

`configs/main.yaml`, study `scb-atdd-main-01`: 35 of the 36 problems (188 checkpoints), 2 repetitions, 140 trajectories.

- Calibration in Docker on the study machine, 2 runs per reference solution. A first pass with 4 parallel evaluations flagged eve_market_tools, pwd_manager and test_translator; rechecked sequentially, eve_market_tools and pwd_manager are deterministic with no reference failure.
- **Excluded: test_translator.** Its reference solution is non-deterministic at checkpoint 8 sequentially, and fails 25–459 hidden tests per checkpoint in this environment. The rule is the preregistered one: only non-deterministic (or non-evaluable) problems are removed.
- Reference failures kept (deterministic, handled by `strict_vs_reference`): dynamic_buffer checkpoints 2–4, env_manager checkpoint 3.

## QA loop (protocol 0.4.0, decided 2026-11-13 after the main study)

Closer to real delivery: the official hidden tests act as **QA**. Study `scb-atdd-qa-01`, `configs/qa.yaml`; same 35 problems, model, CLI and budgets as the main study.

- **Acceptance.** After each delivery the checkpoint is evaluated. QA accepts it when the agent fails no hidden test that the reference solution passes (`reference_failing` from `calibrate`), for this checkpoint and the earlier ones.
- **Bug report.** A rejected delivery goes back to the agent with a report: how many required scenarios pass, then up to `qa.max_reported_failures` (20) failing scenarios, current checkpoint and core tests first. Each line gives where the scenario comes from (this checkpoint or an earlier one, and its group), the test's name made readable, and its failure message cleaned of paths and line numbers and cut to `qa.message_chars` (200). The test code is never shown.
- **Fix rounds.** At most `qa.max_rounds` (3) after the first delivery, each with the full per-checkpoint budget (60 turns, 1 h), the same for both arms.
  - A gets `qa-fix.md`: fix the reported problems, faithful to the specification.
  - B follows ATDD: `atdd-qa-test.md` (acceptance tests that reproduce each reported problem and must fail on the delivered code, RED checked twice, allowlist revert), then `atdd-qa-implement.md` with the deterministic GREEN gate and repair loop, as in a checkpoint.
  - A checkpoint still rejected after the last round is submitted as is; the next checkpoint starts from the last delivery.
- **Primary outcome (preregistered before any call of this study):** `cost_slope_per_checkpoint`, the per-trajectory OLS slope of a checkpoint's API-equivalent cost (every call of every delivery and repair, until acceptance or the last round) against the checkpoint index. It measures how the cost of a feature evolves as the code base grows. Cost of a never-accepted checkpoint is what was spent (a lower bound); the acceptance rate is reported next to it.
- **Secondary:** QA acceptance rate (ITT), mean QA rounds, first-pass strict rate (the 0.3.0 primary, on the first delivery), mean cost per checkpoint, turns slope, strict/core/isolated rates after QA, true regressions, erosion, verbosity.
- **What changes in meaning.** The hidden tests are now a feedback loop, not an independent judge: final pass rates measure convergence under QA, not first-time correctness. The first-delivery outcomes stay comparable with 0.3.0.
- `atdd_protocol_violation` now means TEST-phase production edits only; denied reads of protected paths are counted separately (`denied_protected_reads`).

## One session per delivery (protocol 0.5.0, decided 2026-11-13, before the QA study)

The token breakdown of the main study showed B reading its acceptance tests about twice per checkpoint: once to write the new tests, then again in IMPLEMENT, a fresh session that did not remember them. The user decided that TEST and IMPLEMENT belong to the same session.

- `atdd.same_session: true` (`configs/qa.yaml`): B's TEST call keeps its session; after the harness's checks (allowlist revert, RED run twice), IMPLEMENT continues that exact session, and so does every gate repair. The harness passes the id it received (`--resume <id>`); `--continue` and `--resume` stay forbidden in configured flags.
- In a continued session only the phase's block is sent (implementation, QA implementation or repair instructions with the harness's RED summary or gate report); the shared context and specification are already in the conversation. The RED summary also lists files the harness reverted after the TEST phase, since the session remembers editing them.
- Scope: one delivery. A checkpoint's first delivery is one session; each QA fix round is a new session (a new delivery). A's single call per delivery is unchanged. No session ever spans two checkpoints, arms or trajectories.
- Sessions are persisted in the bench's own Claude config directory (`claude.config_dir`), which is a protected path for the agents.
- Budgets are unchanged: TEST keeps at most a third of the turns and time, IMPLEMENT and repairs get what is left. Per-call usage is recorded even if the CLI reports session totals on resume (`usage_was_cumulative`: exact input usage from the call's own requests, deltas for output, cost and turns). `scb-atdd doctor --probe-resume` (2 short calls) checks this CLI's behaviour before the study.

## Official evaluation time limit (harness fix, 2026-11-15, during the QA study)

SlopCodeBench limits each hidden test (pytest-timeout, the problem's or checkpoint's `timeout`), not the whole evaluation. The harness used a fixed 1800 s cap on top, stricter than upstream: in the QA study, a slow but valid delivery of eve_market_tools checkpoint 3 (62 tests × 120 s allowed) was cut at 30 min, counted as an infrastructure failure and re-evaluated at every resume.

- The cap is now `max(evaluation.timeout_seconds, tests × per-test limit + 600 s)`, the test count coming from the calibration: what upstream itself allows. No config value changed (the study's frozen configuration is the same); the fix is recorded through `harness_git_sha`.
- On timeout the evaluator's whole process group gets SIGTERM (forwarded by `docker run` to the container), then SIGKILL, so no container keeps running.
- A delivery whose official evaluation fails more than `design.max_attempts_per_checkpoint` times is censored (`INVALID_RUN`, `censored_evaluation`) instead of being retried forever.

## QA reports with expected/obtained lines (protocol 0.6.0, decided 2026-11-23)

In the QA study, each failing scenario's message was cut after `qa.message_chars` (200) characters. For a long `assert obtained == expected`, that kept only the start of the agent's own output and never the expected value: on eve_jump_planner the agent never saw which docking station QA expected, and neither arm converged in 3 rounds.

- `qa.report_diffs: true`: when pytest shows a diff, the report gives the differing lines as `expected: …` / `obtained: …` (pytest's `-` is the right-hand, expected side; hidden tests write `assert result == expected`). Otherwise, a long message keeps its start and its "expected" part. `qa.message_chars` is raised to 600. Same report for both arms; still no test code, paths or line numbers.
- Only fix rounds change: a first delivery never sees QA.
- Mini study `scb-atdd-qa-mini-01` (`configs/qa-mini.yaml`): file_query_tool, env_manager and datagate (largest first-delivery acceptance gap against B in the QA study) and etl_pipeline (control: accepted in both arms), 3 repetitions, otherwise protocol 0.5.0. Exploratory primary outcome, fixed before any call: mean QA rounds per checkpoint.

## LLM QA engineer (protocol 0.7.0, decided 2026-11-24)

Closer to a human QA team: when the hidden tests reject a delivery, a QA engineer (a separate `claude -p` call, same model) writes the bug report. The verdict is unchanged: the deterministic hidden tests alone decide acceptance.

- The QA engineer's workspace (`<workspaces_dir>/<study>/qa-slot-K/workspace`, never a developer's) holds the specifications up to this checkpoint, a copy of the delivery, the hidden tests and data up to this checkpoint (nothing later), and the failing scenarios with cleaned messages. It may run the delivered program to reproduce a problem (same sandbox and network rules as a developer). The workspace is deleted after the call.
- Its report (`qa_report.json`): issues with steps to reproduce, expected behaviour as a requirement (concrete values allowed; where the specification is silent or ambiguous, the behaviour the scenarios require, stated as the team's decision), observed behaviour and the specification passage.
- The harness checks every issue before the developer sees it (0.7.0, `qa.agent_filter: reject`; see 0.7.1 for the audit mode): size bound, no test-code vocabulary (`def test_`, `assert`, `pytest`, scenario file names...), no passage of 60+ characters copied from the scenarios unless the specification contains it. Rejected issues are recorded (`qa-agent-report.json`); with no valid issue, or a failed call, the deterministic 0.6.0 report is used. A quota or auth stop during the QA call stops the run; the resume asks QA again.
- Same QA engineer, prompt and rules for both arms. Its calls count toward the study's call cap (subscription usage) but **not** toward any developer cost: they are recorded as `qa_agent_calls` / `qa_agent_cost_usd` and kept out of the token breakdown's developer activities.
- Mini study `scb-atdd-qa-agent-01` (`configs/qa-agent-mini.yaml`): the 0.6.0 mini study's 4 problems + eve_jump_planner, 3 repetitions; exploratory primary outcome, fixed before any call: mean QA rounds per checkpoint.

## QA engineer reports in audit mode (protocol 0.7.1, decided 2026-11-24)

In the first trajectories of `scb-atdd-qa-agent-01`, a correct issue was dropped as "copied from the scenarios": to say how to reproduce it, the QA engineer quoted the request payload (JSON data) that the scenario sends. A human QA engineer does exactly that. The check could not tell such a quote from copied test code, and dropping a correct issue makes the report worse, not safer.

- `qa.agent_filter: audit`: no issue is dropped for what it says. The checks of 0.7.0 still run (test-code vocabulary, 60+ characters copied from the scenarios and absent from the specification, size), but a failed check only adds a **flag** to `qa-agent-report.json` (`flagged`: issue number, title, reason, matched term or copied excerpt). An issue longer than `qa.agent_issue_chars` is truncated (fields in order, title first) and flagged instead of dropped.
- Still dropped: a report that is not JSON or has no `issues` list, an issue without a title, and issues beyond `qa.agent_max_issues`. With no issue left, the deterministic 0.6.0 report is used, as before.
- Per checkpoint the record adds `qa_agent_issues_flagged`. The flags serve the analysis: how often the QA engineer's wording comes close to the scenarios, and whether flagged reports converge differently. The QA engineer's prompt is unchanged (it never mentioned the filter); it still asks for behaviour, never code.
- `qa.agent_filter: reject` keeps the 0.7.0 behaviour (the default, so `scb-atdd-qa-agent-01` is reproducible).
- Study `scb-atdd-qa-agent-02` (`configs/qa-agent-mini.yaml`): same problems, repetitions and primary outcome as `scb-atdd-qa-agent-01`, with `agent_filter: audit`. `scb-atdd-qa-agent-01` was stopped after its first trajectories and is not analysed with it.

## Still open

- Optional "A-upstream" sanity control (`just-solve.jinja` verbatim), outside the primary analysis, only if quota allows.
- Agents run their own tests with `python -m pytest -q tests/acceptance` in their sandbox. Both arms may `pip install pytest` from PyPI under the same policy.
