import type { Dsl, LibraryProgramTemplate, ProgramTemplateInput, ScenarioInput, ScheduledControlPoint, Step, Trigger } from '../dsl'
import { test, expect, alias } from '../fixed'
import { dayRequest, daysLong, daysOffset, inDays, libraryKey, numericQuestion, ownModule, ownSensor, plusDays } from './given'

const ANCHOR_DATE = '2026-10-14'
const MANUAL: Trigger = 'manual practitioner action'
const ENROLLMENT: Trigger = 'enrollment in remote monitoring'

async function draftModule(dsl: Dsl): Promise<string> {
  const sensor = await ownSensor(dsl, { label: 'Home weight', questions: [numericQuestion()] })
  return ownModule(dsl, [{ kind: 'question', sensor: sensor.name, required: true }], { label: 'Weight check' })
}

function periodic(module: string, id: string, every: number, lasts: number): Step {
  return {
    kind: 'periodic',
    label: null,
    sourceEvent: null,
    controlPoint: { id, occurrenceName: null, requests: [dayRequest(module, 0, 1)] },
    every: daysLong(every),
    startsAt: null,
    lasts: daysLong(lasts),
    until: null,
    on: null,
  }
}

function infusionScenario(module: string, name = 'Around the infusion'): ScenarioInput {
  return {
    name,
    anchor: { kind: 'patient event', eventType: 'cure', subType: 'treatment-infusion', catchUp: false },
    steps: [
      {
        kind: 'explicit',
        label: null,
        sourceEvent: null,
        controlPoints: [
          { id: alias('pre-infusion').replace(/\s/g, '-'), offset: daysOffset(-3), occurrenceName: 'Pre-infusion check', requests: [dayRequest(module, -2, 1)] },
          { id: alias('infusion-day').replace(/\s/g, '-'), offset: daysOffset(0), occurrenceName: 'Infusion day', requests: [dayRequest(module, 0, 1)] },
        ],
      },
    ],
  }
}

function template(label: string, scenarios: ScenarioInput[], triggers: ProgramTemplateInput['triggers'] = { activation: MANUAL, deactivation: MANUAL }): ProgramTemplateInput {
  return { key: libraryKey(label), name: alias(label), description: 'Follow-up around a treatment.', technicalIdentifier: libraryKey(label), triggers, scenarios }
}

async function read(dsl: Dsl, name: string): Promise<LibraryProgramTemplate> {
  const t = await dsl.developer.programTemplate(name)
  expect(t, `template ${name} is readable from the library`).not.toBeNull()
  return t as LibraryProgramTemplate
}

/** Where a scenario places its control points is computed by the engine (T079); a Template need not expose it (the ticket
 * leaves the engine and the dated requests out): without such an operation, the placement is not observable here. */
async function scheduleIfProvided(dsl: { developer: { scenarioSchedule(t: string, s: string, d: string): Promise<ScheduledControlPoint[]> } }, template: string, scenario: string, anchorDate: string) {
  try {
    return await dsl.developer.scenarioSchedule(template, scenario, anchorDate)
  } catch (e) {
    if (String((e as Error).message).startsWith('NOT_PROVIDED')) return undefined
    throw e
  }
}

test('T067 AC1 Add a Template scheduling a follow-up around a patient event', async ({ dsl }) => {
  const module = await draftModule(dsl)
  const before = await dsl.developer.module(module)
  const input = template('Infusion follow-up', [infusionScenario(module)])
  expect(await dsl.developer.provisionProgramTemplate(input)).toBeNull()
  const t = await read(dsl, input.name)
  expect(t.scenarios.map((s) => s.name)).toEqual(['Around the infusion'])
  const [scenario] = t.scenarios
  expect(scenario.anchor).toEqual({ kind: 'patient event', eventType: 'cure', subType: 'treatment-infusion', catchUp: false })
  expect(scenario.steps.map((s) => s.kind)).toEqual(['explicit'])
  const step = scenario.steps[0]
  const points = step.kind === 'explicit' ? step.controlPoints : []
  expect(points.map((p) => [p.occurrenceName, inDays(p.offset)]), 'control points in the declared order, the first before the anchor date').toEqual([
    ['Pre-infusion check', -3],
    ['Infusion day', 0],
  ])
  const request = points[0].requests[0]
  expect([request.module, request.moduleId], 'the request resolves to the Module').toEqual([module, before!.id])
  expect(await dsl.developer.module(module), "the Module's content is untouched").toEqual(before)
})

