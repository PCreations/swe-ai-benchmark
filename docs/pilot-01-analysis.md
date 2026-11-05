# Pilot 01 analysis (`scb-atdd-pilot`, 2026-11-03 → 05)

**Scope:** 6 problems drawn at random (2 Easy, 2 Medium, 2 Hard; seed 20261102): `migrate_configs`, `code_search`, `file_query_tool`, `pwd_manager`, `sith`, `eve_industry`. That is 32 checkpoints, × 2 arms, × 3 repetitions = 36 trajectories and 192 evaluated checkpoints.

**Setup:** `claude-opus-5-5`, CLI 2.1.317, effort medium, protocol 0.1.0, run on the user's Mac with the official Docker evaluator.

This is a **pilot**: it tests feasibility and calibrates the protocol. With 6 problems, every interval below is wide and no result is confirmatory.

## 1. Data integrity — OK

| Check | Result |
|---|---|
| Trajectories complete | 36/36, no censoring |
| Model calls | 289 (288 planned + 1 retry), all `claude-opus-5-5` on CLI 2.1.317. The CLI auto-updated to 2.1.318 mid-pilot; the harness refused it, so no version mixing |
| Authentication | `claude.ai` subscription on every call, `apiKeySource: none` everywhere |
| Infrastructure incidents | 1 false `malformed_output` (harness redaction bug, fixed in `6c7c5ac9`), retried successfully |
| Budget caps | never hit (no `max_turns`, no timeout) |
| Hidden-test isolation | no reference to the project, `upstream/` or hidden tests in any transcript (raw-text audit, robust to the pre-fix transcript corruption) |
| Protocol violations (B) | 0 TEST-phase production edits, 0 weakened tests |

Two harness issues were found during the analysis and fixed **before any main study** (see §6). Neither touches the hidden tests.

## 2. Primary outcome: strict-pass rate (ITT), B − A

**Δ_global = −2.4 pp, 95% problem-bootstrap CI [−10.0, +4.6].** There is no evidence that the ATDD workflow improves strict correctness. With 6 problems the interval cannot exclude small effects in either direction.

| Problem | Δ strict (B − A) |
|---|---|
| code_search | 0.0 |
| eve_industry | +11.1 |
| file_query_tool | −20.0 |
| migrate_configs | 0.0 (both arms 0%) |
| pwd_manager | 0.0 (both arms 0%) |
| sith | −5.6 |

**Strict pass is a harsh, floored outcome.** Agents pass 73–97% of hidden tests, but a single failing test fails the checkpoint. Mean hidden-test pass fraction: A 0.911, B 0.897.

## 3. Secondary outcomes (exploratory; many comparisons, 6 clusters)

| Metric | Δ (B − A) | 95% CI | Reading |
|---|---|---|---|
| Core-test checkpoint rate | −7.4 pp | [−14.1, −1.9] | Same direction on every problem: B ≤ A on all 6, < A on 3. A hypothesis for the main study, not a finding |
| Isolated rate | −5.6 pp | [−17.6, +1.9] | — |
| Regression failures / trajectory | +6.4 | [−0.9, +14.7] | — |
| Est. API-equivalent cost / trajectory | +$2.84 | [+1.98, +3.59] | B $7.45 vs A $4.61 (×1.6) |
| Turns / trajectory | +67.5 | [+55, +78] | 148 vs 80 (×1.85) |
| Wall clock / trajectory | +20.6 min | [+12.9, +31.9] | 40 vs 19 min (×2.1) |
| Cost slope per checkpoint (H3) | +0.03 | [−0.06, +0.11] | no evidence that B's cost grows more slowly |
| Mean erosion (production code only) | −0.120 | [−0.183, −0.069] | B lower (0.59 vs 0.71) |
| Mean verbosity | −0.057 | [−0.132, +0.003] | B lower (0.27 vs 0.32) |

