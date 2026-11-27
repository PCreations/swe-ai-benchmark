---
name: coding-acceptance-tests
description: >
  The operational workflow for building or extending a four-layer acceptance test suite (Test
  Case → DSL → Protocol Driver → System Under Test) in TypeScript: one shared DSL over a driver
  contract that each channel implements. Runs as a gated, resumable
  workflow: ordered steps, an explicit checklist, and an Evaluate gate after each step. The
  design rationale lives in `acceptance-testing`. AUTOMATICALLY INVOKE when asked to build,
  scaffold, or extend such a suite, write or extend a test DSL or its protocol drivers — add a
  new scenario, a new DSL verb, or propagate new verbs across the drivers — run one test across
  channels, add DSL defaults or isolation/aliasing/concluding-event infrastructure, or
  resume an interrupted or half-finished acceptance-suite build, including bare "continue where
  we left off" or "pick up where we stopped" phrasing when an acceptance suite was the work in
  progress. This is implementing the suite, not reasoning about its design (`acceptance-testing`).
allowed-tools: Bash(pnpm nx test *), Bash(pnpm nx lint *), Bash(jq *), Bash(mkdir -p *), Bash(mktemp), Bash(mv *)
---

# Building an acceptance test suite (four-layer, TypeScript)

This skill is the **how** — a resumable, gated workflow that builds or extends a four-layer
acceptance suite (**Test Case → DSL → Protocol Driver → System Under Test**) in TypeScript: the
test cases and the DSL are written once and shared, and each channel (in-process, API,
infrastructure, UI) contributes only a protocol driver.

The **why** — why four layers, what/how separation, DAMP, the three isolation levels, async via
concluding events — lives in [`acceptance-testing`](../acceptance-testing/SKILL.md); read it
first if any design choice below is unclear. This skill never restates that reasoning. It also
delegates:

- the per-test loop (RED → GREEN → REFACTOR, Arrange-Act-Assert, coverage gates) to
  [`tdd-workflow`](../tdd-workflow/SKILL.md);
- where backend tests live and the hand-written in-memory adapters a bounded context's in-process
  driver reuses to [`coding-backend`](../coding-backend/SKILL.md);
- rendering a front-end app's pages in a test to [`coding-web`](../coding-web/SKILL.md) and
  [`coding-react`](../coding-react/SKILL.md);
- ports & adapters reasoning to [`hexagonal-architecture`](../hexagonal-architecture/SKILL.md);
- language rules (no `any`, `type` over `interface`, naming) to
  [`coding-typescript`](../coding-typescript/SKILL.md).

## How this workflow runs

This is a **stateful, resumable** workflow. Hold to the mechanics or resumption breaks:

1. **Copy the checklist below into your response** and check items off as you go — it is the
   visible task list.
2. After each step, run its **Evaluate** gate. **Advance only if the gate passes**; otherwise fix
   and re-evaluate the same step. Never skip ahead on a failing gate. If a gate cannot pass because
   a precondition this workflow does not own is missing — most often the target bounded context has
   no `Result`-returning use cases or hand-written in-memory adapters for the in-process driver to
   reuse (step 3), or an asserted prior artifact (DSL, in-process driver) does not exist — **do not
   fabricate the missing piece to force it green**. Record the step `blocked`, surface the missing
   precondition, and stop (see "Record a blocked step" in
   [`references/workflow-state.md`](references/workflow-state.md)).
3. **When an Evaluate gate passes, persist progress** to the skill working file `acceptance-tests.json` —
   the current `step`, its status, the `artifacts` touched, and a `stepMemories` note capturing
   what was decided and built — so a resumed session can recap. The schema and the read/persist
   mechanic are in [`references/workflow-state.md`](references/workflow-state.md). These writes are
   bookkeeping for resumability, not the workflow's purpose: keep them terse and write them inline —
   a single small JSON patch does not warrant a subagent.
4. **On every invocation, read the state file FIRST** (step 0). If a run is in progress, recap
   from `stepMemories` and resume at the recorded step; otherwise initialize a new run.
5. A step whose artifact already exists for the target (e.g. the DSL or factory is already there)
   is checked off as **"already present"** with a one-line note — not rebuilt.

## Checklist

