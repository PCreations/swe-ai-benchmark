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
