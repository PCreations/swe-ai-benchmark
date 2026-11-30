# Gate decisions (owner: Pierre)

## Gate 0 — 2026-11-30

1. Task pool: (a) merged PRs linked to an issue that change app code and pytest tests, plus (b) merged PRs linked to
   an issue that change app code without tests, whose hidden tests the bench writes against behaviour and validates
   (fail at start commit, pass with the reference PR). Both restricted to PRs merged since 2024-06-01.
2. Run data may be pushed to a dedicated branch: `indico-bench-data`.
3. The repository's CLAUDE.md governance (`pnpm bench resume`) does not apply to this bench.
4. Project guide (`arms/guide/CLAUDE.md`) and arm B instruction (`arms/arms.json`) approved as they stand; frozen.
   Arms fingerprint (sha256 of `arms/`): see `records/phase0/arms.sha256`.
