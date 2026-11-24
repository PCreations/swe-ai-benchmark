# QA mini study analysis (`scb-atdd-qa-mini-01`, protocol 0.6.0)

file_query_tool, env_manager, datagate (largest first-delivery acceptance gap against B in the QA study) and
etl_pipeline (control), 3 repetitions × 2 arms = 24 trajectories, 132 checkpoints. QA reports show expected vs
obtained lines. Aggregates only; raw data on the private `qa-mini-data` branch.

## Integrity — OK
24/24 trajectories complete; 389 calls (385 success, 4 `max_turns`), $223 API-equivalent; no interruption, retry or
evaluation failure; one account, one model (`claude-opus-5-5`, CLI 2.1.317), no API key; harness `f2ad2d92`.

## First delivery: the gap was mostly selection noise

Share of checkpoints accepted by QA on the first delivery, same 4 problems:

| | QA study (2 reps) | mini study (3 reps) |
|---|---|---|
| A | 59 % | 41 % |
| B | 34 % | 36 % |

The problems were chosen for B's largest gap, so A's lucky draws regressed toward the mean while B stayed put.
Per problem (mini, A / B): env_manager 47 / 47 %, datagate 14 / 14 %, etl_pipeline 60 / 60 %; only file_query_tool
keeps a gap (53 / 33 %).

## Primary outcome (exploratory): QA rounds per checkpoint
A 0.89, B 0.97. Checkpoints accepted by QA: 86 % in both arms. Cost per checkpoint A $0.83, B $2.54.

## The diff report
127 of the 542 failing-scenario lines carried expected/obtained lines; the other failures had no textual diff.
After a rejected first delivery, 72 % (A) and 69 % (B) were accepted after one fix round. Every checkpoint never
accepted (9 per arm) is datagate checkpoints 5–7, failing the same 5 hidden tests in all 12 trajectories:

- the specification says "`force` is a presence flag. If present once, it forces re-ingestion … Any additional
  `force` value is HTTP 400"; the hidden tests expect `?force=1`, `?force=true`, `?force=ignored`… to be rejected
  with 400, which every agent read as "present once";
- the failing tests are named `test_force_variants_trigger_refresh` and `test_arbitrary_force_triggers_refresh`
  (their docstrings say "rejected with HTTP 400"), and the failure message is only the program's own JSON response,
  so the bug report gives no expected value and its scenario names point the wrong way.

## Conclusion
B's lower first-delivery success on these problems was mostly noise from choosing them after the fact. The
failures that persist in both arms come from ambiguous or inconsistent benchmark material (datagate `force`,
eve_jump_planner's docking station) that no amount of testing by the agent can resolve, and that the QA report can
only help with when the hidden test states its expectation.
