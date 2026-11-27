---
name: acceptance-testing
description: >
  The design concepts behind a maintainable acceptance test suite: the four-layer model
  (Test Case → DSL → Protocol Driver → System Under Test), separating what is asserted from
  how it is driven, DAMP-over-DRY test cases, channel-agnostic tests via swappable protocol
  drivers, the three isolation levels (system / functional / temporal) with data aliasing,
  waiting on concluding events instead of sleeps, and the pattern lineage (Screenplay, Test
  Data Builders, Four-Phase Test, Specification by Example). The design reasoning and "why";
  the concrete TypeScript how-to lives in `coding-acceptance-tests`. AUTOMATICALLY INVOKE when
  designing or structuring an acceptance / end-to-end test suite, a test DSL or
  domain-language test API, protocol / test drivers, running one test across channels (API vs
  UI), test isolation or flaky-test design, readable-vs-DRY test structure, or deciding what
  belongs in a test case versus the test infrastructure — acceptance-test design reasoning,
  not writing one concrete test.
---

# Acceptance testing

An acceptance test asserts behaviour from the perspective of a **user of the system**, in the
**language of the domain**. Its value collapses the moment it is coupled to _how_ the system is
driven — a renamed button or a changed endpoint should never break a test about _what_ the
system does.

This skill is the **why** — the design model that keeps a large acceptance suite readable,
stable, and able to run the same test against more than one channel. The concrete TypeScript
**how** (the DSL and its driver contract, the protocol drivers, defaults and aliasing, polled
waits, folder layout) lives in the companion
[`coding-acceptance-tests`](../coding-acceptance-tests/SKILL.md) skill. The
per-test loop (RED → GREEN → REFACTOR, Arrange-Act-Assert, coverage) belongs to
[`tdd-workflow`](../tdd-workflow/SKILL.md); the ports & adapters reasoning that underpins
swappable drivers lives in [`hexagonal-architecture`](../hexagonal-architecture/SKILL.md).

## The four-layer model

Structure the suite into four layers, top to bottom, where **each layer talks only to the one
directly below it**:

1. **Test Case (Executable Specification)** — business intent in domain language, from a user's
   perspective. Contains no I/O, no transport detail, no selectors, no waits.
2. **DSL** — the stable vocabulary the test author calls, written once. It expresses _what_ the
   system should do and hides _how_: it fills every value the test does not state with a default
   and aliases every identity the test names, then calls the driver — bookkeeping only, never an
   assertion or a wait.
3. **Protocol Driver** — implements a driver contract at the **same level of abstraction** as the
   DSL, translating each step into real interactions with **one channel** of the system
   (in-process, HTTP/API, UI). All transport-specific knowledge is concentrated here,
   with the stubs, the waits and the assertions: each step passes or fails by itself, in the
   scenario's words.
4. **System Under Test (SUT)** — exercised at its real external boundary.

The payoff: a **behaviour** change touches the test cases; an **implementation or transport**
change touches only a driver. That is what lets thousands of tests stay stable.

## Separate the "what" from the "how"

This is the load-bearing rule. Test cases assert **what**; drivers own **how**. Whenever a test
reads like it is manipulating the transport — building a payload, knowing a URL, finding an
element, sleeping for a result — that logic belongs **down in the driver**. Keeping the boundary
clean is what makes the suite insensitive to UI/transport churn.

A corollary covers **human language**. A test case carries only the domain's own stable
identifiers — canonical codes, keys, stable tags — never a localized display string. The language a
run happens to use is a "how": it is selected by **configuration** (like the channel) and owned by
the driver, so the one case runs unchanged in any language. When a channel can only be driven or
observed through displayed text, the driver resolves that text from the **system's own single
source of truth** for the configured language — never from a copy it maintains itself.

## DAMP, not (only) DRY

Test code is verified by **human reading**, not by other tests, so readability beats reuse.
Over-DRY indirection forces a reader to chase values through helpers to reconstruct what a test
actually does — the one cost test code cannot afford.