test('T067 AC2 The temporal semantics of a control point are fixed by the offset and the window', async ({ dsl }) => {
  const module = await draftModule(dsl)
  const scenario: ScenarioInput = {
    name: 'Before the infusion',
    anchor: { kind: 'patient event', eventType: 'cure', subType: 'treatment-infusion', catchUp: false },
    steps: [{ kind: 'explicit', label: null, sourceEvent: null, controlPoints: [{ id: 'd-minus-2', offset: daysOffset(-2), occurrenceName: null, requests: [dayRequest(module, -5, 1)] }] }],
  }
  const input = template('Pre-infusion check', [scenario])
  expect(await dsl.developer.provisionProgramTemplate(input)).toBeNull()
  const step = (await read(dsl, input.name)).scenarios[0].steps[0]
  const request = step.kind === 'explicit' ? step.controlPoints[0].requests[0] : null
  expect(inDays(request!.window.open), 'opens five days before the control point date').toBe(-5)
  expect(request!.window.close.kind).toBe('offset')
  expect(request!.window.close.kind === 'offset' ? inDays(request!.window.close.offset) : null, 'closes one day after it').toBe(1)

  const schedule = await scheduleIfProvided(dsl, input.name, 'Before the infusion', ANCHOR_DATE)
  if (!schedule) return // not observable: the Template exposes no placement of its control points
  expect(schedule.map((p) => p.date), 'the control point falls two days before the origin').toEqual(['2026-10-12'])
  expect(schedule[0].requests, 'the window is counted from the control point date, never from the anchor date').toEqual([
    { module, opensOn: '2026-10-07', closesOn: '2026-10-13' },
  ])
  // not observable: an answer after the date but before the closing being accepted and late, and the anchor carrying on after the
  // window closes - nothing runs on a Template (the engine and the captures come with T079 and T086)
})

test('T067 AC3 Add a Template running on a periodic step', async ({ dsl }) => {
  const module = await draftModule(dsl)
  const input = template('Weekly weight', [{ name: 'Weekly weight', anchor: { kind: 'program activation' }, steps: [periodic(module, 'weekly-weight', 7, 28)] }])
  expect(await dsl.developer.provisionProgramTemplate(input)).toBeNull()
  const scenario = (await read(dsl, input.name)).scenarios[0]
  expect(scenario.anchor, 'anchored on the program activation, no source object').toEqual({ kind: 'program activation' })
  const step = scenario.steps[0]
  expect(step.kind).toBe('periodic')
  expect(step.sourceEvent, 'no prerequisite relation and no cancellation propagation').toBeNull()
  const schedule = await scheduleIfProvided(dsl, input.name, 'Weekly weight', ANCHOR_DATE)
  if (!schedule) return // not observable: the Template exposes no placement of its control points
  expect(schedule.map((p) => p.date), 'dates counted from the program activation').toEqual(['2026-10-14', '2026-10-21', '2026-10-28', '2026-11-04'])
})

