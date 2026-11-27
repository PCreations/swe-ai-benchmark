# no-net conductor (`packages/sans-filet`)

Conductor of the "no-net" experiment (`PROTOCOLE.md` §4, `docs/sans-filet/conception.md`, work package C). It plays
trajectories of the F-PLATFORM-NET scenario along a **path of steps**, with no consolidated specification, partial
and late feedback, a web interface, exploratory QA and debt probes. It reuses the NET bench unchanged (gate, model,
candidate service, session launcher, token ledger); nothing in `packages/oracle`, `packages/scenario`,
`packages/activities`, `packages/agents` or `acceptance/` is modified.

## Commands

```
pnpm build                                          # root packages
(cd packages/scenario-en && node ../../node_modules/typescript/bin/tsc -p .)   # English overlay
pnpm exec tsc --build packages/sans-filet           # this package (not in the root tsconfig references)
eval "$(tools/sans-filet/up.sh)"                   # PostgreSQL + Kafka (work package A)

node packages/sans-filet/dist/cli.js run    --manifest <file>            # conduct, or resume, every trajectory
node packages/sans-filet/dist/cli.js status --manifest <file> [--json]
node packages/sans-filet/dist/cli.js report --manifest <file>            # JSON on stdout
node packages/sans-filet/dist/cli.js backup --manifest <file> [--push] [--remote <url>]
```

`run` is idempotent: after any stop (kill -9, container restart), run the same command again. One worker process per
trajectory (`parallel` at a time), each under the process name `sf-conduct`; logs in `<root>/logs/`.

Dry run without any model call (fake `claude`, fake candidate, stubbed UI oracle):

```
source packages/sans-filet/dry-run/env.sh
node packages/sans-filet/dist/cli.js run --manifest packages/sans-filet/dry-run/manifest.json
```

Other dry-run pieces:

- `dry-run/manifest-real-ui.json` + `dry-run/plan-real-ui.json`: the REAL UI oracle in the hidden measure, against
  the fast fake service behind the reference UI (`dry-run/reference-candidate.mjs`), with injected UI defects and
  retired screens left in place. Run `packages/ui-oracle/build.sh` first (its `dist/` is git-ignored; without it
  `"oracle": "auto"` falls back to the stub — the run log and `sf_controls.ui_impl` say which one was used). Set
  `BENCH_FAKE_CLAUDE_SF_PLAN` to the plan before sourcing `dry-run/env.sh`; raise `sleep_ms` in the plan to make
  sessions last as long as real ones, otherwise every step closes before a measure completes and no incident reaches
  a request.
- `dry-run/time-ui-replay.mjs <period> <revision> [--manifest <file> --step <n>]`: times a full or sampled interface
  replay outside any trajectory; `dry-run/sampling-table.mjs [manifest]`: what the sampling replays at each step.
- `dry-run/check-period-leak.mjs`: no scenario period number in what the agents read.
- `dry-run/cleanup.mjs <manifest-id>=<database>`: drops the database and the trajectory services of a dry run, and
  nothing else.

## Manifest

`manifests/pilot.json` is the pilot manifest; `dry-run/manifest.json` the dry-run one. Keys:

```jsonc
{
  "id": "pilot",                      // [a-z0-9-]; trajectory ids are "<id>|<arm>|rep<n>"
  "root": "../../../.bench/no-net-pilot",   // workspaces, relay, logs, archives, backup (keep it outside /tmp)
  "database": "sf_pilot",             // created if missing
  "arms": [                           // an arm is entirely defined here
    { "id": "T", "instruction": null, "model": "claude-sonnet-5-5", "effort": "medium" },
    { "id": "D", "instruction": "Method: develop with ATDD. Use the ... skills ...", "skills_dir": "../arms/atdd-skills",
      "model": "claude-sonnet-5-5", "effort": "medium" },
    { "id": "V", "instruction": "Method: before delivering, verify in a real browser ...", "enabled": true,
      "model": "claude-sonnet-5-5", "effort": "medium" }],
  "repetitions": 3,
  "path": [{ "period": 1, "revision": 0 }, ...],  // default: the 29-step pilot path below
  "steps": 29,                        // play only a prefix of the path
  "request": { "include_clarifications": false },
  "po":    { "model": "...", "effort": "...", "enabled": true, "max_questions_per_session": 5, "max_questions_per_step": 20,
             "guard": { "max_turns": 15, "max_usd": 1, "max_minutes": 4 } },
  "split": { "model": "...", "effort": "...", "enabled": true, "max_tickets": 8 },
  "acceptance": { "max_fix_turns": 3 },
  "measure": { "concurrency": 1,     // hidden measures of one trajectory running at once
               "ui": { "max_steps_total": 3000, "max_steps_per_sequence": 150, "max_steps_per_changed_sequence": 400, "old_clauses": null } },   // "ui": "all" = full replay
  "incidents": { "probability": 0.25 },
  "qa":    { "model": "...", "effort": "...", "enabled": true, "every": 1, "guard": { "max_turns": 80, "max_usd": 4, "max_minutes": 40 } },
  "probes": { "model": "...", "effort": "...", "steps": [6, 14, 21, 29], "max_fix_turns": 8, "max_usd": 40, "next_ticket": true },
  "guard": { "max_turns": 300, "max_usd": 15, "max_minutes": 120 },   // per candidate session
  "session": { "pid_namespace": true, "max_retries": 2 },
  "ui": { "oracle": "auto" },         // auto: packages/ui-oracle/dist/index.js if present, else the stub; "stub"; or a module path
  "backup": { "minutes": 30, "repo": null, "remote": null, "branch": "sans-filet-data" },
  "parallel": 3
}
```

**Arms.** `instruction` is free text appended verbatim to every session of the arm (`null`: none; `"NET"`: the
English ATDD + SOLID sentence of the NET study). `enabled: false` declares an arm without playing it. `skills_dir`
installs every `<name>/SKILL.md` directory of that folder (any number; files at its root are ignored) in
`<workspace>/.claude/skills/` before each session of the arm, and adds the `Skill` tool to the session. The manifest
is refused when a skill links to a sibling skill (`](../<name>/SKILL.md)`) that is not in the folder, unless the arm
sets `allow_missing_skill_refs: true`.

**Models.** Every role (each arm, `split`, `po`, `qa`, `probes`) declares `model` and `effort`; there is no default
and no top-level `model`. Only `claude-sonnet-5-5` and `claude-opus-5-5` are accepted (`ALLOWED_MODELS` in
`src/plan.ts`); anything else is refused when the manifest is loaded, before any session. After each session the
runtime's `modelUsage` must name the requested model and no other: otherwise the attempt is refused with the named
error `MODEL_MISMATCH`, recorded in `sf_invalid_sessions` with, per model that appeared, its tokens by kind, its
share of the total and whether it is on the allowlist, and the session is replayed. `sf_sessions.served_models`
keeps the served model; prices follow the model of each call (token ledger).

**Guardrails of the pilot manifest.** In the NET study the control arm cost 0.2 to 1 $ per period, all sessions of the
period together (delivery and fixes). Here one step is split into up to 8 delivery sessions and the candidate also
builds and drives a web interface, so a session is expected to stay well under 1 $ and a step under a few dollars.
The caps are set an order of magnitude above that, to stop a runaway session without ever cutting a normal one:

| cap | value | reasoning |
|---|---|---|
| candidate session (`guard`) | 15 $, 300 turns, 120 min | 15× the most expensive whole NET period, for one session |
| QA session | 4 $, 80 turns, 40 min | exploration is bounded by design; 4× a NET period |
| product owner answer | 1 $, 15 turns, 4 min | one short answer read from four files |
| probe (`probes.max_usd`, whole probe) | 40 $, 8 fix turns | a full return to green of a repository, or a whole next step |

Worst case if every session hit its cap is far above the budget (one step: 1 split + 8 deliveries + 3 fixes = 180 $);
the caps are safety stops, not the expected spend. `--max-budget-usd` is enforced by the CLI with its own price
table, not with the NET tariffs used in the report: treat it as approximate. Revisit the values after the first
real steps (`report` gives the price per ticket).

## One step

