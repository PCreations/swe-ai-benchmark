# Pattern lineage, DAMP, and honest caveats

The four-layer model does not stand alone — it sits in a lineage of well-documented patterns.
This file explains each, how it maps onto the four layers, **when it actually helps**, and the
claims that are routinely overstated. Read it when you need the reasoning or a source behind a
recommendation in the parent skill.

## Contents

- [Four-Phase Test / Given-When-Then](#four-phase-test--given-when-then)
- [Screenplay Pattern](#screenplay-pattern)
- [Test Data Builders vs Object Mother](#test-data-builders-vs-object-mother)
- [Specification by Example / living documentation](#specification-by-example--living-documentation)
- [DAMP vs DRY — the contested acronym](#damp-vs-dry--the-contested-acronym)
- [Provenance & honest caveats](#provenance--honest-caveats)
- [Sources](#sources)

## Four-Phase Test / Given-When-Then

Every test — DSL-driven or not — maps onto four sequential phases: **Setup → Exercise → Verify →
Teardown** (Meszaros, _xUnit Test Patterns_). The purpose is to make the verified behaviour easy
to understand. Given-When-Then and Arrange-Act-Assert are the same skeleton under different
names (Fowler). Keep the phases visually distinct in a test case so a reader sees fixture,
action, and expectation at a glance. In an acceptance test case the phases are marked with
`// given` / `// when` / `// then` comments; teardown belongs to the test infrastructure, never
to the case.

## Screenplay Pattern

The closest prior art to a code-level acceptance DSL. It decomposes a test into **Actors,
Abilities, Interactions, Tasks, Questions** and is described by its authors as "the merciless
refactoring of Page Objects using SOLID principles". The mapping onto the four-layer model is
direct:

- **Tasks** read as domain language → the **DSL / test-case** layer;
- **Abilities** are thin wrappers over the integration library → the **protocol-driver** layer;
- **Questions** retrieve state for assertions.

Use it as a vocabulary when the DSL grows: Tasks compose into higher-level Tasks, and the
driver/location layer stays minimal. It is the strongest evidence that "intent in the test,
mechanics in a swappable ability/driver" scales. A shared DSL written once over a driver
contract at the same level of abstraction already keeps each channel's code to its mechanics, so
a separate Ability layer adds indirection without removing duplication; the recipe is in
`coding-acceptance-tests`.

## Test Data Builders vs Object Mother

- **Object Mother** — a factory of named, shared fixtures ("John", "Heather"). Convenient, but
  Fowler names its failure mode: heavy coupling (many tests depend on the exact mother data) and
  migration pain when that data or the domain changes. Avoid as the primary fixture layer.
- **Test Data Builders** (preferred) — fluent builders seeded with sensible defaults; each test
  overrides only the relevant field (`anOrder().withItems(...).build()`). They decouple tests
  from constructor signatures, so a shape change is absorbed in one place, and the test reads as
  only what matters. Introduced by Nat Pryce (2007) and in GOOS ("Constructing Complex Test
  Data"). Builder code is **test infrastructure** — it belongs beside the test code, not inline
  in a test case. An acceptance DSL carries the same idea without a separate builder: the
  defaults sit in the DSL that owns the verb, and a test case overrides only what its title is
  about.

## Specification by Example / living documentation

Adzic's _Specification by Example_ frames executable specifications as **living documentation** —
specs that stay current because they are automatically tested. It is the source of the
"tests-double-as-documentation" idea and a sibling strand to Farley's model rather than its
ancestor.

**Apply with restraint for an engineer audience.** The living-documentation payoff is largely
about _non-technical readers_. When no business stakeholder consumes the suite, much of the
Given-When-Then / external-feature-file ceremony does not pay for itself — which is itself an
argument for an **in-code DSL** over external Gherkin files. Adzic's own retrospective concedes
the format's simplicity "might have also been the limiting factor for collaboration… we lost
something in being able to create good documentation."

## DAMP vs DRY — the contested acronym

The principle is solid; the acronym is not settled. Carry the precise version:

- The dominant expansion is **D**escriptive **A**nd **M**eaningful **P**hrases (used by
  _Software Engineering at Google_ and most modern sources), coined by Jay Fields in 2006 — but
  originally for **DSLs**, not tests.
- When Fields carried "DAMP not DRY" into the **testing** literature (_Working Effectively with
  Unit Tests_), he expanded it as **D**escriptive **A**nd **M**aintainable **P**rocedures.
- Cite it as: _DAMP (variously "Descriptive And Meaningful Phrases" or "Descriptive And
  Maintainable Procedures")_.

The framing that matters: Google states plainly that **"DAMP is not a replacement for DRY; it is
complementary to it"** — _"a little bit of duplication is OK in tests so long as that duplication
makes the test simpler and clearer."_ The operational test for what to inline vs extract: a
test's body should contain all the information needed to understand it, and nothing irrelevant.

## Provenance & honest caveats

- **Four layers, canonically named.** Farley's mature formulation (his ATDD guide, courses, and
  _Modern Software Engineering_) names exactly four: Test Case (Executable Specification) → DSL →
  Protocol Driver → System Under Test. The **original 2010** _Continuous Delivery_ book framed the
  test _implementation_ as **three** layers and called layer 3 the "application driver"; the
  four-layer naming with "Protocol Drivers" is the later, now-canonical version. The DSL/driver
  style shares lineage with GOOS (Freeman & Pryce).
- **Channel-agnostic, not deployment-agnostic.** Farley documents creating "a new protocol driver
  for… each different channel of communication" (UI, API, …). He still requires tests to run
  against a production-like deployment via public interfaces; the "in-memory vs end-to-end" swap
  is more a GOOS idea than a benefit Farley foregrounds.
- **SbE lineage.** "Living documentation" (Adzic) and the DSL/driver acceptance model are
  contemporaneous, mutually-reinforcing strands of the early-2010s ATDD/BDD movement, not a clean
  A→B inheritance; Farley's preferred term is "executable specifications".

## Sources

Primary (Farley): [ATDD How-To Guide (PDF)](https://continuous-delivery.co.uk/downloads/ATDD%20Guide%2026-03-21.pdf) ·
[Strategies for Effective Acceptance Testing pt I](https://www.davefarley.net/?p=186) /
[pt II](https://www.davefarley.net/?p=190) ·
[Isolation & aliasing (InfoQ)](https://www.infoq.com/news/2017/04/acceptance-testing-delivery/) ·
[talk notes](https://thinkinglabs.io/notes/2021/07/18/acceptance-testing-for-continuous-delivery-dave-farley.html)

Worked implementations:
[Learn Go with Tests — Scaling Acceptance Tests](https://quii.gitbook.io/learn-go-with-tests/testing-fundamentals/scaling-acceptance-tests) ·
[Adam Sanderson — 4-layer model with Playwright](https://www.adamsanderson.co.uk/blog/2025-02-22-acceptance-tests-and-playwright/) ·
[Optivem — Architecture Behind Acceptance Tests](https://journal.optivem.com/p/the-architecture-behind-acceptance-tests)

Patterns:
[Beyond Page Objects / Screenplay (InfoQ)](https://www.infoq.com/articles/Beyond-Page-Objects-Test-Automation-Serenity-Screenplay/) ·
[Serenity/JS Screenplay](https://serenity-js.org/handbook/design/screenplay-pattern/) ·
[Four Phase Test (Meszaros)](http://xunitpatterns.com/Four%20Phase%20Test.html) ·
[Given-When-Then (Fowler)](https://martinfowler.com/bliki/GivenWhenThen.html) ·
[Test Data Builders (Pryce)](http://www.natpryce.com/articles/000714.html) ·
[Object Mother (Fowler)](https://martinfowler.com/bliki/ObjectMother.html) ·
[Subcutaneous Test (Fowler)](https://martinfowler.com/bliki/SubcutaneousTest.html)

DAMP / DRY:
[Tests Too DRY? Make Them DAMP! (Google)](https://testing.googleblog.com/2019/12/testing-on-toilet-tests-too-dry-make.html) ·
[SWE at Google, ch.12](https://abseil.io/resources/swe-book/html/ch12.html) ·
[DRY vs DAMP (Khorikov)](https://enterprisecraftsmanship.com/posts/dry-damp-unit-tests/) ·
[DRY code, DAMP DSLs (Fields, 2006)](http://blog.jayfields.com/2006/05/dry-code-damp-dsls.html)

Specification by Example:
[SbE (Adzic)](https://gojko.net/books/specification-by-example/) ·
[SbE, 10 years later](https://gojko.net/2020/03/17/sbe-10-years.html)