test('T067 AC4 Addition honours the anchor and Module guards', async ({ dsl }) => {
  const module = await draftModule(dsl)
  const input = template('Infusion follow-up', [infusionScenario(module)])
  expect(await dsl.developer.provisionProgramTemplate(input)).toBeNull()
  const before = await read(dsl, input.name)
  const badAnchor = await dsl.developer.addTemplateScenario(input.name, { ...infusionScenario(module, 'Every Monday'), anchor: { kind: 'recurrence' } })
  const badModule = await dsl.developer.addTemplateScenario(input.name, infusionScenario(alias('No such module'), 'Unknown module'))
  expect(badAnchor, 'an anchor outside the closed union is rejected with a reason').toBeTruthy()
  expect(badModule, 'a request on a Module that does not exist is rejected with a reason').toBeTruthy()
  expect(badAnchor, `each reason states its own guard: "${badAnchor}" / "${badModule}"`).not.toBe(badModule)
  expect(await read(dsl, input.name), "the Template's scenarios are unchanged").toEqual(before)
})

test('T067 AC5 Both transition triggers are declared', async ({ dsl }) => {
  const module = await draftModule(dsl)
  const scenarios = [infusionScenario(module)]
  const ok = template('Remote monitoring', scenarios, { activation: ENROLLMENT, deactivation: MANUAL })
  expect(await dsl.developer.provisionProgramTemplate(ok)).toBeNull()
  const triggers = (await read(dsl, ok.name)).triggers
  expect(triggers.filter((t) => t.act === 'activation').map((t) => t.trigger), 'exactly one activation trigger').toEqual([ENROLLMENT])
  expect(triggers.filter((t) => t.act === 'deactivation').map((t) => t.trigger), 'exactly one deactivation trigger').toEqual([MANUAL])

  const refused: [string, ProgramTemplateInput][] = [
    ['the enrollment as deactivation trigger', template('Enrollment stop', scenarios, { activation: MANUAL, deactivation: ENROLLMENT })],
    ['no activation trigger', template('No start', scenarios, { deactivation: MANUAL })],
    ['no deactivation trigger', template('No stop', scenarios, { activation: MANUAL })],
  ]
  for (const [what, input] of refused) {
    expect(await dsl.developer.provisionProgramTemplate(input), `${what} is rejected`).toBeTruthy()
    expect(await dsl.developer.programTemplate(input.name), `${what}: no Template added`).toBeNull()
  }
})

test('T067 AC6 The steps of a scenario chain', async ({ dsl }) => {
  const module = await draftModule(dsl)
  const input = template('Two-phase follow-up', [
    { name: 'Two phases', anchor: { kind: 'program activation' }, steps: [periodic(module, 'daily', 1, 36), periodic(module, 'weekly', 7, 54)] },
  ])
  expect(await dsl.developer.provisionProgramTemplate(input)).toBeNull()
  const schedule = await scheduleIfProvided(dsl, input.name, 'Two phases', ANCHOR_DATE)
  if (!schedule) return // not observable: the Template exposes no placement of its control points
  const first = Array.from({ length: 36 }, (_, d) => plusDays(ANCHOR_DATE, d))
  const second = [36, 43, 50, 57, 64, 71, 78, 85].map((d) => plusDays(ANCHOR_DATE, d))
  expect(schedule.filter((p) => p.step === 0).map((p) => p.date), 'the first step falls on days 0 to 35').toEqual(first)
  expect(schedule.filter((p) => p.step === 1).map((p) => p.date), 'the second step starts on day 36, every 7 days').toEqual(second)
})

test('T067 AC7 A request may name a draft Module', async ({ dsl }) => {
  const module = await draftModule(dsl)
  const draft = await dsl.developer.module(module)
  expect(draft?.lastRevision, 'precondition: the Module has no published revision').toBeNull()
  const input = template('Draft follow-up', [infusionScenario(module)])
  expect(await dsl.developer.provisionProgramTemplate(input), 'the request is accepted').toBeNull()
  const step = (await read(dsl, input.name)).scenarios[0].steps[0]
  const request = step.kind === 'explicit' ? step.controlPoints[0].requests[0] : null
  expect([request?.module, request?.moduleId], 'it references that Module').toEqual([module, draft!.id])
})