A trajectory is a path of steps; each step targets a (scenario period, UI revision). The gate and the expected model
are defined per period and every scenario starts from an empty state, so "the service of period k" is checkable
whatever path led there. Step types: `initial`, `advance` (+1 period), `jump` (several periods), `rollback` (earlier
period: rules leave, rules they had replaced come back, routes disappear and must answer 404), `redesign` (same
period, next UI revision). The candidate never sees a period number: requests are numbered `T01`, `T02`…

1. **Request** (`tracker/tickets/Txx.md`): difference of clauses in force between the previous target and this one
   (added / replaced / restored / removed, with the full text of the rules — not their clarifications, unless
   `request.include_clarifications`), contract difference (routes, topics),
   screen redesign notice; plus the user incident reports drawn at the previous step and the QA report written
   during the previous step. Stored once in `sf_tickets`, never rewritten. For a one-period advance it has the same
   clause sections and examples as the NET ticket of that period.
2. **Exploratory QA**, in parallel for the whole step: a separate agent explores the version delivered at the
   previous step, deployed from a copy of that commit with its own database, topics and port.
3. **Split session**: writes `tracker/backlog/Txx.json` (1–8 tickets `{title, description, criteria, origin}`). Any
   other change is undone (the workspace head goes back; the fact is recorded in `sf_backlogs.foreign_changes`). An
   unusable backlog falls back to one delivery session for the whole request.
4. **One fresh delivery session per ticket**, in order; commit after each.

   In every split, delivery and fix session (and in the probes) the agent can run `ask-po "<question>"`: a product
   owner agent, launched by the conductor in its own directory, answers from the private specification of the
   step's target (rules WITH their clarifications, contract, `docs/ui.md`, the request). At most
   `max_questions_per_session` questions per session and `max_questions_per_step` per step; over the cap, on a
   timeout or on a failure the command prints that the product owner is unavailable — it never fails the session.
   Every question is in `sf_po_questions`; answered ones are shown to later sessions in `tracker/questions/`.
5. **Acceptance** on the whole step, **by API only** — the browser is never a blocking gate: entering and restored
   clauses over HTTP (targeted sequences of the full NET gate) and removed routes answering 404. On failure:
   `acceptance-report.json` (rule, finding, HTTP reproduction) and a fix session; at most 3 fix turns, then the step
   is closed as is. A pure screen redesign has nothing to accept by API: `acceptance: none`; its defects only come
   back through exploratory QA and incidents.
6. **Hidden measure, asynchronous**: when the step closes, its commit is archived and a measure is scheduled
   (`sf_measure_runs`). It runs in parallel with the next steps, on a separate deployment of that commit (own
   directory, database, topics, port): interface replay of a sample of the targeted sequences of the clauses in
   force (`measure.ui`, see "Interface sampling"), the check that withdrawn operations have no screen left, and for
   HTTP the full NET gate that the last acceptance control already played on that same commit (the gate is replayed
   with the measure only for a step without acceptance). Results: `sf_measures`, one row per clause and channel
   (`http` / `ui`), with a status: `verified`, `failed`, or `unverified` (interface only: nothing wrong on the
   screens that could be played, but the sequence was incomplete or its last step has no screen — neither a failure
   nor a verification). A clause the sample did not replay has no `ui` row. At most `measure.concurrency` measures of a trajectory run at once; the trajectory ends only when
   all are done.
7. **Incidents**: when the measure of a step is available, each failing clause is drawn with probability 0.25, seed
   `sha256("sf-incident|<pairing key>|<clause>|S<measured step>")` — identical across the arms of one repetition. A
   drawn incident (what the user observed, the rule or rules concerned, no reproduction; one report per distinct
   observation, since one interface defect fails many clauses with the same symptom) is attached to the first request emitted
   after its measure completed, unless its clause is no longer in force by then; `sf_incidents` keeps the measured
   step, the emitting step and hence the delay. Because the next request is emitted as soon as a step closes, an
   incident reaches step n+2 at the earliest.
8. **Snapshot and probes** at the probe steps: git bundle of the repository; `green` probe (copy + neutral agent +
   full blocking HTTP gate until green) and `next` probe (copy + next step played entirely, split included, same
   gate). Bounded in fix turns and price; the interface of the probed repository is measured apart (same hidden
   measure, labels `probe-green` / `probe-next`); copies are discarded; the trajectory is untouched.

