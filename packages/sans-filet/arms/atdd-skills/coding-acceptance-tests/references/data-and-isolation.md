# Defaults, isolation, and asynchrony

The support that keeps test cases short and the suite reliable. The _why_ (DAMP, the three
isolation levels, concluding events) is in [`acceptance-testing`](../../acceptance-testing/SKILL.md).
The scenario-scoped helpers live in the shared lib's `src/support/` and are **called by the
DSL** inside the lib — the drivers receive values already filled and aliased. The package exports
only what a binding needs (`createDslContext`, `DslContext`, `DslFactory`, `UniqueScope`);
`withDefaults`, `lendVerbs`, `reportInScenarioWords` and the alias registry stay internal to the
DSL factories. Their exact behaviour (number shifting, search fragments, the
translation back) is owned by the [suite README](../../../../libs/acceptance-test-suite/README.md).
Stubs, waits and the clock belong to the drivers.

## Defaults — `withDefaults` in the DSL

A test case states only what its scenario name is about. A value repeated identically across
scenarios and irrelevant to them becomes a **default of the DSL that owns the verb**:

```ts
withDefaults({ defaults: { ...GENERAL_DEFAULTS, name }, stated: general })
```

`withDefaults({ defaults, stated })` keeps every stated field and fills the others; its return
type makes the defaulted fields required, which is what the `XDriver` contract demands. A default
exists once, in the owner's factory: a driver never doubles it, and a scenario restates a
defaulted value only when its name is about that value.

## Functional + temporal isolation — the scenario's `DslContext`

Each scenario gets a fresh `DslContext` from `createDslContext()`, built by the runner binding
(see [`dsl-and-drivers.md`](dsl-and-drivers.md#runner-bindings--one-context-per-scenario)). The
context is the scenario's alias registry plus a sequence:

| Call                                 | Use it for                                                                                                     |
| ------------------------------------ | -------------------------------------------------------------------------------------------------------------- |
| `context.alias(name)`                | an identity the scenario names: a person, an organisation, a structure, a group, a key a user chooses          |
| `context.aliasEmail(email)`          | an address the scenario names                                                                                  |
| `context.aliasNumber(written)`       | a number that identifies stored data (a patient number): its written form is kept, its last digits are shifted |
| `context.aliasSearchFragment(props)` | a fragment searched for, derived consistently from the aliases of what the scenario named                      |
| `context.unalias(text)`              | reading a value back into the scenario's words                                                                 |
| `context.nextNumber()`               | a number unique within the scenario only                                                                       |

Reference-data codes (`FR`, `Europe/Paris`) and other canonical identifiers are **not** aliased.
A value derived from an identity (an email domain, a search fragment) is derived from its alias,
so the scenario keeps its meaning on a system other scenarios also write to.

The DSL aliases on the way in — at the action **and** in the expectation, so the driver compares
aliased values — and `reportInScenarioWords` translates a failing step's message (and the
compared `actual` / `expected`) back. The test case only ever says `'Acme'`.

**The uniquifying strategy is injectable.** By default the context prefixes each identity with a
random per-scenario token. A channel whose system is shared and persistent passes its own
`UniqueScope` — `createDslContext({ scope })` — so the data it creates is owner-attributable and
removable. Which run scope an e2e binding passes, and when it keeps the default, is stated once
in the [suite README](../../../../libs/acceptance-test-suite/README.md). A strategy leads the
value with its
scope (the contract is documented on `UniqueScope` in `src/support/unique-scope.ts`). In-process
channels build a fresh world per test and still go through the same DSL and context: one recipe
for every channel.

## System-level isolation — stubs owned by the driver

What lies outside the SUT boundary is stubbed, and the stub is programmed and read
**in the driver** — never through hooks in a test case. A bounded context's in-process and
infrastructure drivers wire its in-memory adapters (per
[`coding-backend`](../../coding-backend/SKILL.md)) for its outbound ports and read them back by
the aliased identifiers the DSL handed over; a front-end app's in-process driver programs the
stubbed API the same way. Where the runner only substitutes a module at the test-file level, the
app's binding declares the substitution of its API client module — the runner's mechanics, not a
hook in a test case — and the driver programs the stub it receives:

```ts
// apps/practitioner/src/acceptance/view-patient-list.spec.tsx (trimmed)
vi.mock('@/shared/api/trpc', async (importOriginal) => {
  const { stubbedTrpcModule } = await import('@/shared/testing/trpc.testing')
  return stubbedTrpcModule(await importOriginal())
})
```

A bounded context's stub, read back by the identifiers the DSL handed over:

```ts
// libs/api/care-pathway/tests/src/acceptance/drivers/infra/care-pathway.infra.driver.ts (trimmed)
this.questionnaireSender.sent.some(
  (candidate) => candidate.phoneNumber === phoneNumber,
)
```

A stub is a simple programmable translator keyed on those identifiers, never a simulation of the
external system.

## Asynchrony — poll the concluding event, fail in the scenario's words

When an outcome is asynchronous, the driver step **polls for the concluding event with a
timeout** — never a sleep, never timing in a test case. The probe returns the observed value or
`undefined`; on timeout the step fails saying what did not happen:

```ts
// libs/api/care-pathway/tests/src/acceptance/drivers/infra/care-pathway.infra.driver.ts (trimmed)
private async waitFor<T>({
  missing,
  probe,
}: {
  missing: string
  probe: () => Promise<T | undefined>
}): Promise<T> {
  const deadline = Date.now() + WAIT_TIMEOUT_MS
  for (;;) {
    const value = await probe()
    if (value !== undefined) return value
    if (Date.now() > deadline) {
      throw this.timedOut(
        `${missing} within ${String(WAIT_TIMEOUT_MS / 1000)} s`,
      )
    }
    await new Promise((resolve) => setTimeout(resolve, WAIT_POLL_INTERVAL_MS))
  }
}
```

A UI channel's auto-waiting assertions play the same role, as does a front-end app's in-process
driver: it polls with `waitFor` on a `queryBy…` lookup that fails with a message in the
scenario's words, never a testing-library `findBy…` / `getBy…` whose failure is a DOM dump. A
bounded context's in-process step concludes when its use-case call returns and needs no wait.

## Time — an injected clock, set through a DSL verb

A time-dependent scenario states time through a verb (`CalendarDsl.todayIs({ date })`); the
driver sets a clock the SUT reads through its clock port (the port concept belongs to
[`hexagonal-architecture`](../../hexagonal-architecture/SKILL.md)), so the scenario runs
deterministically and instantly. A verb that sets time is played only by a channel that builds
a SUT of its own for each scenario: on a shared system, moving the clock would move it under
every scenario running alongside, so such a scenario is left out of that channel's binding.

```ts
// libs/api/patient-enrollment/tests/src/lib/test-clock.ts (trimmed)
export class SettableClock implements Clock {
  constructor(private instant: Date = TEST_TODAY) {}

  now(): Date {
    return this.instant
  }

  set(instant: Date): void {
    this.instant = instant
  }
}
```
