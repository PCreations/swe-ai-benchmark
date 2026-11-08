# Control pilot analysis (`scb-atdd-check-02`, protocol 0.2.0)

Same 6 problems × 3 repetitions × 2 arms as pilot 01, rerun under protocol 0.2.0
(deterministic green gate + repair loop). Aggregates only; raw data stays on the private
`check-02-data` branch.

## 1. Data integrity — OK

- 36/36 trajectories complete; 301 `claude -p` calls (296 success, 4 `max_turns`, 1 interrupted then retried:
  sith/atdd/rep-03 cp2, attempt 3).
- Every call: `claude-opus-5-5`, CLI 2.1.317, `authMethod` claude.ai, `apiKeySource` none. 0 reads of protected paths.
- Harness: 31 records at 77fbeabb, 161 at 2745400d (revert-mismatch fix, no protocol change). `+dirty` comes only from
  the local `configs/pilot.yaml` (see §6).
- API-equivalent cost ≈ $227 (A $4.66, B $7.94 per trajectory).

## 2. The deterministic gate works

| | count / 96 B checkpoints |
|---|---|
| GREEN at first gate check | 89 |
| GREEN after repair | 3 (repair rounds: 1×4, 2×2, 3×1) |
| Not green at the end (`timeout`, budget exhausted) | 4, **all pwd_manager** |
| RED phase | 91 behavioral, 3 timeout, 2 nondeterministic (all pwd_manager) |
| Allowlist violations / weakening flags | 0 / 0 |

Pilot 01 (no gate) ended 31/96 B checkpoints with red agent tests; now 92/96 are green, and the four exceptions are
one failure mode. Mean B turns used: 29.4 of 60.

### pwd_manager timeouts

The four non-green checkpoints all hit the suite limit (`test_run_timeout_seconds` 600 s → killed at ~601 s) while the
green pwd_manager runs take 68 s on average (max 161 s). The agent wrote interactive tests that hang (they wait on
stdin/prompt). The repair report on a timeout only says "The suite did not finish within the harness time limit": it
names neither the limit nor the hanging test, so the agent spent its repair rounds guessing and ran out of turns.

## 3. Primary outcome: strict pass rate (ITT), B − A

**Δ = +0.9 pp, 95 % problem-bootstrap CI [−5.6, +8.3]** (pilot 01: −2.4 pp [−10, +4.6]). No detectable effect.

| problem | A pilot 01 / check-02 | B pilot 01 / check-02 |
|---|---|---|
| code_search | .40 / .40 | .40 / .40 |
| eve_industry | .39 / .39 | .50 / .56 |
| file_query_tool | .20 / .07 | .00 / .07 |
| migrate_configs | 0 / 0 | 0 / 0 |
| pwd_manager | 0 / 0 | 0 / 0 |
| sith | .11 / .17 | .06 / .06 |

Arm A is the same protocol in both pilots: its test-retest is stable (4/6 problems identical), which supports
the harness's reproducibility. Two problems are unpassable in strict terms for both arms, so they carry no signal for
the primary outcome.

## 4. Secondary outcomes (exploratory)

| outcome | Δ B − A | 95 % CI | pilot 01 |
|---|---|---|---|
| core pass rate | −6.1 pp | [−11.7, −1.1] | −7.4 pp |
| isolated pass rate | −0.2 pp | | |
| regression failures (per trajectory) | +19.7 | [0.7, 49.1] | |
| erosion | −0.076 | [−0.12, −0.033] | −0.12 |
| verbosity | −0.023 | | |
| cost (USD / trajectory) | +3.28 | | ×1.6 |
| turns / trajectory | +78.6 | | ×1.85 |
| wall-clock / trajectory | +1415 s | | |

Per problem (mean hidden pass fraction A / B; regression failures summed over 3 reps A / B; core A / B):

| problem | hidden pass | regression failures | core |
|---|---|---|---|
| code_search | .960 / .947 | 23 / 33 | .96 / .94 |
| eve_industry | .955 / .969 | 31 / 20 | 1.00 / 1.00 |
| file_query_tool | .936 / .923 | 35 / 43 | .98 / .90 |
| migrate_configs | .913 / .904 | 64 / 72 | 1.00 / 1.00 |
| pwd_manager | .725 / .564 | 472 / 736 | .81 / .61 |
| sith | .953 / .914 | 80 / 156 | .91 / .84 |

**"Regression failures" are not breakages.** Upstream counts every failing test from an earlier checkpoint, at
every later checkpoint. Comparing each test with its result at the previous checkpoint: of A's 705, 700 were already
failing before and 5 are new breakages; of B's 1060, 1058 were already failing and 2 are new breakages. Neither arm
breaks working behaviour. B's higher count is its earlier misses (mostly pwd_manager rep 2) counted again at each later
checkpoint. A true-regression metric (passed at k−1, fails at k) should be added to the report.

**Where B's misses come from (pwd_manager).** Checkpoint-1 hidden failures: A 7/7/7 of 55, B 7/34/9. Two of the
three B trajectories match A; the gap is one trajectory. In B rep 2, the spec says "Setup does not leave the vault
open; the user must unlock once more before reaching the main menu". B's tests encoded "setup ends the program, unlock
is a new run", so its helpers start a new process for unlocking. The hidden tests expect unlocking in the same run.
B's code followed its own tests consistently, the gate certified it, and every flow that starts with setup failed.
That trajectory never recovered (hidden pass 0.38 → 0.33 by cp5). The agent's tests contain no information beyond the
spec: they make the agent's reading of an ambiguity explicit and then lock it in. The sith cp4 and file_query_tool cp3
core gaps were not inspected.

Two signals replicate across both pilots: **B has a lower core pass rate** (driven mostly by pwd_manager, then
file_query_tool and sith; without pwd_manager the mean core Δ is about −3.4 pp) and **B produces less eroded
production code**. B costs ~1.7× more. pwd_manager/B rep 2 is an outlier (0.38 hidden pass from cp1), which shows how
noisy a 3-rep cell is.

## 5. Recommendations before the main study

Status: 1, 3 (`calibrate --workers`), the breakage metric and the `+dirty` fix are implemented in protocol 0.3.0; `configs/main.yaml` follows 4–5.

1. **Timeout feedback (protocol change, pre-register before the main study).** On a suite timeout, the gate report
   should name the limit and the test that was running (per-test timeout, e.g. pytest's own `faulthandler_timeout`
   or a harness-side per-test limit, and a `-v` progress tail). The TEST and IMPLEMENT prompts should state the suite
   limit and that tests must not read stdin or wait on interaction.
2. Keep `test_run_timeout_seconds` at 600 s: green suites need ≤ 161 s, so the limit only catches hangs.
3. Calibrate all 36 problems under Docker before the main study; `run` refuses uncalibrated checkpoints.
4. Use the dry-run's `max_calls_with_repairs` for `safeguards.max_total_calls`, and a new `study_id`.
5. The pilots cannot power the primary outcome (CI half-width ~7 pp with 6 problems). Most of the precision comes
   from the number of problems, not repetitions: prefer 36 problems × 1–2 reps over fewer problems × 3 reps.

## 6. Harness notes

- The `+dirty` flag on `harness_git_sha` is set by a local edit to the study config. It should only consider code and
  prompt files, since the config itself is frozen in the study manifest.