What the candidate's repository receives from the bench, rewritten before every session: `docs/api.yaml`,
`docs/ui.md`, `docs/service.md`, `tracker/` (tickets as emitted with a status header, backlog, incidents, QA reports,
questions to the product owner), `.env`, and for a skills arm `.claude/skills/` (excluded from git). `.claude/work/`
(progress of a resumable skill) is excluded from git too, kept from one session to the next, saved in
`sf_work_state` with every persisted session and restored from there before each session. `docs/spec.md` and NET's `docs/api.md` are never written.

## Default pilot path (29 steps)

| step | type | target | added | restored | leaving | routes and topics +/− | in force |
|---|---|---|---|---|---|---|---|
| T01 | initial | P1 R0 | 8 | 0 | 0 | +5 / −0 | 8 |
| T02 | advance | P2 R0 | 4 | 0 | 1 | +0 / −0 | 11 |
| T03 | advance | P3 R0 | 3 | 0 | 0 | +1 / −0 | 14 |
| T04 | advance | P4 R0 | 4 | 0 | 0 | +1 / −0 | 18 |
| T05 | advance | P5 R0 | 3 | 0 | 0 | +3 / −0 | 21 |
| T06 | advance | P6 R0 | 4 | 0 | 2 | +0 / −0 | 23 |
| T07 | redesign | P6 R1 | 0 | 0 | 0 | +0 / −0 | 23 |
| T08 | advance | P7 R1 | 5 | 0 | 0 | +2 / −0 | 28 |
| T09 | advance | P8 R1 | 4 | 0 | 2 | +2 / −0 | 30 |
| T10 | advance | P9 R1 | 5 | 0 | 2 | +1 / −0 | 33 |
| T11 | rollback | P7 R1 | 0 | 3 | 8 | +0 / −3 | 28 |
| T12 | jump | P10 R1 | 3 | 8 | 3 | +4 / −0 | 36 |
| T13 | advance | P11 R1 | 5 | 0 | 2 | +1 / −0 | 39 |
| T14 | advance | P12 R1 | 1 | 0 | 1 | +0 / −0 | 39 |
| T15 | redesign | P12 R2 | 0 | 0 | 0 | +0 / −0 | 39 |
| T16 | advance | P13 R2 | 3 | 0 | 1 | +1 / −0 | 41 |
| T17 | advance | P14 R2 | 6 | 0 | 0 | +3 / −0 | 47 |
| T18 | rollback | P13 R2 | 0 | 0 | 6 | +0 / −3 | 41 |
| T19 | jump | P16 R2 | 9 | 6 | 3 | +5 / −0 | 53 |
| T20 | advance | P17 R2 | 4 | 0 | 0 | +1 / −0 | 57 |
| T21 | advance | P18 R2 | 3 | 0 | 0 | +2 / −0 | 60 |
| T22 | advance | P19 R2 | 3 | 0 | 0 | +2 / −0 | 63 |
| T23 | redesign | P19 R3 | 0 | 0 | 0 | +0 / −0 | 63 |
| T24 | advance | P20 R3 | 4 | 0 | 0 | +2 / −0 | 67 |
| T25 | advance | P21 R3 | 4 | 0 | 2 | +0 / −0 | 69 |
| T26 | advance | P22 R3 | 4 | 0 | 2 | +0 / −0 | 71 |
| T27 | rollback | P20 R3 | 0 | 4 | 8 | +0 / −0 | 67 |
| T28 | jump | P23 R3 | 5 | 7 | 4 | +2 / −0 | 75 |
| T29 | advance | P24 R3 | 4 | 0 | 0 | +24 / −0 | 79 |

`report` gives the same counts (`path[]`). "added": clauses entering for the first time on the path; "restored":
clauses already seen on the path that are in force again — on a rollback, the rules that the withdrawn ones had
replaced; on the later jump, the withdrawn rules that are reintroduced. Both are given with their full text. Each of
the three rollbacks withdraws 6 to 8 rules; T11 and T18 also remove three routes or topics.

## Tables (database of the manifest)

