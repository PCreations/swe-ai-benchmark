# QA engineer study analysis (`scb-atdd-qa-agent-02`, protocol 0.7.1)

5 problems (file_query_tool, env_manager, datagate, etl_pipeline, eve_jump_planner), 25 checkpoints, 3 repetitions ×
2 arms = 30 trajectories, 150 checkpoints. When the hidden tests reject a delivery, an LLM QA engineer (own sandbox,
reads the specification, the delivery and the hidden tests up to this checkpoint) writes the bug report; the verdict
stays the hidden tests'. Leak checks in audit mode (flag, never drop). Run 2026-11-24 with `--workers 3`. Aggregates
only; raw data on the private `qa-agent-data` branch. Dashboard: the "Étude ingénieur QA" artifact.

## 1. Integrity — OK

- 30/30 trajectories complete, 0 censored checkpoints. 474 `claude -p` calls: 464 success, 4 `max_turns`, 6 `timeout`.
- Every call: `claude-opus-5-5` requested and served, CLI 2.1.317, `authMethod` claude.ai, `apiKeySource` none, one
  account fingerprint (no repin). Usage per call (`usage_was_cumulative` false for all 474). Harness e07b07cd.
- The 6 timeouts are all in env_manager/atdd/rep-01 (checkpoints 4–5): each time the agent was polling its own slow
  test suite in a wait loop until the wall-clock budget ran out. Those calls have no reported cost, so that
  trajectory's cost is unknown and left out of cost means (its acceptance outcomes are kept).
- API-equivalent cost: $256 in the ledger; developers $222 (A $60.7, B $161.7, without the 6 timed-out calls), QA
  engineer $30.3.

## 2. Primary outcome: mean QA rounds per checkpoint (preregistered, exploratory)

**A 0.61, B 0.69; Δ = +0.07, 95 % problem-bootstrap CI [−0.07, +0.28].** Only file_query_tool differs (+0.47).

## 3. The QA engineer changes convergence, in both arms

| | 0.5.0 (qa-01, these 5 problems) | 0.6.0 (qa-mini-01, 4 problems) | 0.7.1 (this study) |
|---|---|---|---|
| checkpoints accepted by QA, A / B | 88 % / 76 % | 86 % / 86 % | **100 % / 100 %** |
| rejected first deliveries fixed in 1 round, A / B | — | 72 % / 69 % | 93 % / 96 % (4 problems: 100 % / 100 %) |
| mean QA rounds on the 4 mini problems, A / B | — | 0.89 / 0.97 | 0.52 / 0.62 |
| checkpoints that used all 3 rounds, A / B | 6 / 13 | 9 / 9 | 0 / 0 |

- datagate: 57 % → 100 % in both arms. The 5 hidden tests on the `force` parameter, failed in all 12 trajectories of
  the 0.6.0 mini study, were fixed in one round: the QA engineer states the rule the scenarios require ("presence-only
  flag; any value → HTTP 400") as the team's decision.
- eve_jump_planner: 0 % → 100 %. The QA engineer gives the expected itinerary (stations, distances, isotopes) and the
  tie-break the scenarios use where the specification is silent (`--reduction` must not change the route).
- First deliveries are unchanged by design (QA only acts after them): A 43 %, B 33 % accepted at once.

## 4. Cost

| | A | B | Δ B − A | 95 % CI |
|---|---|---|---|---|
| developer cost per checkpoint | $0.81 | $2.22 | +$1.41 | [+1.11, +1.70] |
| cost slope per checkpoint | $0.18 | $0.17 | −$0.01 | [−0.12, +0.10] |
| QA engineer cost per checkpoint (apart) | $0.19 | $0.21 | | |
| mean erosion | 0.76 | 0.61 | −0.16 | [−0.26, −0.07] |
| true regressions | 0 | 0 | | |

On the 4 mini problems, developer cost per checkpoint falls from $0.83 to $0.72 (A) and $2.55 to $2.08 (B) against
0.6.0, since fewer fix rounds are needed; with the QA engineer's cost added ($0.13 / $0.15) A is about even and B is
still cheaper. B's steeper cost slope in the QA study (+$0.60) does not appear here: with one fix round almost always
enough, a late checkpoint no longer accumulates long QA loops. (5 problems: descriptive only.)

## 5. QA engineer reports and the audit

- 98 reports, all valid and all sent (0 dropped); 1–5 issues each (155 in all); about $0.31 per report.
- 40 issues flagged in 34 reports: 27 "copied from the scenarios", 17 "truncated to 1,200 characters", 0 test-code
  vocabulary. Every copied excerpt is expected **data** (an output line such as `DOCK: Carrou III - Moon 7 - …`, a JSON
  payload, a MIME type), never test code. Under the 0.7.0 rule, 27 of the 98 reports (28 %) would have lost every
  issue and fallen back to the deterministic report.
- No overfitting found: none of the quoted values (station and system names, payloads) appears in any delivered
  production file; they appear only in the agents' own tests.

## 6. Conclusion and limits

A QA engineer that explains failures as requirements, with concrete expected values and explicit decisions where the
specification is silent, lets both arms converge on every checkpoint, almost always in one fix round, at about $0.30
per report. The arms do not differ on convergence; B still costs about 2.7 times more per checkpoint and writes less
eroded code. Limits: 5 problems × 3 repetitions; the QA engineer reads the hidden tests and passes on their expected
values and their choices on ambiguous points, so acceptance here measures the developer + QA pair, not the
developer's reading of the specification alone.
