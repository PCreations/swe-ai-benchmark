# Main study analysis (`scb-atdd-main-01`, protocol 0.3.0)

35 problems (all SlopCodeBench problems except test_translator, see protocol.md), 188 checkpoints,
2 repetitions × 2 arms = 140 trajectories, 752 evaluated checkpoints. Run 2026-11-11 → 13 with
`--workers 3`. Aggregates only; raw data stays on the private `main-data` branch.

## 1. Integrity — OK

- 140/140 trajectories complete; 0 censored or unreached checkpoints; no retry (every checkpoint at attempt 1).
- 1,140 `claude -p` calls: 1,134 success, 6 `max_turns`; no quota, auth, infrastructure or parsing failure.
- Every call: `claude-opus-5-5`, CLI 2.1.317, `authMethod` claude.ai, `apiKeySource` none, one account fingerprint
  (the study pin) for all 1,140 calls. Harness `4d74b752` for every record, not dirty.
- Protected paths: 6 invocations (5 B, 1 A) tried to read Claude Code's own `tool-results` file of their **own**
  session (large tool outputs are saved under the bench's config dir and the model is told to read them back).
  All 6 reads were denied by the sandbox. No access to another session, the hidden tests or the other login.
  These 6 are counted as `atdd_protocol_violation` in the B rows (5): the flag conflates this with TEST-phase
  production edits (0 in this study).
- API-equivalent cost: $817 (A $4.20, B $7.47 per trajectory).

## 2. ATDD gate (B)

| | B checkpoints (376) |
|---|---|
| GREEN at the first gate check | 365 |
| GREEN after repair (1 round ×10, 2 rounds ×1) | 10 |
| Not green | 1 (rejector rep 1 cp5, nondeterministic suite, budget exhausted) |
| RED phase | 371 behavioral, 4 setup error, 1 already satisfied |
| Suite timeouts / per-test time-limit hits in the final gate | 0 / 0 |
| TEST-phase production edits | 0 |
| TEST-phase deletions of earlier tests (spec changes) | 10 checkpoints |

The per-test time limit removed the hanging-suite failure mode of the control pilot (4 timeouts there).
Turn budgets were not binding: B used 23–30 turns per checkpoint on average (A 10–17) out of 60.

## 3. Primary outcome: strict pass rate (ITT), B − A

**Δ = +0.4 pp, 95 % problem-bootstrap CI [−3.0, +4.5]**, 35 problems. A 10.9 %, B 11.4 %.

No detectable effect. The interval excludes effects larger than about ±4.5 points; this is not a claim of
equivalence. Pilots: −2.4 pp (pilot 01), +0.9 pp (control pilot).

## 4. Secondary outcomes (exploratory, many comparisons)

| outcome | A | B | Δ B − A | 95 % CI |
|---|---|---|---|---|
| core pass rate (ITT) | 0.739 | 0.697 | −4.2 pp | [−9.1, +0.2] |
| isolated pass rate (ITT) | 0.261 | 0.252 | −0.8 pp | [−5.1, +3.6] |
| mean hidden-test pass fraction | 0.882 | 0.874 | | |
| regression breakages / trajectory | 3.30 | 2.39 | −0.91 | [−2.19, −0.03] |
| earlier-test failures / trajectory (upstream) | 36.7 | 39.4 | +2.7 | [−4.1, +12.3] |
| mean erosion | 0.706 | 0.650 | −0.056 | [−0.082, −0.034] |
| mean verbosity | 0.337 | 0.365 | +0.028 | [+0.003, +0.055] |
| cost (USD) / trajectory | 4.20 | 7.47 | +3.27 | [+2.64, +3.85] |
| turns / trajectory | 70 | 146 | +76 | [+65, +87] |
| wall clock / trajectory | | | +911 s | [+677, +1151] |
| cost slope per checkpoint | | | +0.054 | [+0.027, +0.081] |

Replicated in all three runs: **lower erosion for B** and **~1.7× the cost**. The core deficit of the pilots
(−7.4, −6.1 pp) shrinks to −4.2 pp and its interval now includes 0. New: B **breaks working behaviour slightly
less often** (true regressions), and its production code is slightly **more verbose**.

## 5. Where B differs (exploratory, post hoc)

By difficulty (strict ITT A/B; core A/B): Easy 9.7/12.2 %, 0.86/0.89 (12 problems); Medium 11.4/11.9 %,
0.68/0.63 (12); Hard 11.6/9.8 %, 0.67/0.55 (11). The core gap is concentrated in Hard problems
(meshctl, dynamic_buffer, dag_execution). Strict ITT, B gains: xjq (0.20 → 0.70), sheeteval (0.07 → 0.21),
log_query (0.20 → 0.40), circuit_eval (0.44 → 0.50); B losses: etl_pipeline, file_query_tool (0.20 → 0), sith
(0.17 → 0), eve_industry (0.42 → 0.33), rejector (0.20 → 0.10). The other 26 problems are identical.

Repetition-level divergence, as in the control pilot (pwd_manager): a B trajectory sometimes settles on a
different reading of the specification at checkpoint 1 and keeps it. Between-repetition gap at checkpoint 1:
A 0.037, B 0.050. B at checkpoint 1, more than 15 points from A's mean: 2 better (dag_execution rep 2,
eve_jump_planner rep 1: 0.82 vs 0.27), 3 worse (eve_market_tools ×2, meshctl rep 1: 0.59 vs 0.93).

Example, meshctl rep 1: B stored state in a global directory (`~/.local/share/meshctl`) with an environment
override that its own tests used, so each of its tests was isolated. The hidden tests run successive commands
in fresh directories; state leaked between them ("mesh 'my-mesh' already exists", 29 failures). A stored state
in the working directory. As with pwd_manager, B's suite encoded B's design, and the gate certified it.

## 6. Conclusion

With equal per-checkpoint budgets, the same model and 35 problems, harness-enforced ATDD did **not** change
the strict pass rate (+0.4 pp, CI ±4 pp). It kept B's code green on its own tests throughout (375/376), produced
less eroded but slightly more verbose code, broke earlier behaviour slightly less often, and cost about 1.7×
more. Its main failure mode is a wrong reading of an ambiguous specification at checkpoint 1, which its own
tests then lock in.

## 7. Harness notes for any follow-up

- Claude Code writes large tool outputs to `<config_dir>/projects/<workspace>/<session>/tool-results/` and asks
  the model to read them; the sandbox denies that directory (it also holds earlier sessions of the same slot).
  6 of 1,140 calls lost that output. A fix would give each call a private config directory, which needs care
  with the login. Small effect, both arms.
- `atdd_protocol_violation` should separate TEST-phase production edits from denied protected-path reads.