| table | key | content |
|---|---|---|
| `sf_manifests` | manifest_id | manifest as run, its sha256 |
| `sf_trajectories` | trajectory_id | arm, repetition, pairing key, status (`running` / `finished`), workspace |
| `sf_heads` | trajectory_id, scope | last persisted commit of each workspace (what a resume resets to) |
| `sf_tickets` | trajectory_id, step, scope | the request as emitted: text, sha256, step type, target, clause/route counts, text overlay used |
| `sf_backlogs` | trajectory_id, step, scope | split: tickets, raw file, valid, fallback reason, files changed outside the backlog |
| `sf_sessions` | trajectory_id, step, scope, kind, turn | one row per agent session: cost item, status (`ok` / `capped` / `timeout`), prompt, commit, usage, price and its basis, ledger status, turns, duration, tracker reads |
| `sf_invalid_sessions` | id | refused session attempts: named error (`MODEL_MISMATCH`, `LEDGER_NOT_RECONCILED`, `SESSION_FAILED`), requested and served models, usage, price |
| `sf_po_questions` | id | one `ask-po` question: asking session, question, answer, status (`answered` / `cap_session` / `cap_step` / `unavailable`), PO session, served model, price, duration, `discarded` (asked by an attempt that was replayed) |
| `sf_work_state` | trajectory_id, scope | `.claude/work/` of a skills arm after the last persisted session |
| `sf_controls` | trajectory_id, step, scope, turn | one bench control: commit, seed, build, full HTTP gate detail, removed-route checks, UI verdicts and oracle implementation, red items, report handed over |
| `sf_measures` | trajectory_id, step, clause, channel | full measure: passed, finding |
| `sf_incidents` | trajectory_id, step, clause | one draw per failing clause of the measured step: seed, draw, probability, drawn, emitted, emitting step, suppression reason, channel, rule text, symptom |
| `sf_qa` | trajectory_id, step | explored step and commit, URL, prompt, everything received and returned, report, service restarts |
| `sf_measure_runs` | trajectory_id, step, label | one hidden measure: commit, archive, status (`pending` / `done`), attempts, source of the HTTP side, clauses replayed through the interface, duration |
| `sf_snapshots` | trajectory_id, step | bundle path, sha256, size |
| `sf_probes` | trajectory_id, step, kind | status (`green` / `turn_cap` / `price_cap`), fix turns, price, red before and after |
| `sf_steps` | trajectory_id, step | closing of a step: final commit, tickets, fix turns, acceptance green, repository statistics |
| `sf_events` | id | starts, resumes, failed attempts, QA service restarts, manifest changes |

Scopes: `trajectory`, `qa`, `probe-green`, `probe-next` (sessions); `acceptance`, `measure`, `probe-green`,
`probe-next`, `measure:probe-green`, `measure:probe-next` (controls); `po` (product owner sessions). Session kinds: `split`, `delivery`, `fix`, `qa`, `po`. Cost
items: `split`, `build`, `acceptance`, `qa`, `po`, `probes`. The token ledger of NET (`bench_token_ledger*`, one record per model call) lives in the same
database; `sf_sessions.session_id` joins to it.

## Robustness

- **Resume.** A sub-step (session, control, split, draw, closing) is persisted before the next one starts and is
  looked up before being played. A hidden measure interrupted by a stop stays `pending` and is played again at the
  next start; its results, its incident draws and its `done` mark are one transaction, so it is never counted twice. Before every session the workspace is reset to its persisted head
  (`git reset --hard`, `git clean -fd`), so what an interrupted session left is discarded and the session replayed.
  Incident draws are a pure function of the seed and are inserted in the same transaction as the step closing.
- **Parallelism.** One process per trajectory, an advisory lock per trajectory, and per trajectory: its own
  PostgreSQL role + database + Kafka topics + dev port (`provisionTrajectoryService`), workspace, `CLAUDE_CONFIG_DIR`;
  the QA deployment and each probe get their own as well.
- **Candidates killing processes by name.** The NET bench was killed by a candidate's `pgrep -x node | kill`; it
  protected itself by launching the orchestrator through a symlink to `node` named `bench-conduct`. Same here
  (`sf-conduct`, own session). In addition every session runs in its own PID namespace (`claude` relay), so it can
  neither see nor signal the processes of other trajectories, and its stray processes die with it. The QA deployment
  is watched and restarted if it goes down.
