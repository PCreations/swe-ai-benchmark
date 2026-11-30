# DSL, drivers, and runner bindings

The TypeScript recipe for the four layers. The helpers the snippets call (`DslContext`,
`withDefaults`, `lendVerbs`, `reportInScenarioWords`, `scenarioByName`) are given in full in
[`support-kit.md`](support-kit.md); this file shows how the layers use them. Paths are
illustrative: adapt them to your repository's layout.

## Contents

- [Folder layout](#folder-layout)
- [Layer 1 — the test case](#layer-1--the-test-case)
- [Layer 2 — the DSL: `createXDsl(driver, context)`](#layer-2--the-dsl-createxdsldriver-context)
- [One verb, one owner](#one-verb-one-owner)
- [Layer 3 — protocol drivers](#layer-3--protocol-drivers)
- [Driver factory + channel selection](#driver-factory--channel-selection)
- [Runner bindings — one context per scenario](#runner-bindings--one-context-per-scenario)
- [UI channels and the run's language](#ui-channels-and-the-runs-language)

## Folder layout

The suite has **two homes**, split along the seam between **what** is specified and **how** it
is executed:

- **The shared specification package** (for example `acceptance-test-suite/src`): `cases/`
  (Layer 1), `dsl/` (Layer 2 — every DSL with its driver contract), `spec/` (the
  `AcceptanceSuite` / `Scenario` types and `scenarioByName`), `support/` (the
  [support kit](support-kit.md)). Its code imports **no app, no transport, and no test runner**;
  only the package's own specs import the runner. It must be importable by every consumer, so it
  targets no single platform.
- **Each consumer, next to its System Under Test** — the only place a channel or a runner is
  named:
  - a backend module's tests, for example `<module>/tests/acceptance/` — `drivers/<channel>/`
    (`in-process`, `api`, `infra`), `drivers/driver-factory.ts`, `*.spec.ts` bindings each
    looping one or more suites of an area, and `*.integration.spec.ts` bindings for a channel
    that starts real containers, which the default test run excludes and a dedicated target runs;
  - a front-end app, for example `<app>/src/acceptance/` — in-process drivers that render the
    app's component tree;
  - an end-to-end project, for example `<app>-e2e/src/acceptance/` — UI drivers over a deployed
    system (Playwright for the web, Appium for mobile), bound in `*.e2e.spec.ts`.

Naming: `*.cases.ts`, `*.dsl.ts`, `*.<channel>.driver.ts(x)`, `*.spec.ts(x)` /
`*.integration.spec.ts` / `*.e2e.spec.ts`.
A backend module's in-process driver imports the module's internals, an app's in-process driver
renders that app's own pages, and each consumer runs its own runner — so drivers and bindings can
never live in the shared package.

## Layer 1 — the test case

Runner-agnostic scenario data: a `feature` and `scenarios`, each a `name` plus a `run(dsl)` body
calling only DSL verbs, phases marked `// given` / `// when` / `// then`.

```ts
// acceptance-test-suite/src/cases/create-draft-organization.cases.ts
export const createDraftOrganizationSuite: AcceptanceSuite<OrganizationDsl> = {
  feature: 'Creating a draft organisation',
  scenarios: [
    {
      name: 'a newly created organisation exists as a draft',
      run: async (org) => {
        // when
        await org.createDraftOrganization({ name: 'Acme' })
        // then
        await org.expectDraftOrganizationCreated({ name: 'Acme' })
      },
    },
  ],
}
```

The case says `'Acme'` and states only what its name is about; uniqueness and every irrelevant
field are the DSL's job.

## Layer 2 — the DSL: `createXDsl(driver, context)`

Every `src/dsl/<area>.dsl.ts` exports three things:

- **`XDsl`** — the verbs the cases call. Every verb takes **one named-object parameter**; a field
  the DSL defaults is optional.
- **`XDriver`** — the protocol-driver contract, at the **same level of abstraction**, verb for
  verb, with every defaulted field required and every identity already aliased. When the DSL
  fills nothing, `XDriver` is `XDsl` itself.
- **`createXDsl`** — a `DslFactory<XDriver, XDsl>`: it wraps the driver in
  `reportInScenarioWords`, fills the defaults with `withDefaults`, aliases identities through the
  scenario's `DslContext`, and relays each verb to the driver step of the same name.

```ts
// acceptance-test-suite/src/dsl/draft-organization.dsl.ts
type GeneralEntry = { country?: string; timezone?: string }
type GeneralInput = { country: string; name: string; timezone: string }

export type StatedGeneral = { general?: GeneralEntry; name: string }
export type FilledGeneral = { general: GeneralInput; name: string }

export type DraftOrganizationDsl = {
  givenDraftOrganization(props: StatedGeneral): Promise<void>
}

export type DraftOrganizationDriver = {
  givenDraftOrganization(props: FilledGeneral): Promise<void>
}

const GENERAL_DEFAULTS = {
  country: 'FR',
  timezone: 'Europe/Paris',
}

export function fillGeneral({
  context,
  stated: { general = {}, name },
}: {
  context: DslContext
  stated: StatedGeneral
}): FilledGeneral {
  const aliasedName = context.alias(name)
  return {
    general: {
      ...withDefaults({ defaults: GENERAL_DEFAULTS, stated: general }),
      name: aliasedName,
    },
    name: aliasedName,
  }
}

export const createDraftOrganizationDsl: DslFactory<
  DraftOrganizationDriver,
  DraftOrganizationDsl
> = (channelDriver, context) => {
  const driver = reportInScenarioWords(channelDriver, context)
  return {
    givenDraftOrganization: (props) =>
      driver.givenDraftOrganization(fillGeneral({ context, stated: props })),
  }
}
```

The factory is **bookkeeping only**: defaults, aliasing, translating values back. It never
asserts, never branches on an outcome, and names no transport or runner type. Which values are
aliased and which stay canonical (reference-data codes) is in
[`data-and-isolation.md`](data-and-isolation.md).

## One verb, one owner

DSLs are decomposed by **domain area** (`OrganizationDsl`, `StructureDsl`, `PractitionerDsl`, …).
Each verb is declared and implemented **once**, in the factory of the area that owns it, so its
defaults and aliasing exist once:

- A DSL that needs another area's verbs composes the types (`A & Pick<B, Verb>`) and gets the
  implementations from the owner's factory — spread whole (`...createDraftOrganizationDsl(...)`)
  or lent verb by verb with `lendVerbs({ factory, verbs })`, which builds only those verbs and
  fails at run time when a lent verb reaches a driver step it was not lent:

  ```ts
  // acceptance-test-suite/src/dsl/organization.dsl.ts
  const STRUCTURE_VERBS = ['givenStructure'] as const
  type StructureVerb = (typeof STRUCTURE_VERBS)[number]

  export type OrganizationDsl = DraftOrganizationDsl &
    OrganizationVerbs &
    Pick<StructureDsl, StructureVerb>

  const lendStructureVerbs = lendVerbs({
    factory: createStructureDsl,
    verbs: STRUCTURE_VERBS,
  })

  export const createOrganizationDsl: DslFactory<
    OrganizationDriver,
    OrganizationDsl
  > = (channelDriver, context) => {
    const driver = reportInScenarioWords(channelDriver, context)
    const aliasNamed = ({ name }: { name: string }) => ({
      name: context.alias(name),
    })
    return {
      ...lendStructureVerbs(channelDriver, context),
      ...createDraftOrganizationDsl(channelDriver, context),
      createDraftOrganization: (props) =>
        driver.createDraftOrganization(aliasNamed(props)),
      // …
    }
  }
  ```

- A driver implements an area contract once and is reused by every DSL that composes it.
- A second variant of the same outcome is a **parameter**, not a sibling verb: one
  `expectCreationRejected({ name, reason })` over a `RejectionReason` union, each driver mapping
  its native failure to that union.

The DSL layer is the only one written once; the per-channel code is the driver alone. There is
no separate ability layer and no injected assertion object.

## Layer 3 — protocol drivers

A driver implements `XDriver` against one channel and is the **only** code that knows how the
SUT works. A backend module's in-process driver calls its use cases over its hand-written
in-memory adapters (no mocking framework). A front-end app's in-process driver renders the app's
pages with the API stubbed at the app's client boundary, and waits for the rendered state a step
concludes on.

- **Each step is atomic**: it passes or fails by itself. An `expect…` step asserts, with a
  failure message in the scenario's words; an action whose outcome no scenario expects to be
  refused throws, naming what could not happen and why.
- **It receives aliased values and compares aliased values.** `reportInScenarioWords` (applied
  by the DSL) translates the failure back into the names the scenario used.
- **It holds no default and no aliasing**: the contract hands it every field filled. A value the
  SUT needs that no scenario observes is a filler named as such, never a second default.
- **It swallows nothing and never sleeps**: an unmapped failure fails the step, and an
  asynchronous outcome is polled (see [`data-and-isolation.md`](data-and-isolation.md)).

```ts
// <module>/tests/acceptance/drivers/in-process/organization.in-process.driver.ts
async createDraftOrganization({ name }: { name: string }): Promise<void> {
  this.sequence += 1
  const id = `organization-${this.sequence}`
  const result = await this.create.execute({ actor: DEFAULT_ACTOR, id, name })
  if (result.isErr()) {
    const tag = result.unwrapErr()._tag
    const reason = ORGANIZATION_REJECTION_REASONS[tag]
    if (!reason)
      throw new Error(
        `the organisation "${name}" could not be created: refused for a reason no scenario names (${tag})`,
      )
    this.rejections.set(name, reason)
    return
  }
  this.idsByName.set(name, id)
}

async expectCreationRejected({
  name,
  reason,
}: {
  name: string
  reason: RejectionReason
}): Promise<void> {
  expect(
    this.rejections.get(name),
    `creating the organisation "${name}" was not refused as ${reason}`,
  ).toBe(reason)
}
```

Map a refusal from its **stable tag or code**, never from a human-readable message.

## Driver factory + channel selection

Only a backend module's tests have a driver factory, because only they can serve several
channels. Its `drivers/driver-factory.ts` builds every driver a `*.spec.ts` binding runs: a
`Channel` union of the channels a binding can switch among, and one
`createXDriver(channel: Channel): XDriver` per contract served on them. `activeChannel()` reads
the channel from configuration (an environment variable where the union holds more than one
channel) and defaults to `in-process`; a test case never selects it.

```ts
// <module>/tests/acceptance/drivers/driver-factory.ts
export type Channel = 'in-process' | 'api'

export function activeChannel(): Channel {
  const configured = process.env['ACCEPTANCE_CHANNEL'] ?? 'in-process'
  if (configured !== 'in-process' && configured !== 'api') {
    throw new Error(`Unknown acceptance channel "${configured}"`)
  }
  return configured
}

export function createOrganizationDriver(channel: Channel): OrganizationDriver {
  return channel === 'api'
    ? new ApiOrganizationDriver()
    : new InProcessOrganizationDriver()
}
```

Three cases sit beside that rule:

- **A binding pinned to one channel** names it through the factory
  (`createXDriver('api')`) and says why in its docblock, rather than building the driver itself.
- **A contract only one channel can observe** has a factory function with no channel parameter
  (`createXDriver()`), whose comment names that channel and why the others cannot see the
  guarantee; that channel stays out of the `Channel` union.
- **A channel that needs the integration runner's stores and brokers** (the infra channel) is
  built by the integration harness its `*.integration.spec.ts` bindings use, never by the
  factory, so a default test run cannot select it.

A front-end app (its in-process channel) and an end-to-end project (the UI channel) each serve a
single channel: their binding constructs the driver directly, with no factory and no channel
selection:

```ts
// <app>/src/acceptance/view-patient-list.spec.tsx
await scenario.run(
  createViewPatientListDsl(
    new ViewPatientListInProcessDriver(),
    createDslContext(),
  ),
)
```

## Runner bindings — one context per scenario

A binding loops the shared scenarios on the consumer's runner and builds, **for each scenario**,
the DSL from the channel's driver and a **fresh** `DslContext`:

```ts
// <module>/tests/acceptance/list-organizations.spec.ts
function createScenarioDsl(): OrganizationDsl {
  return createOrganizationDsl(
    createOrganizationDriver(activeChannel()),
    createDslContext(),
  )
}

describe(listOrganizationsSuite.feature, () => {
  for (const scenario of listOrganizationsSuite.scenarios) {
    test(scenario.name, async () => {
      await scenario.run(createScenarioDsl())
    })
  }
})
```

A channel that writes to a **shared, persistent** system passes its own `UniqueScope` instead of
the default token, so what a test creates is attributable and removable. An end-to-end binding
plugs its run identity into the context — never into the driver:

```ts
// <app>-e2e/src/acceptance/organization.e2e.spec.ts
const test = base.extend<{ organization: OrganizationDsl }>({
  organization: async ({ page, runIdentity }, use) => {
    await signInAsAdmin({ landing: new OrganizationsPage(page), page })
    await use(
      createOrganizationDsl(
        new UiOrganizationDriver(page),
        createDslContext({ scope: runIdentity }),
      ),
    )
  },
})

const UI_OBSERVABLE_SCENARIOS: ScenarioNames<typeof listOrganizationsSuite> = [
  'created organisations appear in the list',
]

for (const name of UI_OBSERVABLE_SCENARIOS) {
  test(name, async ({ organization }) => {
    await scenarioByName(listOrganizationsSuite, name).run(organization)
  })
}
```

Here `runIdentity` is a fixture of the end-to-end project that yields a `UniqueScope` naming the
run (see [`data-and-isolation.md`](data-and-isolation.md)); whatever provisions test data on a
shared system owns how that scope is cleaned up afterwards.

A binding that plays only some scenarios names them in a `ScenarioNames<typeof suite>` list and
runs each through `scenarioByName`. The list is checked at compile time only against a suite
declared `as const satisfies AcceptanceSuite<XDsl>`: a suite annotated `: AcceptanceSuite<XDsl>`
widens its names to `string`, and a name that left it then fails only at run time, in
`scenarioByName`. Declare a suite that a binding plays in part the `as const satisfies` way.
Each scenario a binding leaves out has a reason inherent to its channel — a verb its driver
cannot play, a clock it cannot move on a shared system — or is a further variant of a rule the
channel already plays through a representative example (a slow channel pays for one example per
rule, not for every variant). The reason is stated in a comment at the binding or reported as a
coverage gap; a scenario is never left out because it fails on that channel.

When the team tags tests with a test-case identifier for traceability, the tag goes on the
binding's test title, never into the shared scenario name.

## UI channels and the run's language

A UI driver implements the same `XDriver` through the rendered app — a page object per screen
keeps selectors out of the driver steps. It drives and observes **displayed text**, so it is
language-dependent while the shared case stays language-agnostic:

1. **The run's human language is channel configuration**, never a scenario argument.
2. **The driver resolves displayed text from the source the app renders from** for that language
   (its i18n resources, or the reference data the app itself queries) — never a hand-maintained
   code-to-label map in the driver. The case keeps passing canonical identifiers.

Selectors follow what a user perceives: accessible roles and names, never CSS classes, test ids
or DOM position. A UI driver scopes a step to one block of the screen through the block's
**named region** — an element with the `region` role and an accessible name — with the name
resolved like any displayed text:

```ts
// <app>/src/acceptance/drivers/in-process/identity-banner.ts
export function queryIdentityBanner(i18n: I18n): HTMLElement | null {
  return screen.queryByRole('region', {
    name: i18n.t('patients.record.identitySummary'),
  })
}
```

A UI driver that covers only part of a contract fails loudly on the verbs it does not play, so a
scenario bound by mistake never passes silently.