The decision rule: apply **DAMP** (descriptive, meaningful, readable) to the **what-to's** — the
scenario steps, kept visible in the test — and **DRY** to the **how-to's** — the mechanics,
extracted into the DSL and the drivers. Reframe DRY as being about duplicated **domain
knowledge**, not duplicated lines of code: repeating literal setup across independent tests is
fine; **shared mutable state between tests is the real DRY violation** to avoid. DAMP and DRY are
complementary, not opposites — see [`references/lineage.md`](references/lineage.md) for the
contested acronym and the precise framing.

## One outcome per scenario

A scenario asserts **one outcome**: a Given that sets the stage, one When, one Then — a handful
of lines whose title says exactly what they prove. Be sceptical of a long scenario: one that
chains actions and checks several results fails without saying which behaviour broke, and its
title can no longer name what it is about. Split it into one scenario per outcome.

**Combinatorial variants** — the same rule exercised over many inputs or states — do not belong
at this level: every row pays the cost of the slowest channel and buries the specification under
data. The acceptance suite keeps **one representative example per rule**; the exhaustive matrix
lives in the lower-level tests of the bounded context that owns the rule, where it is cheap.
Moving a variant down is a transfer of coverage, never a deletion; the gate that decides when an
acceptance scenario may go belongs to
[`coding-acceptance-tests`](../coding-acceptance-tests/SKILL.md). Which layer carries a requirement's weight is decided at test design
([`designing-test-cases`](../designing-test-cases/SKILL.md)); how low the test goes is
[`tdd-workflow`](../tdd-workflow/SKILL.md)'s call.

## Let the DSL grow under pressure

A DSL earns its keep by staying small. Resist shaping it for scenarios you do not yet have:
the cost of a verb is paid again in every driver that must implement it, so an interface
that grows one bespoke verb per behaviour scales as **verbs × channels**. Keep the
**simplest thing** — the DSL written once over a driver contract at its own level of
abstraction, each driver self-contained and read top to bottom — and reshape it only when
an **observable smell** appears:

- **a second variant of the same outcome** — collapse the family into one verb
  parameterised by a reason, never a sibling verb per case;
- **the same verb wanted by several DSLs** — decompose by domain area: the area that owns
  the verb declares and implements it once, with its defaults and aliasing, and every other
  DSL composes it from that owner instead of redeclaring it.

Each move answers pressure; none is a preemptive design. Because the DSL is written once,
the per-channel code is already the driver's mechanics alone: a further layer between the
DSL and the drivers adds indirection without removing duplication — the over-DRY
anti-pattern in another guise. The recipe for both moves lives in
[`coding-acceptance-tests`](../coding-acceptance-tests/SKILL.md).

## Channel-agnostic tests via swappable drivers

Because the test cases call a DSL written once over a **driver contract**, and each driver
**implements** that contract for one channel, the _same_ test case can run against different
channels by swapping only the driver:

- **in-process** — drives the system in the test's own process (its use cases, or the app rendered
  over a stubbed API); fast feedback, no network;
- **API / subcutaneous** — drives just under the UI; fast and stable, but bypasses any logic that
  leaked into the UI, so it cannot be the only channel;
- **UI** — full fidelity, slowest and most brittle; keep these few.

Caveat worth stating precisely: this makes tests **channel-agnostic, not deployment-agnostic**.
Acceptance tests should still drive the SUT at its real boundary; the in-process driver is the
one principled exception, traded for speed. Swappable drivers are simply **ports & adapters
applied to tests** — see [`hexagonal-architecture`](../hexagonal-architecture/SKILL.md).

## Test isolation — three levels

A suite must address three distinct kinds of isolation
([`references/isolation-and-asynchrony.md`](references/isolation-and-asynchrony.md) for the
mechanics):

- **System-level** — drive the SUT at its boundary and stub external dependencies, so test
  outcomes are not at the mercy of upstream/downstream systems.
- **Functional** — each test creates its **own fresh entities** (a new account, a new record) and
  uses them only within that test. This removes shared mutable state and lets the suite run in
  parallel against a **single deployed instance** — deploy once, run many.
- **Temporal** — the **aliasing** technique: the test names an entity in friendly terms (`"Dave"`)
  while the DSL transparently substitutes a run-unique identifier and aliases it back.
  The test stays readable; every run gets collision-free data.

## Asynchrony lives in the driver, never the test

