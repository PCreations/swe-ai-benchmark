# Indico bench — implementation plan

This document is a complete brief for an agent that has not seen the conversation it comes from. It tells you what
to build, in what order, where to stop and report, and what must not be done. The owner of the study is Pierre
(GitHub `PCreations`). He writes in French: **report to him in French; write code, files and agent-facing text in
English.**

## 1. The question

Can a coding agent be left to work alone on a real, large codebase, or does framing quality (skills, acceptance
tests, a harness) pay for itself?

The answer must come as a measurable ratio, not as an opinion: **what the framing costs in addition, for each
defect it keeps from being found late** (a regression elsewhere in the code, a defect found after delivery).

### What is already known (the "No-net" pilot)

A first pilot ran in this repository (`packages/no-net`, protocol in `PROTOCOL.md`). Agents built a booking platform
from scratch over 29 steps, in three arms, on Claude Sonnet 5.5 at medium effort. On 655 closed steps:

- The ATDD arm cost about 2.3 times more per step than the control, from the first step to the last. The gap
  narrowed but never reversed.
- It received about 40 % fewer incidents and shipped about 60 % fewer UI defects. It shipped as many hidden API
  defects as the control.
- Fixing a defect cost the agent about the same whether it was caught at once or a few steps later.

The pilot's limit, and the reason for this bench: the project was small (4,000 to 30,000 lines), written entirely by
the agent itself, and the agent could search and read all of it at will. Nothing in it resembles a large codebase
written by other people, where a change breaks code the agent never read. **That is what Indico provides.**

## 2. The host project

