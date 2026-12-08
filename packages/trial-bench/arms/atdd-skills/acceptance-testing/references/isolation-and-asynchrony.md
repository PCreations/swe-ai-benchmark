# Test isolation and asynchrony

The mechanics behind two of the parent skill's hardest properties: keeping tests independent
(so they run in parallel and repeatably) and handling async behaviour without flakiness. Read
this when designing the isolation strategy or debugging a flaky suite. The concrete TypeScript
implementation of everything here lives in the companion `coding-acceptance-tests` skill; this
file is the reasoning.

## The three isolation levels

A good acceptance test is **isolated** in three distinct senses — treat them separately, not as
one concern:

| Level          | Isolates…                          | So that…                                             |
| -------------- | ---------------------------------- | ---------------------------------------------------- |
| **System**     | the SUT from up/downstream systems | outcomes don't depend on external systems' state     |
| **Functional** | each test from every other test    | tests can run **concurrently** against one instance  |
| **Temporal**   | each test from its own past runs   | the same test is **repeatable** with the same result |

### System-level isolation

Drive the SUT through its **normal external interfaces** and collect results there — never test
_through_ an upstream system or assert _on_ a downstream external one. **Stub external
dependencies** so their unpredictability cannot leak into a test outcome, and drive those stubs
(and the clock) through a **back-channel** in the test infrastructure: inputs submitted and
results collected via that channel, never via ad-hoc hooks inside the test case. This is what
makes the state of the SUT precisely controllable.

### Functional isolation

Rather than sharing fixtures, **each test provisions its own fresh entities** during setup — a
new account, a new product, a new record — at the natural functional boundaries of the system,
and uses them only within that one test. The efficiency model this unlocks: **deploy once, then
run a large number of tests against that single instance**. That only works if no test depends
on another's state, so fresh-entities-per-test (not database resets or ordered execution) is the
enabling technique.

### Temporal isolation — the aliasing technique

So a test can be re-run repeatedly (and concurrently) with the same result, the test case names
an entity in **friendly, readable terms** while the DSL transparently substitutes a
**run-unique** identifier:

- the test case says: create account `"Dave"`;
- the DSL has the driver ask the application to create, e.g., `"9f3c1a_Dave"` and records an
  **alias** `"Dave" → "9f3c1a_Dave"`;
- every later reference to `"Dave"` in that test resolves through the alias.

The test stays in clean domain language; every run gets collision-free data. The alias
bookkeeping lives in the **DSL**, scoped to one scenario; the strategy that makes a name unique is
pluggable, so a channel running against a shared system supplies its own instead of aliasing a
second time in its driver. None of it lives in the test case.

## Asynchrony

Asynchrony is the other main source of flakiness. The discipline, in order of preference:

1. **Wait on a "concluding event".** Identify a business-meaningful event that signals the async
   operation has finished, and have the **protocol driver step** wait for it. This is both
   **reliable** (no guessing) and **fast** (it proceeds the instant the event arrives).
2. **Poll in the driver, with a timeout.** When the channel offers no push, the driver step polls
   for the concluding event and, on timeout, fails naming in the scenario's words what did not
   happen — encapsulated so **neither a test case nor the DSL contains timing logic**.
3. **Never `sleep`/`wait(n)` in a test.** Fixed waits are sticking-plasters: they hide race
   conditions, add inefficiency, and usually just move the race elsewhere instead of fixing it.

For behaviour that depends on the **passage of time** ("a week later"), treat time as an external
dependency and control it through the back-channel — a controllable clock the driver sets
through a DSL verb — so temporal scenarios run **deterministically and instantly** instead of actually
sleeping.

## Why the DSL and the drivers own all of this

Isolation and complex setup are explicitly among the problems a DSL exists to solve, and the work
splits by kind. The **DSL** does the bookkeeping: it fills defaults and aliases the identities a
test names, and it neither waits nor asserts. The **drivers** do the channel work: they stub
externals, wait on concluding events and assert, each step passing or failing on its own. Keeping
all of it out of the test cases is what keeps them readable _and_ keeps the suite reliable — the
two goals reinforce each other rather than trade off.

## Sources

[Isolation levels & aliasing — Farley via InfoQ](https://www.infoq.com/news/2017/04/acceptance-testing-delivery/) ·
[talk notes — concluding events, no sleeps, ownership](https://thinkinglabs.io/notes/2021/07/18/acceptance-testing-for-continuous-delivery-dave-farley.html) ·
[DevDay 2016 slides — aliasing & time control](https://www.slideshare.net/devday-dd/devday-2016-dave-farley-acceptance-testing-for-continuous-delivery) ·
[ATDD How-To Guide (PDF)](https://continuous-delivery.co.uk/downloads/ATDD%20Guide%2026-03-21.pdf)
