# DSL, drivers, and runner bindings

The TypeScript recipe for the four layers, with snippets trimmed from the suite itself. Follow
[`coding-typescript`](../../coding-typescript/SKILL.md) for language rules and
[`coding-backend`](../../coding-backend/SKILL.md) for the in-memory adapters a bounded context's
in-process driver reuses. What each helper of the shared lib's `src/support/` does, exactly, is owned by the
[suite README](../../../../libs/acceptance-test-suite/README.md); this file shows how the layers
use them.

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

- **`libs/acceptance-test-suite/src`** — the shared lib (`type:lib`, `scope:shared`, **no
  `target:`**; see
  [CONTRIBUTING.md → Tags and Boundaries → Library placement](../../../../CONTRIBUTING.md#tags-and-boundaries)):
  `cases/` (Layer 1), `dsl/` (Layer 2 — every DSL with its driver contract), `spec/` (the
  `AcceptanceSuite` / `Scenario` types and `scenarioByName`), `support/` (`DslContext`,
  `withDefaults`, `lendVerbs`, `reportInScenarioWords`). Its code imports **no app, no
  transport, and no test runner**; only the lib's own specs import the runner.
- **Each consumer, next to its System Under Test** — the only place a channel or a runner is
  named:
  - `libs/api/<bc>/tests/src/acceptance/` — Vitest; `drivers/<channel>/` (`in-process`, `api`,
    `infra`), `drivers/driver-factory.ts`, `*.spec.ts` bindings each looping one or more suites
    of an area, and `*.integration.spec.ts` bindings for a channel that starts real containers,
    which the default test run excludes and a dedicated target runs (see the
    [care-pathway tests README](../../../../libs/api/care-pathway/tests/README.md));
  - `apps/<app>/src/acceptance/` — Vitest; in-process drivers that render the app's React tree;
  - `apps/<app>-e2e/src/acceptance/` — Playwright (Appium for the mobile app); UI drivers over a
    deployed system, bound in `*.e2e.spec.ts`.

Naming: `*.cases.ts`, `*.dsl.ts`, `*.<channel>.driver.ts(x)`, `*.spec.ts(x)` /
`*.integration.spec.ts` / `*.e2e.spec.ts`.
A bounded context's in-process driver must import its `application` / `infrastructure`, which
only its `layer:tests` project may do, an app's in-process driver renders that app's own pages,
and each consumer runs its own runner — so drivers and
bindings can never live in the shared lib.

## Layer 1 — the test case

Runner-agnostic scenario data: a `feature` and `scenarios`, each a `name` plus a `run(dsl)` body
calling only DSL verbs, phases marked `// given` / `// when` / `// then`.

```ts
// libs/acceptance-test-suite/src/cases/create-draft-organization.cases.ts (trimmed)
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
// libs/acceptance-test-suite/src/dsl/draft-organization.dsl.ts (trimmed)
export type StatedGeneral = { general?: OrganizationGeneralEntry; name: string }
export type FilledGeneral = { general: OrganizationGeneralInput; name: string }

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
  return {
    general: aliasGeneral({
      context,
      general: withDefaults({
        defaults: { ...GENERAL_DEFAULTS, name },
        stated: general,
      }),
    }),
    name: context.alias(name),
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

DSLs are decomposed by **domain area** (`OrganizationDsl`, `StructureDsl`, `PractitionerDsl`,
`CuratedFieldDsl`, …). Each verb is declared and implemented **once**, in the factory of the area
that owns it, so its defaults and aliasing exist once:

- A DSL that needs another area's verbs composes the types (`A & Pick<B, Verb>`) and gets the
  implementations from the owner's factory — spread whole (`...createDraftOrganizationDsl(...)`)
  or lent verb by verb with `lendVerbs({ factory, verbs })`, which builds only those verbs and
  fails at run time when a lent verb reaches a driver step it was not lent:

  ```ts
  // libs/acceptance-test-suite/src/dsl/organization.dsl.ts (trimmed)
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
    // …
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
SUT works. A bounded context's in-process driver reuses its use cases and hand-written
in-memory adapters (no mocking framework). A front-end app's in-process driver renders the app's
pages with the API stubbed at the app's client boundary, and waits for the rendered state a step
concludes on (rendering per [`coding-web`](../../coding-web/SKILL.md) and
[`coding-react`](../../coding-react/SKILL.md)).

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
// libs/api/organisation-provisioning/tests/src/acceptance/drivers/in-process/organization.in-process.driver.ts (trimmed)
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

Only a bounded context's tests layer has a driver factory, because only it can serve several
channels. Its `drivers/driver-factory.ts` builds every driver a `*.spec.ts` binding runs: a
`Channel` union of the channels a binding can switch among, and one
`createXDriver(channel: Channel): XDriver` per contract served on them. `activeChannel()` reads
the channel from configuration (an environment variable where the union holds more than one
channel) and defaults to `in-process`; a test case never selects it. Three cases sit beside
that rule:

- **A binding pinned to one channel** names it through the factory
  (`createXDriver('api')`) and says why in its docblock, rather than building the driver itself.
- **A contract only one channel can observe** has a factory function with no channel parameter
  (`createXDriver()`), whose comment names that channel and why the others cannot see the
  guarantee; that channel stays out of the `Channel` union.
- **A channel that needs the integration runner's stores and brokers** (the infra channel) is
  built by the integration harness its `*.integration.spec.ts` bindings use, never by the
  factory, so a default test run cannot select it.

A front-end app (its in-process channel) and an e2e project (the UI channel) each serve a single
channel: their binding constructs the driver directly, with no factory and no channel selection:

```ts
// apps/practitioner/src/acceptance/view-patient-list.spec.tsx (trimmed)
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
// libs/api/terminology/tests/src/acceptance/list-ingestion-graphs.spec.ts
function createScenarioDsl(): TerminologyIngestionGraphListingDsl {
  return createTerminologyIngestionGraphListingDsl(
    createTerminologyIngestionGraphListingDriver(activeChannel()),
    createDslContext(),
  )
}

describe(listIngestionGraphsSuite.feature, () => {
  for (const scenario of listIngestionGraphsSuite.scenarios) {
    test(scenario.name, async () => {
      await scenario.run(createScenarioDsl())
    })
  }
})
```

A channel that writes to a **shared, persistent** system passes its own `UniqueScope` instead of
the default token, so what a test creates is attributable and removable. The back-office
bindings plug the test's `runIdentity` fixture into the context — never into the driver; which
run scope a Playwright binding passes is stated in the
[suite README](../../../../libs/acceptance-test-suite/README.md):

```ts
// apps/back-office-e2e/src/acceptance/organization.e2e.spec.ts (trimmed)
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
```

A binding that plays only some scenarios names them in a `ScenarioNames<typeof suite>` list and
runs each through `scenarioByName`. The list is checked at compile time only against a suite
declared `as const satisfies AcceptanceSuite<XDsl>` (as `listOrganizationsSuite` is): a suite
annotated `: AcceptanceSuite<XDsl>` widens its names to `string`, and a name that left it then
fails only at run time, in `scenarioByName`. Declare a suite that a binding plays in part the
`as const satisfies` way. Each scenario a binding leaves out has a reason inherent to its
channel — a verb its driver cannot play, a clock it cannot move on a shared system — or is a
further variant of a rule the channel already plays through a representative example (a slow
channel pays for one example per rule, not for every variant). The reason is stated in a comment
at the binding or reported as a coverage gap; a scenario is never left out because it fails on
that channel. Where
the run scope comes from and how it is cleaned up is owned by
[`provisioning-test-data`](../../provisioning-test-data/SKILL.md).

A designed-case traceability tag goes on the binding's test title, never into the shared scenario
name (form owned by [`designing-test-cases`](../../designing-test-cases/references/format.md) §0).

## UI channels and the run's language

A UI driver implements the same `XDriver` through the rendered app — a page object per screen
keeps selectors out of the driver steps. It drives and observes **displayed text**, so it is
language-dependent while the shared case stays language-agnostic:

1. **The run's human language is channel configuration**, never a scenario argument.
2. **The driver resolves displayed text from the source the app renders from** for that language
   (its i18n resources, or the reference data the app itself queries) — never a hand-maintained
   code-to-label map in the driver. The case keeps passing canonical identifiers.

A UI driver scopes a step to one block of the screen through the block's **named region**,
found the way [`coding-web` → Named regions](../../coding-web/references/a11y.md#named-regions)
prescribes for tests, with the name resolved like any displayed text:

```ts
// apps/practitioner/src/acceptance/drivers/in-process/identity-banner.ts
export function queryIdentityBanner(i18n: I18n): HTMLElement | null {
  return screen.queryByRole('region', {
    name: i18n.t('patients.record.identitySummary'),
  })
}
```

A UI driver that covers only part of a contract fails loudly on the verbs it does not play, so a
scenario bound by mistake never passes silently.