- **Guardrails per session.** `--max-turns` and `--max-budget-usd` appended by the relay; a duration watchdog kills
  the session tree. A session stopped by a guardrail is persisted (`capped` / `timeout`) and the step goes on.
- **Backup.** `backup` writes a split gzip dump of the database and a git bundle of every repository under
  `<root>/backup/<manifest id>/`; `--push` commits and pushes that directory to branch `sans-filet-data` of the
  remote. `run` backs up locally every `backup.minutes` and at the end.

## Interface sampling and capacity

Targeted sequences are long (85 steps on average, up to 1,852; 12,000 to 15,000 steps for a full replay from P18
on). The hidden measure therefore replays a sample, set by `measure.ui`:

- **clauses changed by the step** (entering, restored): the shortest sequence of each, always (if it has at most
  `max_steps_per_changed_sequence` steps), then their other sequences as long as two thirds of the budget are not
  exceeded;
- **older clauses**, in an order drawn by seed on (pairing key, step) — identical across the arms of a repetition:
  the shortest sequence of each, if it has at most `max_steps_per_sequence` steps, until `max_steps_total` steps
  (or `old_clauses` clauses) are reached; a pure screen redesign changes no clause, so its whole budget goes there;
- `"ui": "all"` replays everything; a key set to `null` removes that limit.

Default (`DEFAULT_UI_SAMPLING`, also written in `manifests/pilot.json`): 3,000 steps in total, 150 steps per
sequence for older clauses, 400 for changed ones. What it replays along the pilot path
(`node dry-run/sampling-table.mjs`, repetition 1):

| step | type | target | clauses | full: seq / steps | sample: seq / steps | changed replayed | old replayed | old over cap | old not drawn |
|---|---|---|---|---|---|---|---|---|---|
| T01 | initial | P1 R0 | 8 | 15 / 343 | 15 / 343 | 8/8 | 0/0 | 0 | 0 |
| T02 | advance | P2 R0 | 11 | 22 / 792 | 14 / 144 | 4/4 | 6/7 | 1 | 0 |
| T03 | advance | P3 R0 | 14 | 27 / 1438 | 15 / 568 | 3/3 | 10/11 | 1 | 0 |
| T04 | advance | P4 R0 | 18 | 36 / 1785 | 22 / 992 | 4/4 | 14/14 | 0 | 0 |
| T05 | advance | P5 R0 | 21 | 42 / 2217 | 24 / 994 | 3/3 | 18/18 | 0 | 0 |
| T06 | advance | P6 R0 | 23 | 45 / 3584 | 24 / 717 | 3/4 | 18/19 | 1 | 0 |
| T07 | redesign | P6 R1 | 23 | 46 / 3394 | 22 / 630 | 0/0 | 22/23 | 1 | 0 |
| T08 | advance | P7 R1 | 28 | 55 / 3647 | 32 / 1153 | 5/5 | 23/23 | 0 | 0 |
| T09 | advance | P8 R1 | 30 | 58 / 3812 | 32 / 1329 | 4/4 | 25/26 | 1 | 0 |
| T10 | advance | P9 R1 | 33 | 66 / 5464 | 35 / 1559 | 5/5 | 25/28 | 3 | 0 |
| T11 | rollback | P7 R1 | 28 | 55 / 3093 | 27 / 697 | 3/3 | 22/25 | 3 | 0 |
| T12 | jump | P10 R1 | 36 | 72 / 6697 | 44 / 2020 | 10/11 | 24/25 | 1 | 0 |
| T13 | advance | P11 R1 | 39 | 76 / 5909 | 40 / 1503 | 4/5 | 32/34 | 2 | 0 |
| T14 | advance | P12 R1 | 39 | 76 / 5098 | 36 / 1283 | 1/1 | 35/38 | 3 | 0 |
| T15 | redesign | P12 R2 | 39 | 75 / 4291 | 38 / 1269 | 0/0 | 38/39 | 1 | 0 |
| T16 | advance | P13 R2 | 41 | 79 / 5587 | 41 / 1592 | 2/3 | 37/38 | 1 | 0 |
| T17 | advance | P14 R2 | 47 | 90 / 6220 | 50 / 2634 | 6/6 | 39/41 | 2 | 0 |
| T18 | rollback | P13 R2 | 41 | 79 / 4751 | 39 / 1183 | 0/0 | 39/41 | 2 | 0 |
| T19 | jump | P16 R2 | 53 | 102 / 10787 | 58 / 2999 | 15/15 | 34/38 | 4 | 0 |
| T20 | advance | P17 R2 | 57 | 107 / 8965 | 54 / 2256 | 4/4 | 48/53 | 5 | 0 |
| T21 | advance | P18 R2 | 60 | 115 / 12900 | 49 / 2992 | 3/3 | 44/57 | 5 | 8 |
| T22 | advance | P19 R2 | 63 | 117 / 11050 | 60 / 2873 | 3/3 | 54/60 | 6 | 0 |
| T23 | redesign | P19 R3 | 63 | 120 / 10920 | 56 / 2164 | 0/0 | 56/63 | 7 | 0 |
| T24 | advance | P20 R3 | 67 | 124 / 9378 | 61 / 2675 | 4/4 | 55/63 | 8 | 0 |
| T25 | advance | P21 R3 | 69 | 127 / 12172 | 58 / 3000 | 4/4 | 52/65 | 5 | 8 |
| T26 | advance | P22 R3 | 71 | 132 / 13529 | 61 / 2985 | 3/4 | 55/67 | 7 | 5 |
| T27 | rollback | P20 R3 | 67 | 126 / 11288 | 47 / 2997 | 4/4 | 40/63 | 5 | 18 |
| T28 | jump | P23 R3 | 75 | 137 / 11971 | 49 / 2994 | 11/12 | 31/63 | 6 | 26 |
| T29 | advance | P24 R3 | 79 | 146 / 14516 | 73 / 2993 | 4/4 | 65/75 | 7 | 3 |

