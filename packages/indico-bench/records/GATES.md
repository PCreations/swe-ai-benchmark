# Gate decisions (owner: Pierre)

## Gate 0 — 2026-11-30

1. Task pool: (a) merged PRs linked to an issue that change app code and pytest tests, plus (b) merged PRs linked to
   an issue that change app code without tests, whose hidden tests the bench writes against behaviour and validates
   (fail at start commit, pass with the reference PR). Both restricted to PRs merged since 2024-06-01.
2. Run data may be pushed to a dedicated branch: `indico-bench-data`.
3. The repository's CLAUDE.md governance (`pnpm bench resume`) does not apply to this bench.
4. Project guide (`arms/guide/CLAUDE.md`) and arm B instruction (`arms/arms.json`) approved as they stand; frozen.
   Arms fingerprint (sha256 of `arms/`): see `records/phase0/arms.sha256`.

## Gate 1 — 2026-11-30

1. Task list approved: 18 tasks (2 multi-module features, 7 symptom-only bugs, 5 changed rules, 4 small local tasks,
   0 refactors), with the shortfall rule of `records/phase1/targets.json`.
2. Decision rule: thresholds not given yet; to be fixed before the main batch (asked again at gate 2).
3. Mini-pilot approved: `runs/mini-pilot.json`, 9 runs, one at a time, caps 150 turns / 60 min / 15 $.

## Gate 2 — 2026-11-30

1. No decision rule with thresholds: the owner wants the study run so that real conclusions can be drawn. The analysis
   is descriptive and paired (B vs C, C vs A, B vs A, same task and repetition), with bootstrap intervals over tasks; it
   states plainly whether the Indico tasks discriminate the arms.
2. Main batch approved: `runs/main-batch.json` (15 tasks x 3 arms x 2 repetitions = 90 runs, seed 20261201), one at
   a time, backup after each run.
3. If a 200k-line project is not enough to draw conclusions, the next study moves to the owner's own ~1.5M-line project.

## v2 decisions — 2026-11-30

Small tickets do not discriminate; the owner asked for much larger tickets (`V2_PLAN.md`).
1. Track L (large real tickets) and Track S (a chained feature) both, with browser QA in the loop: a QA agent tests
   the running Indico and reports bugs as a human tester would (reproduction steps, expected, observed; no hint at the
   solution); the implementer fixes from the report.
2. Track S feature: (a) waiting list and seat transfers for registrations.
3. Arm Q added: C + the three rules applied in Indico's own test idiom (no DSL or driver layer).
4. Track L tickets are rewritten as product tickets with an "Expected interface" section (departure from v1 accepted).
5. Budget accepted: a v2 in the hundreds of dollars at API prices, spanning several usage windows; measured at the v2
   mini-pilot first.

## v2 mini-pilot — 2026-12-01

Approved. Arm B (the ATDD skills as written) is dropped from v2 at the owner's choice: v2 arms are A, C and Q. The
mini-pilot is `runs/v2-mini-pilot.json`: L03 and L04 x A, C, Q x 1 repetition, plus Track S steps S1-S2 for each arm
(12 runs), one at a time.

## Review dropped — 2026-12-01

The blind review (oracle 6.3) is removed from the study at the owner's request: it was not blind (method visible in
the code), not verifiable (diff only), never calibrated, and it dominated the delivered-defects indicator. Delivered
defects = hidden tests failed + regressions (+ regressions of earlier steps in Track S). v1 analysis recomputed
(`records/phase4/`); the v2 runner no longer calls it; both dashboards no longer show it.