Never put a `sleep`/`wait(n)` in a test — it is a sticking-plaster that hides race conditions and
makes the suite slow and flaky. Instead the protocol driver step **waits on a domain "concluding
event"** that marks the async work complete: it polls with a timeout and, when the event never
comes, fails naming what did not happen in the scenario's words. Neither the test case nor the DSL
waits on anything. Time-dependent behaviour is controlled through a back-channel (a controllable
clock), not by real waiting.

## Test data — defaults in the DSL over shared fixtures

A test states only what its title is about; every other value is a **default**, written once, in
the DSL that owns the verb. This is the DAMP guarantee under change: adding a new field to an
entity touches that DSL's defaults — never the tests that only care about an unrelated field. It
is the idea behind Test Data Builders — sensible defaults in one place, each test overriding only
the field that matters — carried by the DSL itself, and the opposite of a shared "Object Mother",
whose canned fixtures couple many tests to exact data. Lineage in
[`references/lineage.md`](references/lineage.md).

## Anti-patterns

- UI record-and-playback, or selectors / URLs / payloads / status-code assertions in a test case —
  collapses the layers and breaks on any implementation change. Channel-specific assertions belong
  in the driver, named through an `expect…` DSL verb the test calls.
- `sleep`/`wait(n)` to paper over asynchrony — flaky and slow.
- Branching in the DSL/driver that decides _what_ to assert or _which_ scenario runs, or an
  assertion not surfaced as an explicit `expect…` verb the test case calls — the test must own
  _what_ is asserted, the driver only _how_. (Normalising a channel's native failure into the DSL's
  vocabulary is the one conditional a driver legitimately carries.)
- A driver keeping its **own hand-maintained map** of domain identifiers to their displayed text —
  it silently drifts from the real source and breaks the moment the run's language changes. Resolve
  displayed text from the system's single source of truth for the configured language instead.
- A localized display string used as a value in a test case — it couples the case to one language.
  Cases carry canonical identifiers; the driver localizes.
- Shared global fixtures or cross-test state — kills parallelism and isolation.
- Over-abstracting test code into helpers a reader must trace across files (over-DRY).
- A suite that is end-to-end-through-the-UI only — brittle, slow, and flaky in proportion to UI
  sophistication.
- A separate team owning the acceptance tests — they cannot keep pace with the code; the
  engineers who change the code own the tests.

## Honest caveats

The model is well-sourced but a few claims are routinely overstated — carry the precise version:

- The **four-layer** naming (Test Case / DSL / Protocol Driver / SUT) is the mature, canonical
  formulation; the original 2010 framing counted three layers and called layer 3 the "application
  driver".
- **DAMP** is variously expanded ("Descriptive And Meaningful Phrases" vs "Descriptive And
  Maintainable Procedures") and is **complementary** to DRY, not its opposite.
- Tests are **channel-agnostic, not deployment-agnostic**.
- **Specification by Example** / "living documentation" is a sibling strand, not a strict
  ancestor of this model; its full ceremony pays off mainly for non-engineer readers.

Sources and the nuances behind each are in [`references/lineage.md`](references/lineage.md).

## Applying this in Moonshot

- The concrete TypeScript realization — the DSL written once over its driver contract, the
  protocol drivers, defaults and aliasing held per scenario, polled waits — lives in the
  companion [`coding-acceptance-tests`](../coding-acceptance-tests/SKILL.md) skill; which
  project drives which channel is mapped in the
  [shared suite's README](../../../libs/acceptance-test-suite/README.md).
- There are two **in-process drivers**: a bounded context's drives its use cases over the
  hand-written in-memory adapters described in [`coding-backend`](../coding-backend/SKILL.md);
  a front-end app's renders the app's pages over a stubbed API. Both recipes are in
  [`coding-acceptance-tests`](../coding-acceptance-tests/SKILL.md); every other channel runs the
  same specification by swapping only the driver.
- The **per-test loop** — RED → GREEN → REFACTOR, Arrange-Act-Assert, layer selection, coverage
  gates — is owned by [`tdd-workflow`](../tdd-workflow/SKILL.md); this skill does not restate it.
- Language rules for any test code live in [`coding-typescript`](../coding-typescript/SKILL.md).