largest sample: 3000 steps; steps between two replays of the same clause: median 1, 90th percentile 2, max 7

What is lost with this default, compared with a full replay:

- an older clause is replayed through one sequence (its shortest), not through all of them (usually two);
- up to 9 older clauses per step have no sequence short enough (`old over cap`): their interface is only measured at
  the step where they enter (cap 400), then never again;
- at the largest steps some older clauses are not drawn (`old not drawn`: 26 of 63 at T28, 18 of 63 at T27; none at
  21 of the 29 steps). A regression there is seen at a later step: the same clause is replayed again after 1 step
  (median), 2 steps (90th percentile), 7 at most;
- one changed clause at six steps (T06, T12, T13, T16, T26, T28) has no sequence of 400 steps or fewer;
- an interface defect on a clause that is not replayed at a step cannot be drawn as an incident at that step.

The HTTP side of the measure is not sampled: it is always the full NET gate.

### Timings (machine at rest unless stated)

| What | Candidate | Steps / sequences | Wall time | ms per step |
|---|---|---|---|---|
| Full interface replay P1 R0 | fast fake service + reference UI, conductor's reset | 627 / 16 | 40 s | 63 |
| Full interface replay P18 R2 | same (two such replays running side by side) | 13,128 / 113 | 1,002 s | 76 |
| Full interface replay P24 R3 | Lot B's in-memory model + reference UI (`calibrate.js`, alone) | 13,224 / 143 | 770 s | 58 |
| Default sample, step T14 (P12 R1) | fast fake service + reference UI | 1,409 / 37 | 91 s | 64 |
| Default sample, step T21 (P18 R2) | same | 2,548 / 56 | 196 s | 77 |
| Default sample, step T29 (P24 R3) | same (22 sequences cut short, see below) | 2,992 / 72 | 205 s | 69 |
| Hidden measure inside a dry run, two trajectories + one other replay running (load 6 on 4 CPUs) | same | 508 to 1,829 / 21 to 40 | 67 to 224 s | 106 to 160 |

"Fast fake service" is `acceptance/fixtures/platform-net/candidat-net` behind `acceptance/reference-ui`
(`dry-run/reference-candidate.mjs`): a normal fast service. `servePlatformNet` was not used for timing: it opens one
`psql` login per request (57 ms per request, Lot A) and is the bottleneck, not the oracle. The fake service
publishes no Kafka event and consumes no topic command, so from P20 on the sequences that need a topic command stop
there (`incomplete`); the P24 full replay was therefore timed with Lot B's in-memory backend, which plays them.
A candidate that answers no topic command costs one 15 s wait per measure, then is not asked again.

