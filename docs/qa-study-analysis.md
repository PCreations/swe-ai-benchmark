# QA study analysis (`scb-atdd-qa-01`, protocol 0.5.0)

35 problems, 188 checkpoints, 2 repetitions × 2 arms = 140 trajectories, 752 checkpoints. The hidden tests act as
QA (bug report, up to 3 fix rounds per checkpoint, same budget per delivery in both arms); in B, TEST, IMPLEMENT and
gate repairs of a delivery share one session. Run 2026-11-13 → 22 with `--workers 3`. Aggregates only; raw data on
the private `qa-data` branch. Dashboard: the "Étude QA ATDD" artifact.

## 1. Integrity — OK

- 140/140 trajectories complete; 2,904 `claude -p` calls (2,718 success, 154 `max_turns`, 32 `quota_exhausted`,
  each followed by a clean resume); 2 official evaluations timed out before the harness fix (below); 10 checkpoints
  needed a second attempt.
- Every call: `claude-opus-5-5`, CLI 2.1.317, `authMethod` claude.ai, `apiKeySource` none. Usage on resumed sessions
  was reported per call (`usage_was_cumulative` false for all 2,904).
- Account: one recorded change (`scb-atdd repin`) after 2,764 calls, when the first account's usage limit was reached;
  32 checkpoints ran on the second account. Same model and CLI.
- Harness versions: 44bc8912 (174 records), a8e983fd (546; official-evaluation time limit aligned on upstream's
  per-test limits), b78c1949 (32; repin). No configuration change.
- API-equivalent cost: $2,473 (A $10.84, B $24.14 per trajectory).

## 2. Primary outcome: slope of a checkpoint's cost (preregistered)

Per trajectory, OLS slope of a checkpoint's cost (all calls of all its deliveries) against its index.

**A $0.66 per checkpoint, B $1.26; Δ = +$0.60, 95 % problem-bootstrap CI [+0.27, +1.13].** 29 of 35 problems have a
steeper slope in B; median per-problem Δ +$0.27; without the largest outlier (eve_jump_planner) the mean Δ is +$0.38.

Mean cost per checkpoint (26 problems with ≥ 5 checkpoints): A 0.71 → 2.32 $ from checkpoint 1 to 5, B 2.16 → 4.93 $.
In the main study (no QA) the same curves were A 0.52 → 0.82 $, B 0.95 → 1.50 $.

## 3. Secondary outcomes (exploratory)

| outcome | A | B | Δ B − A | 95 % CI |
|---|---|---|---|---|
| checkpoints accepted by QA | 63.0 % | 64.9 % | +1.8 pt | [−2.3, +6.2] |
| QA rounds per checkpoint | 1.51 | 1.53 | +0.03 | [−0.06, +0.13] |
| strict pass on first delivery | 28.8 % | 24.9 % | −4.0 pt | [−8.1, −0.0] |
| strict pass after QA | 62.3 % | 63.8 % | +1.5 pt | [−2.5, +5.8] |
| true regressions per trajectory | 4.10 | 1.59 | −2.51 | [−6.74, −0.21] |
| mean erosion | 0.701 | 0.648 | −0.054 | [−0.079, −0.029] |
| mean verbosity | 0.353 | 0.354 | +0.004 | [−0.032, +0.041] |
| mean cost per checkpoint | 2.07 $ | 4.71 $ | +2.64 $ | [+2.04, +3.44] |
| turns per trajectory | 224 | 331 | +107 | [+78, +141] |

QA acceptance and rounds do not differ. B's first delivery is slightly less often strictly correct; after QA both arms
converge. B again breaks earlier behaviour less often and writes less eroded code (all four studies).

## 4. Where the money goes (token breakdown, first deliveries)

Costs per activity are estimated from each call's stream and scaled to that call's exact cost (fix of 2026-11-23:
fitted prices alone under-counted the QA study by 17 %).

- B's first deliveries cost $724 here against $523 in the main study (A: $301 vs $294).
- The single session cut B's reading (Read + shell exploration: $127 → $78), but keeping the TEST conversation in
  context cost $171 (cache re-reads at every IMPLEMENT turn), and the first request of each continued call another
  part of the $70 "harness prompt" line. Net, the single session did not make B cheaper.

## 5. Conclusion

With QA feedback, both arms reach the same acceptance (about 64 % of checkpoints within 3 fix rounds) and the same
final correctness. Harness-enforced ATDD makes each feature cost about 2.3 times more and makes that cost grow about
twice as fast as the code base grows (+$1.26 vs +$0.66 per checkpoint). Its gains are structural: fewer broken
behaviours and less eroded code. Caveat: compared with the main study, two things changed at once (QA loop for both
arms, single session for B), so differences between the two studies cannot be attributed to either one.