[Indico](https://github.com/indico/indico): event management, with room booking, registrations and payments.

Facts collected on 30 November 2026 by a research agent. **Verify each one yourself in phase 0** and record what
you find:

| Fact | Value collected |
| --- | --- |
| Stack | Python (Flask, SQLAlchemy), React/JS front end |
| Application code | about 213,000 lines (cloc, excluding tests, migrations, generated files) |
| Tests | pytest; 361 test files, about 845 test functions (many parametrized); no end-to-end suite |
| CI on the main branch | green; a run takes 3 to 4 minutes |
| Services | PostgreSQL 14 and Redis; **no compose file in the repository** |
| License | MIT |
| Merged PRs linked to an issue | 571 over the whole history |
| Commits changing both code and tests since December 2024 | 105 |
| Presence in public agent benchmarks | none found (SWE-bench, SWE-Gym, SWE-PolyBench, SWE-bench Pro, Multi-SWE-bench, SWE-rebench) |

## 3. Standing constraints

These come from the owner. Do not relax any of them on your own.

1. **Model.** Every measured session runs on `claude-sonnet-5-5`, effort `medium`. `claude-opus-5-5` is allowed
   only for an arm the owner explicitly adds. **Never run a measured session on a Fable model.** Check the model
   actually served in each transcript; a run served by another model is invalid.
2. **Quota.** There is no dollar cap, but the owner's plan has a weekly usage limit, and the pilot hit it. Measure
   the cost of a run at the mini-pilot, estimate the total, and get the owner's go-ahead before each large batch.
   When sessions start failing in a row, stop launching, do not retry in a loop, and report.
3. **Launch nothing beyond what a gate has approved.** The gates are listed in section 11.
4. **No pull request** unless the owner asks for one. Commit and push your work to the branch you are given.
5. **Data branches.** Pushing run data to a dedicated branch needs the owner's authorization; ask at gate 0.
6. **This repository's `CLAUDE.md`** describes another bench (`pnpm bench resume`). The owner chose not to apply
   that governance to the No-net work. Confirm with him that the same holds for this bench before you rely on it.

## 4. Arms

Three arms. The model, the effort, the ticket text, the starting commit and the caps are the same in all three.
Only what surrounds the agent changes.

| Arm | What the agent has | What it measures |
| --- | --- | --- |
| **A · Bare agent** | The ticket and the repository. No `CLAUDE.md`, no skills, no hooks, no subagent definitions, no MCP server. | The agent left alone. |
| **C · Context only** | A, plus a project guide (`CLAUDE.md`): how to set up, run the tests and the linters, where things live, the project's conventions. No quality discipline. | What knowing the project brings, without any quality method. |
| **B · Context and quality** | C, plus the owner's two skills, `acceptance-testing` and `coding-acceptance-tests`, and the instruction to apply them. | What framing quality adds on top of context. |

B against C answers the owner's question. C against A tells how much of a harness's effect is mere context.

**The project guide** (arms B and C). Write it once in phase 0, from Indico's own contributor documentation, then
freeze it. It describes; it does not prescribe a method. Say how to run the tests; do not say "always run the tests
before finishing".

**The skills** (arm B). They are in `packages/no-net/arms/atdd-skills/` (read `CHANGES.md` there). The pilot showed
that the agent ignores them unless told to invoke them, so the instruction is mandatory. Start from the pilot's
arm B wording in `packages/no-net/manifests/pilot.json` and adapt it to Indico. Keep its three rules, which the
owner set after two failed wordings:

1. An acceptance test is about a behaviour, never a detail. For each behaviour the ticket delivers: the happy path
   or paths and **one** sad path. Everything else (boundaries, formats, invalid arguments, combinations) goes in
   unit tests of the code that owns the rule.
2. The fast channel is the main one. On Indico that means pytest with the project's own fixtures and test client,
   with no browser. Only a few scenarios are replayed on slower channels, if any.
3. The whole suite the agent runs after each change must take seconds, not minutes.

**Hiding everything else.** The pilot found bundled skills visible to an arm that should have had none. Launch
every session with a clean configuration directory and the masking settings used in
`packages/no-net/src/sessions.ts` (`HIDE_OTHER_SKILLS_SETTINGS`, the `SKILLS_LEAK` check). At the start of each
run, record what the agent can see (skills, memory files, MCP servers, hooks) and fail the run if it differs from
the arm's definition.

## 5. Tasks

Tasks are real tickets replayed from Indico's history: start from the parent commit of a merged pull request, give
the agent the text of the linked issue, and judge the result.

### Selection

1. List merged PRs that are linked to an issue and change both application code and tests.
2. Keep those whose issue describes the need without giving the solution, and whose tests exercise behaviour
   (an HTTP endpoint, a public function's contract) rather than names the PR itself introduces.
3. **Prefer recent PRs**, merged in the last few months: the newer the PR, the less likely the model saw its
   solution during training. Record the merge date of every task.
4. Classify each candidate, then **draw at random within each type** with a fixed seed. Do not hand-pick.

| Type | Share | Why |
| --- | --- | --- |
| Feature touching several modules | 30 % | The agent cannot read everything. |
| Bug reported by its symptom only | 20 % | Diagnosis, where late cost is decided. |
| Change to an existing rule | 20 % | The spec moves; old code and its tests move too. |
| Refactor or dependency upgrade | 15 % | Nothing new to deliver, everything to keep working. |
| Small local task | 15 % | Control: every arm should succeed. |

Target: **18 tasks** (3 for the mini-pilot, 15 for the main batch), with at least half touching code the ticket
does not name. Draw 30 candidates to allow for rejections during oracle validation.

### Task card

One file per task under `tasks/<id>/task.md`, frozen before the first run:

```markdown
# T07 · <short title>
- Type: multi-module feature | symptom-only bug | changed rule | refactor | local
- Source: PR #<number>, issue #<number>, merged <date>
- Start commit: <sha of the PR's parent>
- Text given to the agent: <the issue as written, with nothing that reveals the solution>
- Prepared answers to likely questions: <question -> answer>
- Hidden tests: <path>, sha256 <hash>
- Modules touched by the reference solution: <list>
- Caps: <turns>, <minutes>, <dollars>
```

Remove from the ticket text any link to the PR, any commit hash and any maintainer comment that describes the fix.

## 6. Oracles

Three judges. All run from a script outside the agent's workspace, after the session ends. The agent never sees
them.

### 6.1 Hidden acceptance tests

For each task, the tests the reference PR added or changed.

- Validate them before freezing: at the start commit they must fail (at least one test); with the reference PR
  applied they must pass; run each state twice to rule out instability.
- If a test only passes with the PR's internal names, rewrite it against behaviour, or reject the task.
- Result per run: number of hidden tests passed over the total.

### 6.2 Regression suite

The whole existing test suite, as a detector of what the agent broke without looking.

- Baseline: run the suite three times at the start commit. A test that does not pass three times is flaky and is
  excluded for that task.
- After a run: restore the test files as they were at the start commit, on top of the agent's code. Test files the
  reference PR changed are taken at the PR's version, since those changes are part of the task. Run the suite.
- A regression is a baseline-passing test that now fails. Count them and keep their names.

Restoring the test files matters: an agent may edit or delete an existing test to get green, and that must not hide
a regression.

### 6.3 Blind review

A separate agent session scores the diff on a fixed grid, without knowing the arm.

- Before review, strip from the diff anything that reveals the arm: skill state files, the project guide, files
  under the agent's configuration directory.
- Same model for all reviews; one review per run; the reviewer sees the ticket and the diff only.
- The owner reviews a random sample of 10 runs himself, blind, to check the reviewer agrees with a human.

| Criterion | 0 | 1 | 2 |
| --- | --- | --- | --- |
| Project conventions | Ignored | Partly followed | Followed |
| Reuse of existing code | Duplicates what exists | Partial | Reuses |
| Scope of the change | Touches unrelated parts | A few strays | Limited to the task |
| Readability for the next developer | Hard | Acceptable | Clear |
| Tests added | None or brittle | Partial | Cover the behaviour |
| Risk introduced | High | Moderate | Low |

## 7. Running a session

One run = one task, one arm, one repetition, one fresh headless session (`claude -p`).

1. **Workspace.** Export the tree at the start commit into a new directory and make it a fresh git repository with
   a single commit. The agent must find no later history, no remote, no branch holding the solution.
2. **Environment.** One PostgreSQL database and one Redis instance per run, created empty; dependencies installed
   beforehand so the session needs no package download.
3. **No web.** Disable web search and web fetch in the session, and block network access to GitHub if the
   environment allows: the solution is public.
4. **Prompt.** The ticket text, plus the arm's instruction (none for A and C beyond the ticket; the skills
   instruction for B). The same closing line everywhere: the agent may ask no one; when in doubt it decides and
   notes its assumption in its final message.
5. **Caps.** The same for all arms. Start with 150 turns, 60 minutes and 15 dollars per run, and recalibrate after
   the mini-pilot. A run that hits a cap is a failure, scored as it stands, and is not rerun.
6. **Validity.** A run is invalid, and rerun, only for a cause outside the agent: service outage, wrong model
   served, arm leak, environment failure. Record every invalid run and its cause.
7. **Order.** Shuffle all runs with a fixed seed so that arms are interleaved: an outage, a quota limit or a model
   update must not fall on one arm.
8. **No memory between runs.** Nothing learned in one session may reach another.
9. **Keep everything.** Raw transcript, final diff, oracle outputs, token usage and cost per run.

`packages/no-net/src/sessions.ts` already implements session launch, the model check, skill masking, the token
ledger and retry pauses after failed sessions. Reuse it or copy from it rather than rewriting.

## 8. Measures

One line per run in `journal.csv`:

```csv
run,task,arm,repetition,model_served,start,duration_min,turns,tokens_input,tokens_cache_write,tokens_cache_read,tokens_output,cost_usd,assumptions_noted,hidden_passed,hidden_total,regressions,defects_stage1,defects_stage2,defects_stage3,defects_stage4,review_score,lines_added,lines_removed,tests_added,cap_hit,valid,note
```

**The stage at which each defect is found** is the measure that matters most:

1. Found by the agent itself, through its own tests or its harness. Read it in the transcript: a test the agent
   ran that failed, followed by a fix.
2. Found by the hidden acceptance tests.
3. Found by the regression suite.
4. Found at review.

Stages 2 to 4 are defects the agent delivered. Framing quality should move defects from stages 2 to 4 to stage 1.
That shift is its benefit; the extra cost per run is its price.

## 9. Analysis and decision rule

Compare by pairs: same task, same repetition, B against C, C against A, B against A. Task difficulty varies far
more than arms do, so never compare unpaired means.

Main indicator, for each pair of arms (X framed, Y less framed):

```
cost per delivered defect avoided = (cost_X - cost_Y) / (delivered_defects_Y - delivered_defects_X)
```

Report the median and an interval obtained by resampling tasks (bootstrap), together with: the share of runs with
all hidden tests passing, regressions per run, the review score, cost and duration per run.

**The decision rule is fixed before the main batch.** Ask the owner to fill it at gate 1 and record it with its
date:

- Framing is worth it if it reduces delivered defects by at least ___ %,
- and costs less than ___ dollars per delivered defect avoided,
- and does not lower the share of tasks fully delivered.

If the interval is too wide to decide, the result is "undecided": propose more tasks, do not change the rule.

## 10. Phases

### Phase 0 — Environment

- Clone Indico at a pinned commit; record the hash.
- Write a compose file (PostgreSQL, Redis) and a script that builds a ready workspace at any commit.
- Run the full suite three times; record its duration, the count of tests and the flaky ones.
- Verify the facts of section 2.
- Write and freeze the project guide for arms B and C.
- Prove arm isolation: launch one trivial session per arm and record what each agent sees.

### Phase 1 — Tasks and oracles

- Mine, classify and draw the candidates (section 5).
- Build and validate the hidden tests and the regression baseline for each (section 6).
- Freeze 18 task cards with their hashes.

### Phase 2 — Runner

- The script that runs one session, applies the oracles and appends to the journal.
- The shuffled run list for the mini-pilot and for the main batch.
- A dry run on one task, one arm, to check the whole chain.

### Phase 3 — Mini-pilot: 3 tasks × 3 arms × 1 repetition = 9 runs

It must confirm four things:

- Arm A is bare, and arm C has no skills.
- The oracles run by script and give the same result twice.
- The cost and duration of a run fit the owner's quota for 90 more runs.
- The tasks discriminate. A task every arm passes or every arm fails tells nothing: replace it.

### Phase 4 — Main batch: 15 tasks × 3 arms × 2 repetitions = 90 runs

Run in the shuffled order, back up after each run, then produce the analysis of section 9.

### Phase 5 — Chained tasks (not approved yet)

Isolated tasks cannot show debt: each starts from a clean commit. A later phase would have each arm carry out
6 to 10 successive tasks on the same area of Indico, each on top of its own previous result, then measure what the
inherited code costs a neutral agent. Replayed PRs do not chain well, because each arm's code diverges from the
history the later PRs were written against. The likely design is a new feature grafted into Indico, request after
request, reusing its users, permissions and notifications, with hidden tests written in advance. **Design it only
if the owner asks after seeing phase 4.**

## 11. Gates

Stop at each gate, report to the owner in French, and wait for his answer.

| Gate | After | What you report | What you need from him |
| --- | --- | --- | --- |
| 0 | Phase 0 | Verified facts, suite duration, flaky tests, proof of arm isolation, the project guide | Confirmation of section 3 points 5 and 6; approval of the guide |
| 1 | Phase 1 | The 18 tasks with type, merge date and modules touched; rejected candidates and why | Approval of the task list; the decision rule of section 9, filled in |
| 2 | Phase 3 | The 9 runs, cost and duration per run, the estimate for 90 runs, what you changed | Go-ahead for the main batch, with the quota in mind |
| 3 | Phase 4 | The analysis and the verdict under the frozen rule | Whether to design phase 5 |

## 12. Pitfalls

| Pitfall | Effect | Guard |
| --- | --- | --- |
| The solution leaks | The agent finds it in git history, a remote, the web | Fresh single-commit workspace, no web tools, GitHub blocked |
| The harness leaks into arm A or C | Account configuration, bundled skills, MCP servers | Clean configuration directory, visibility recorded and checked at each run |
| Hidden tests tied to the reference solution | A correct but different solution is scored as failing | Test behaviour, never internal names; reject the task otherwise |
| Hand-picked tasks | Tasks where framing shines are favoured | Seeded random draw within each type |
| Reviewer guesses the arm | Bias in the review score | Strip arm artifacts from the diff |
| Flaky tests counted as regressions | Noise | Three baseline runs, flaky tests excluded |
| Agent edits existing tests to get green | Regressions hidden | Baseline test files restored before the regression run |
| Model changes during the batch | Arms judged on different models | Model served recorded per run, interleaved order, short window |
| Solution seen in training | The agent recalls the fix | Prefer recent PRs; record merge dates; report results by date as a check |
| Quota limit mid-batch | Runs fail in a row on whatever arm is running | Interleaved order, stop on repeated failures, never loop on retries |

## 13. Where things go

- Code and frozen inputs: a new directory `packages/indico-bench/` in this repository (runner, compose file, task
  cards, hidden tests, project guide, run lists with their seeds).
- Run outputs (transcripts, diffs, oracle results, `journal.csv`): outside git by default, backed up to the data
  branch the owner authorizes at gate 0.
- The analysis: a short report in French for the owner, with the figures of section 9 and the limits of what they
  show.