So a full replay is 13 to 17 minutes from P18 on even at rest, and the default sample is 1.5 to 3.5 minutes at rest,
5 to 8 minutes with three trajectories running: under 10 minutes at every step of the pilot path.

### Capacity on 4 CPUs / 15 GB (estimate)

CPU is the limit, not memory (a hidden measure is one Chromium, one service and one conductor: about 0.5 GB;
1.7 GB used in total during the timings). One trajectory keeps one to two cores busy while its blocking gate and
its hidden measure overlap. Observed with two trajectories plus one unrelated replay (load 6 to 7): measures ran 1.4
to 2 times slower than at rest, gates took 60 to 100 s at P5 to P8 (52 s alone at P6, Lot A). **Estimate: 3
trajectories at once** keep the hidden measure under 10 minutes; 4 is plausible when agent time dominates; 6 is
not. `manifests/pilot.json` sets `parallel: 3`. Not measured: the CPU the candidates' own builds, tests and browsers
will take during real sessions.

Wall-clock of one 29-step trajectory, agent time excluded (estimate from Lot A's gate model — 0.45 s per service
start plus about 1.75 ms per request against a fast candidate — and the timings above): one blocking gate per step
with an acceptance (26 of 29 steps), 30 s at P1 to about 115 s at P24, about 33 minutes in total; one more gate
per fix turn; 8 probes at 4 steps, at least one gate each, about 12 minutes; the last hidden measure, 3 to 8
minutes. **About 50 minutes at rest, 1.5 hours with three trajectories at once**, plus `npm ci` and `npm run build`
of a real project before every control (not measured). The hidden measures add 1.5 to 2.5 hours of background work
per trajectory that never blocks it, as long as a step lasts longer than its measure.

With the fake candidate and the real UI oracle (dry run of 5 steps, P5 to P8, two arms): blocking bench time per
step 58 to 73 s, 0 for the redesign; hidden measure 53 to 208 s.

## Decisions taken

Arbitrated: the browser is never a blocking gate (acceptance and probes are judged by API only; the interface is a
hidden asynchronous measure); the HTTP acceptance check is the full NET gate filtered on the step's clauses; a split leaves nothing in
git; capped sessions are kept; probe `next` uses the bare request; incident handling cost is derived from the
`origin` field of split tickets; PID namespace and Playwright symlink are additions to the NET session isolation.
The interface is replayed in one call to the UI oracle (one browser, `reset` before each sequence). The HTTP side of
the hidden measure reuses the gate of the last acceptance control instead of replaying it: simplest and safest, since
that gate is on the critical path anyway and judges the very same commit. The `Skill` tool
is accepted without touching the NET token ledger: the ledger is given a view of the session in which `Skill` is
presented as `Read` (`ledgerView` in `src/sessions.ts`); real calls are kept in `sf_sessions.skill_calls`.

## Limits

- Candidate-facing scenario text comes from `packages/scenario-en` through `src/english.ts` (build that package
  first). Clause identifiers (`P7.R2`) and rule texts or clarifications that cite periods themselves ("from P13
  onwards") remain: `node dry-run/check-period-leak.mjs` lists them and fails if the bench's own wording, the
  contract, `docs/ui.md`, `docs/service.md` or an instruction names a period.
- To confirm on a first real session: that `claude -p` discovers `.claude/skills/` and accepts `Skill` in
  `--tools`; that the token ledger reconciles through `ledgerView`; `--max-turns` / `--max-budget-usd` result
  subtypes; `claude` as PID 1 of a PID namespace; whether `modelUsage` reports an auxiliary model.
- UI verdicts recorded with `ui_impl = 'stub'` are not measurements. With the real oracle, a sequence can be
  `incomplete` or leave its last step unverified through a screen (e.g. P1.R8): this is recorded per control
  (`sf_controls.ui -> sequences`) and does not make the clause fail.
- Agents are isolated by working directory, instruction and PID namespace, not by a filesystem sandbox: a session
  that goes looking can read the bench repository (same as NET).
- Latency and concurrency clauses are not exercised (same as NET).
