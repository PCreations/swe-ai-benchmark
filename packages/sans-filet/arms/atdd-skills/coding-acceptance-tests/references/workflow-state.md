# Workflow state — schema, persistence, and resume

This workflow is resumable: its durable source of truth is a small JSON state file. The visible
in-conversation checklist mirrors it, but the **file** is what survives a session ending. Keep it
accurate after every step.

## Location

```
<worktree-root>/.claude/work/coding-acceptance-tests/acceptance-tests.json
```

The file is **anchored inside the git worktree the work lives in** — one physical state directory
per worktree — so concurrent sessions in separate worktrees never share a file. Resolve the path
from the work's worktree (`WORKTREE` = its absolute path), never from the session's launch directory
(`CLAUDE_PROJECT_DIR` / process cwd), which for a session that created the worktree points elsewhere.

This file is **separate** from the issue-tracking state (`current-feature.json`); never overwrite
that one.

## Schema

```json
{
  "version": 1,
  "mode": "bootstrap | add-scenario | add-channel",
  "target": "<bounded context / area the suite covers>",
  "channels": ["in-process", "api"],
  "step": 3,
  "status": "in-progress | blocked | complete",
  "steps": { "0": "done", "1": "done", "2": "done", "3": "blocked" },
  "artifacts": {
    "spec": "<path to the test case>",
    "dsl": "<path to the DSL, its driver contract and factory>",
    "drivers": { "in-process": "<path>", "api": "<path>" },
    "factory": "<path to the driver factory, when the consumer has one>",
    "binding": "<path to the runner binding>",
    "isolation": ["<path>"]
  },
  "blocker": {
    "step": 3,
    "reason": "<why the gate cannot pass — the missing precondition, in one line>",
    "unblockedBy": "<the concrete action that clears it, and which skill owns it>"
  },
  "stepMemories": [
    { "step": 1, "note": "scenario chosen + the DSL verbs it introduced" }
  ]
}
```

- `mode` — `bootstrap` (new suite), `add-scenario` (new test on an existing suite), `add-channel`
  (new driver behind the existing DSL). It decides which steps do real work vs are "already
  present".
- `step` — the step currently in progress (0–8). `steps` records per-step status (`done` ·
  `in-progress` · `blocked`) so a resume knows exactly what is done and what is stuck.
- `status` — `in-progress` (a step is being worked), `blocked` (a gate cannot pass because a
  precondition outside this workflow is missing — see below), or `complete` (step 8 passed).
- `artifacts` — the files touched, by layer. On resume this is how you know what already exists.
- `blocker` — present only when `status` is `blocked`. Records which step is stuck, the missing
  precondition, and the action (and owning skill) that clears it, so a resumed session can re-check
  the precondition instead of re-deriving why it stopped.
- `stepMemories` — one short note per completed step: the decisions and the why, not a file dump.
  This is what lets a fresh session recap rather than re-derive.

## Initialize a run (step 0, no file present)

```bash
state="$(git -C "$WORKTREE" rev-parse --show-toplevel)/.claude/work/coding-acceptance-tests/acceptance-tests.json"
mkdir -p "$(dirname "$state")"
tmp="$(mktemp)"
jq -n --arg target "$TARGET" --argjson channels "$CHANNELS_JSON" \
  '{version:1, mode:"bootstrap", target:$target, channels:$channels,
    step:0, status:"in-progress", steps:{}, artifacts:{}, stepMemories:[]}' \
  > "$tmp" && mv "$tmp" "$state"
```

## Persist after a passing Evaluate gate

Record the step done, set the next step in progress, append the memory, and merge any artifacts.
Always write via a temp file so a crash never leaves a half-written file:

```bash
state="$(git -C "$WORKTREE" rev-parse --show-toplevel)/.claude/work/coding-acceptance-tests/acceptance-tests.json"
tmp="$(mktemp)"
jq --arg done "$STEP" --arg next "$NEXT_STEP" --arg note "$MEMORY" \
   --argjson artifacts "$ARTIFACTS_PATCH" \
  '.steps[$done]="done" | .step=($next|tonumber) | .steps[$next]="in-progress"
   | .stepMemories += [{step:($done|tonumber), note:$note}]
   | .artifacts += $artifacts' \
  "$state" > "$tmp" && mv "$tmp" "$state"
```

At step 8, set `status` to `complete` and leave `step` at 8 — the next invocation then starts a
fresh run instead of resuming a finished one.

## Record a blocked step (a gate cannot pass on a missing precondition)

When a step's Evaluate gate cannot pass because a precondition this workflow does not own is absent
— the target bounded context has no `Result`-returning use cases or hand-written in-memory adapters
to drive (step 3), or an asserted prior artifact such as the DSL or in-process driver does not
exist (add-scenario / add-channel) — **do not advance and do not fabricate the missing piece to
force the gate green.** Mark the step `blocked`, set `status` to `blocked`, and record a `blocker`
naming the missing precondition and the skill that owns clearing it (usually `coding-backend`):

```bash
state="$(git -C "$WORKTREE" rev-parse --show-toplevel)/.claude/work/coding-acceptance-tests/acceptance-tests.json"
tmp="$(mktemp)"
jq --arg step "$STEP" --arg reason "$REASON" --arg unblockedBy "$UNBLOCKED_BY" \
  '.steps[$step]="blocked" | .step=($step|tonumber) | .status="blocked"
   | .blocker={step:($step|tonumber), reason:$reason, unblockedBy:$unblockedBy}' \
  "$state" > "$tmp" && mv "$tmp" "$state"
```

Steps already passed (e.g. the spec and DSL built before a step-3 block) stay `done` with their
`stepMemories`, so a resumed run reuses them. Surface the blocker to the user as the run's outcome.

## Resume protocol (step 0, file present and `status != complete`)

1. Read the file. Read `mode`, `target`, `channels`, `step`, `steps`, `blocker`, and **all**
   `stepMemories`.
2. Recap to the user in 2–3 lines: what is being built, which steps are done, and what the last
   `stepMemories` note says was decided.
3. Re-emit the checklist with completed steps checked, then **resume at `step`** — do not redo
   done steps. Verify each "done" artifact still exists on disk (paths in `artifacts`); if one is
   missing, drop that step back to `in-progress`.
4. If `status` is `blocked`, re-check the recorded `blocker` precondition before doing anything
   else: if it is now satisfied, clear `blocker`, set the step back to `in-progress`, and resume;
   if it still holds, re-surface the blocker rather than retrying the gate.
5. If `status` is `complete`, treat it as no run in progress and initialize a new one.