```
Acceptance suite build progress (target: <area>, channels: <in-process[, api, infra, ui]>):
- [ ] 0. Resume or initialize — read state; recap or set mode/target/channels; consult acceptance-testing
- [ ] 1. Write the executable specification — domain language only, no transport detail
- [ ] 2. Define / extend the DSL — XDsl verbs, the XDriver contract, createXDsl (defaults, aliasing)
- [ ] 3. Implement the in-process driver — in-memory adapters (context) or rendered app (front); atomic steps; GREEN
- [ ] 4. Wire the runner binding — one context per scenario; a context's driver factory selects its channel
- [ ] 5. Implement each further channel's driver (api, infra, ui — if in scope) — zero test changes
- [ ] 6. Add defaults + isolation + async support — DSL defaults, aliasing, stubbed externals, polled waits
- [ ] 7. Final evaluation — run all channels; DAMP + layering review; coverage via tdd-workflow
- [ ] 8. Report + close the run — summarize artifacts per layer; mark the run complete
```

## Step detail

Each step carries its action and the **Evaluate** gate that must hold before moving on. Persist
state after every passing gate (see [How this workflow runs](#how-this-workflow-runs)).

- **0 — Resume or initialize.** Read the skill working file `acceptance-tests.json`. If a run is in
  progress, recap from `stepMemories` and jump to the recorded step. Otherwise initialize: pick
  the **mode** (bootstrap a new suite · add a scenario · add a channel), the **target** (the
  bounded context / area), and the **channels in scope** (always in-process; api, infra or ui when requested).
  Then, when the target is a bounded context, **survey its substrate**: confirm it exists in the
  [`coding-backend`](../coding-backend/SKILL.md) shape the in-process driver depends on —
  `Result`-returning use cases/queries and hand-written in-memory adapters. A front-end app has no
  such substrate to survey: its in-process driver renders the app's pages with the API stubbed at
  the app's client boundary. A context that is
  absent, or present but non-conformant (throw-based, mocking-framework-tested, not under the per-BC
  layout), does **not** satisfy it: the spec and DSL (steps 1–2) can still be built, but the step-3
  gate will block until the context is scaffolded or migrated per `coding-backend`. Note this now so
  the block is expected, not a surprise. Skim
  [`acceptance-testing`](../acceptance-testing/SKILL.md) so the four-layer split is fresh.
  **Evaluate:** state file is read or created; mode, target, and channels are recorded; a bounded
  context's substrate is surveyed and its conformance (or the gap) is noted.

- **1 — Write the executable specification.** Express the scenario as **runner-agnostic scenario
  data** in the shared `libs/acceptance-test-suite` lib — **domain language only**, calling DSL
  verbs that may not exist yet. No URLs, payloads, selectors, mocks, `sleep`, **or test runner**
  (`vitest`/`@playwright/test`) — how it runs is the app's concern (see
  [`references/dsl-and-drivers.md`](references/dsl-and-drivers.md)). Keep it DAMP — the scenario
  steps stay visible in the `run(dsl)` body, marked with `// given` / `// when` / `// then`
  comments for readability. A scenario asserts **one outcome**: one `// when`, and one
  `// then` whose `expect…` calls all confirm that outcome — one verb may repeat over the
  entities the outcome concerns, never check a second behaviour. A further data variant of a rule the suite
  already exemplifies is not a new scenario — it goes to the lower-level tests of the bounded
  context owning the rule (layer per
  [`designing-test-cases`](../designing-test-cases/references/layer-routing.md), altitude per
  [`tdd-workflow`](../tdd-workflow/SKILL.md)). An existing scenario is retired in favour of such
  a test only once that test covers the same rule and is green. **Evaluate:** the scenario reads as business
  intent and asserts one outcome; it is not a data variant of an existing scenario; it
  imports nothing from the driver/transport layers and no test runner, and references only DSL
  verbs; it contains zero transport/selector/timing detail; it currently fails _or does not yet
  compile_ because the DSL verbs and driver are unwritten — not because of a malformed fixture or
  harness error. RED is formally confirmed at step 3 once the verbs exist (RED→GREEN per
  [`tdd-workflow`](../tdd-workflow/SKILL.md)).

- **2 — Define / extend the DSL.** In the DSL of the domain area that owns each verb, add it to
  `XDsl`, to the `XDriver` contract at the same level of abstraction (every defaulted field
  required, every identity already aliased), and to `createXDsl(driver, context)`, which fills the
  defaults, aliases the identities through the scenario's `DslContext` and relays to the driver
  step of the same name — recipe in [`references/dsl-and-drivers.md`](references/dsl-and-drivers.md).
  **Every verb takes a single named-object parameter** (`{ name }`, `{ name, reason }`), never
  positional args. A verb another area already owns is borrowed from that owner's factory, never
  redeclared; a second variant of the same outcome is a parameter of the existing verb, not a
  sibling verb. **Evaluate:** every verb the test calls exists on `XDsl`, on `XDriver` and in
  `createXDsl`, and takes exactly one object parameter; each verb is declared by one `XDsl` only
  (its twin on that DSL's `XDriver` contract aside), and every other DSL obtains it through `&` /
  `Pick` and the owner's factory (spread whole or lent verb by verb); the factory holds no
  assertion and no branching on an outcome; the DSL file imports nothing from a transport, test
  runner or DOM package — judge its import lines, not its prose, where domain words such as a
  capture _request_ are fine.

- **3 — Implement the in-process driver.** For a bounded context, implement `XDriver` against
  in-process use cases/queries, reusing the hand-written in-memory adapters from
  [`coding-backend`](../coding-backend/SKILL.md) (assert on `Result`, no mocking framework). For a
  front-end app, implement it by rendering the app's pages with the API stubbed at the app's
  client boundary, each step waiting for the rendered state it concludes on by a poll with a
  timeout. All wiring lives in the driver, except a substitution the runner only accepts at the
  test-file level: an app binding then declares the substitution of its API client module, and
  the driver still programs and reads the stub. Each step passes or fails by itself: an `expect…` step asserts with
  a failure message in the scenario's words, and a failure no scenario names fails the step
  instead of being swallowed. **Evaluate:** the driver implements the full `XDriver` contract; it
  holds no default and aliases nothing; no transport detail leaks above it; the step-1 test
  reaches **GREEN** through this driver
  (GREEN validated per [`tdd-workflow`](../tdd-workflow/SKILL.md)). **If the target bounded context has no
  hand-written in-memory adapters / `Result` use cases to reuse** (the substrate gap noted at step
  0), this gate cannot pass: do **not** fabricate ad-hoc adapters or reach for a mocking framework
  to force GREEN. Record the step `blocked` and direct scaffolding or migrating the context per
  `coding-backend` first — that work is owned there, not here.

- **4 — Wire the runner binding.** In the consuming project (a bounded context's tests layer for
  its in-process, API and infrastructure channels; the front-end app for its in-process channel;
  the app's e2e project for the UI channel), add a **runner binding** that loops the shared
  scenarios and, for each one, builds the DSL with `createXDsl(driver, context)` — a fresh driver
  and a fresh scenario context per scenario — on that project's runner. Where the driver comes
  from depends on how many channels the project serves: a bounded context's tests layer, which can
  serve several, gets it from its **driver factory**, which names its channels and reads the
  active one from config/env (a channel needing the integration runner's stores is built by its
  integration harness instead); a front-end app or an e2e project serves a single channel
  and constructs its driver directly in the binding. A channel writing to a shared, persistent
  system passes its own unique scope to the scenario context instead of aliasing in its driver —
  templates in
  [`references/dsl-and-drivers.md`](references/dsl-and-drivers.md). The **run's human language** is
  resolved from the consumer's config/env (with a default), so one case runs in any language
  unchanged; a driver that must drive or observe displayed text localizes through the system's
  single source of truth for that language, never a private map (see the same reference). A
  designed-case traceability tag goes on the binding's test title, never into the shared scenario
  name — every layer replaying the scenario reuses that string, so a tag welded into it follows the
  scenario, not the case (form owned by
  [`designing-test-cases`](../designing-test-cases/references/format.md) §0).
  **Evaluate:** selecting a channel
  runs the **same** shared scenarios unchanged; every scenario a binding leaves out has a reason
  inherent to the channel, or is a further variant of a rule the channel already plays through a
  representative example, stated at the binding or reported as a coverage gap, and none is left
  out because it fails there; every scenario gets its own context; a bounded context's drivers
  are built by its driver factory (a binding pinned to one channel names it through the factory)
  or, for a channel needing the integration runner's stores, by its integration harness; a
  single-channel consumer's binding builds its driver directly; the runner is named only in the
  binding — never a channel nor a runner in a scenario; if a
  driver localizes, the configured language drives it and no scenario carries a localized string; no scenario name carries a traceability tag.

- **5 — Implement each further channel's driver** _(skip with a logged note only if the run's
  `channels` hold in-process alone)_. Implement the same `XDriver` contract at each channel's
  boundary: the API (tRPC caller / HTTP), the infrastructure (the context against its real
  stores and brokers), or the UI (the rendered app through page objects, per
  [UI channels and the run's language](references/dsl-and-drivers.md#ui-channels-and-the-runs-language)).
  **Evaluate:** the identical step-1 test passes through each driver with **zero** changes to the
  test case; each driver owns all of its channel's mechanics.

- **6 — Add defaults + isolation + async support** _(per capability — add only what the scenario
  needs)_. As the scenario requires: **defaults** in the owning DSL for every value the scenario
  does not care about; **functional and temporal isolation** through the scenario's `DslContext`
  (the DSL aliases each identity the scenario names, at the action and in the expectation);
  **system-level isolation** (a bounded context's in-process channel gets it from the in-memory
  adapters, a front-end app's from its stubbed API; a channel
  that hits real externals stubs them in its driver, never via hooks in the test); for an async
  outcome, a driver step that **polls the concluding event with a timeout**; for time-dependent
  behaviour, a clock the driver sets through a DSL verb. Templates in
  [`references/data-and-isolation.md`](references/data-and-isolation.md).
  **Evaluate:** (a) every identity the scenario names reaches the driver aliased by the DSL, so
  against a **persistent-store** channel two back-to-back runs produce no data collisions — the
  in-process channel rebuilds its store each run, so this check only bites against a real store;
  (b) the test case states only what its name is about, every other value being a DSL default;
  (c) there are no `sleep` calls, and any async step polls in the driver and fails naming what did
  not happen; (d) if the scenario exercises a real external, it is stubbed and the stub is driven
  through the driver — no stub hooks appear in the test case; (e) if the scenario is
  time-dependent, time is injected as the application's clock port and set through a DSL verb,
  never by really waiting. Clauses (d) and (e) are conditional — when the scenario does not need
  one, record it as N/A rather than skipping silently.

- **7 — Final evaluation.** Run the suite across every configured channel; review the test case
  for DAMP (intent visible, mechanics hidden) and for layering. Delegate the coverage gate and
  RED→GREEN→REFACTOR discipline to [`tdd-workflow`](../tdd-workflow/SKILL.md) — run it against the
  bounded-context packages under test (the target context's application/infrastructure), not the
  `libs/acceptance-test-suite` lib or the execution project (the BC's `tests` layer / front-end app)
  that merely host the suite. **Evaluate:** all channels green; the layering check
  holds on each point — (a) no transport/selector type appears above a driver, (b) assertions live
  in the driver steps and the DSL factory holds none, (c) no test case imports a driver directly,
  (d) defaults and aliasing live in the DSL and no driver repeats them, (e) no driver hard-codes a
  map of domain identifiers to localized display text — such text is resolved from the system's
  single source of truth for the configured language; and the test reads as domain language.

- **8 — Report + close the run.** Summarize the artifacts created per layer (test case, DSL,
  drivers, the factory where the consumer has one, binding, isolation support) and mark the run **complete** in the state file so
  the next invocation starts clean. **Evaluate:** every channel listed in the run's `channels` has
  a built driver artifact (a channel skipped at step 5 is reported as outstanding, not silently
  complete); the summary lists each layer's artifact; the state file is marked complete.

## Resources

| Topic                                            | File                                                                   |
| ------------------------------------------------ | ---------------------------------------------------------------------- |
| State schema, persist & resume protocol          | [`references/workflow-state.md`](references/workflow-state.md)         |
| DSL recipe, drivers, factory, bindings, layout   | [`references/dsl-and-drivers.md`](references/dsl-and-drivers.md)       |
| Defaults, aliasing, concluding events, the clock | [`references/data-and-isolation.md`](references/data-and-isolation.md) |