**Structure (H4).** B's production code is smaller (1,032 vs 1,319 LOC) and has fewer high-complexity functions (12.6 vs 17.8). Test files are stripped for both arms. Erosion and verbosity are ratios, so this is "less and simpler code", not proven maintainability.

## 4. ATDD adherence (B)

- **RED:** 96/96 checkpoints `red_behavioral`. The test-first sequence was genuinely followed.
- **GREEN:** 64 `green`, 31 `red_remaining`, 1 `timeout`. In about a third of checkpoints, B ended IMPLEMENT with its own acceptance tests still failing.
- **GREEN predicts hidden success weakly.** The strict pass rate is 22% when GREEN versus 6% otherwise; the hidden pass fraction is 0.908 versus 0.888.
- **TEST share:** 43% of B's turns.
- **Endogenous oracle.** In `migrate_configs`, the same hidden tests fail in all 6 trajectories, and the reference solution passes them. This is a misreading of the spec shared by the model, which B's own tests encode instead of catching (plan §9.4).

## 5. Benchmark validity: unpassable checkpoints

The official **reference solution** of `pwd_manager` fails hidden tests at checkpoints 3, 4 and 5 (15, 29 and 32 tests in the `local` evaluator; most are interactive "timed out waiting for pattern" tests). Strict pass is therefore impossible there for **any** agent, and the problem contributes a floor of 0 to both arms.

`scb-atdd calibrate` (no model call) now measures this for every checkpoint. The report adds `strict_vs_reference`: the agent fails no test that the reference passes. Preview of the calibration for the pilot problems: see §5b.

### 5b. Calibration preview (local evaluator, this container)

_Pending: filled in once the calibration run completes._

## 6. Harness issues found in the pilot (all fixed)

1. **False `malformed_output`.** Redaction ran on raw JSON before parsing. Fixed (`6c7c5ac9`). Effect on the pilot: 1 retry; 32 pre-fix transcripts have corrupted lines, so their tool traces are incomplete. Results are unaffected, because they come from intact result lines.
2. **Shared temp directory (macOS).** The agents' `$TMPDIR` was Claude Code's shared temp root.
   - 3 sessions listed the names of the user's other projects;
   - agents used it as scratch space across trajectories;
   - the audit found **no case** of reuse of another trajectory's content.

   Fixed (`2388cf5e`): a private temp dir per call, and the shared temp roots are protected. On Linux, the evaluator's temp (which holds hidden tests during evaluation) was also moved under `runs/`.
3. **Harness version not recorded.** Fixed (`616c7410`): every record now carries `harness_git_sha`.

## 7. Calibration for the main study

- **Budget:** the 60-turn / 3,600 s caps were never binding. A used 15 turns per checkpoint on average, B 28 (max 60), and the longest invocation took 22 min. Keep the caps: the comparison stays budget-matched without truncating either arm.
- **Precision:** the SD of Δ_p across problems was 10 pp. With 36 problems, the 95% CI half-width is ≈ ±3.4 pp, so effects of about 5–7 pp become detectable.
- **Cost:** the pilot used 289 calls ≈ $217 API-equivalent over 3 days (peak 188 calls/day). The main study (196 checkpoints × 3 reps) is about 1,770 calls ≈ $1,300 API-equivalent. That is ≥ 10 days at the pilot's pace, depending on subscription limits.

## 8. Recommendations before the main study

1. `git pull` and bump `protocol_version` to `0.2.0` (harness changed). Use a new `study_id`.
2. Re-run `doctor --probe-isolation` on the Mac: it now includes a shared-temp canary.
3. Run `scb-atdd calibrate` over all 36 problems **in Docker** (no quota). Keep strict ITT as the primary outcome (as preregistered), with `strict_vs_reference` and the hidden-test pass fraction as prespecified secondary outcomes.
4. Keep prompts, model, CLI version (pinned, auto-update disabled), budget and problem set rules unchanged.
5. Treat the pilot's core-test signal (§3) as a hypothesis to test, not as a result.
