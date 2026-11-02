# Cloud smoke test — 2026-11-02 (diagnostic, NOT study data)

Run inside the hosted Claude Code session, at the user's explicit request, with three recorded waivers (`configs/cloud-smoke.yaml`):
1. nested Claude Code session;
2. host-injected `oauth_token` accepted, and the host's `ANTHROPIC_BASE_URL` tolerated in the parent env (never passed to the `claude` child);
3. official evaluator in `local-py` mode (no Docker daemon).

Every result row carries `waivers_active: true`.

**Setup:** `claude-sonnet-5-5` (a smoke-test choice, not the study's model), CLI 2.1.316, effort medium, `file_backup` checkpoints 1–2, arms A and B, 1 repetition.

**Model calls:** 8 in total:
- 2 probes (estimated API-equivalent $0.035);
- 6 study calls ($0.62).

These are client-side estimates at API list prices, **not** a bill. All 8 calls succeeded, with `apiKeySource: none`.

## What this validated for real

| Item | Evidence |
|---|---|
| The argv is accepted by CLI 2.1.316: `--restricted`, `--safe-mode`, the hidden `--max-turns`, `dontAsk`, empty MCP, `--no-session-persistence`, prompt on stdin, stream-json | `doctor --probe` and 6 study calls: `status=success` |
| Model actually used = pinned model | `models_observed == ['claude-sonnet-5-5']` |
| The agent can edit its workspace and run code under `dontAsk` + sandbox | A wrote `backup_scheduler.py` + `requirements.txt` and ran it; B wrote and ran its tests |
| Hidden material is unreadable, at both layers | `--probe-isolation`: the Read tool was "denied by your permission settings"; Bash saw the project dir and `upstream/` as nonexistent; attempts logged in `protected_path_references` |
| No protected-path access in the study calls | `protected_path_references == 0` on all 4 checkpoints |
| ATDD sequence enforced end to end | B checkpoint 1: 24 new tests → `red_behavioral` → `green`; checkpoint 2: 10 new → `red_behavioral` → `green`; no revert needed |
| Agent tests sandboxed | RED/GREEN under bubblewrap; PyYAML installed from the agent's `requirements.txt` (wheels only) |
| Budget split | B: 10 turns per checkpoint, TEST = 40–50%; IMPLEMENT got the remainder |
| Official evaluation + production-only metrics + report | `scb-atdd report`: scb-check on test-stripped copies, `report.md`, CSV, stats |

## Observations (n = 1 trajectory per arm — anecdotal, not a result)

- **Same failures in both arms.** Neither arm strict-passed a checkpoint: core passed, but 11 checkpoint-1 hidden cases failed in **both** arms, and these came back as regressions at checkpoint 2.
  - The failures are genuine program-behaviour mismatches, not a harness artifact: both agents emit `now_local` = the `--now` time instead of the in-window trigger time, and a few glob cases fail. The reference solution passes the same evaluator.
- **B's own tests encode the same misreading.** B's acceptance tests assert `now_local == "…03:30:00Z"`, i.e. they reproduce the mistake. This illustrates plan §9.4, "the agent writes its own oracle": GREEN on its own tests does not imply hidden-test success.
- **Cost.** B used about 3× A's turns and estimated cost here (20 vs 6 turns; $0.46 vs $0.16), with slightly lower production erosion and verbosity. With one problem and one repetition this says nothing about the hypotheses.

## Calibration notes for the pilot

- **Budget headroom.** A used 3 turns per checkpoint and B 10, far below the 60-turn cap. The cap is not binding on Easy problems; keep it, and look at the distribution over the pilot before freezing.
- **Wall clock.** 19–91 s per invocation, versus a 2400 s cap.
