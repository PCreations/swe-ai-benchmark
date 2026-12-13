import type { Dsl, PlacedControlPoint, ProgramTemplateInput, Step } from '../dsl'
import { test, expect, alias } from '../fixed'
import { daysLong, dayRequest, enrol, fold, isoDayIn, libraryKey, plusDays, pose, programModule, programTeam, qolPatient, wholePatient, catalogTrial } from './given'

const NOW = '2026-12-01T12:00:00Z'
const DAY0 = '2027-01-11'

/** The control points the engine placed for the patient whose occurrence name is `name`, in date order. */
async function occurrences(dsl: Dsl, trialIdentifier: string, name: string): Promise<PlacedControlPoint[]> {
  return (await dsl.developer.patientControlPoints(trialIdentifier)).filter((p) => fold(p.occurrenceName ?? '') === fold(name)).sort((a, b) => a.date.localeCompare(b.date))
}

const days = (from: number, count: number, every: number) => Array.from({ length: count }, (_, k) => plusDays(DAY0, from + k * every))

test('T083 AC1 A daily series from a clinical event', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, DAY0)
  const placed = await occurrences(dsl, patient.trialIdentifier, 'Daily Symptom A')
  const dates = placed.map((p) => p.date)
  expect(dates, `"Daily Symptom A" falls on every day from day 0 to day 35, read ${JSON.stringify(dates)}`).toEqual(days(0, 36, 1))
  expect(dates.includes(plusDays(DAY0, 36)), 'none falls on day 36').toBe(false)
  expect(new Set(placed.map((p) => p.controlPoint)).size, 'every repeat is the same control point').toBe(1)
})

test('T083 AC2 The second step starts where the first ended', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, DAY0)
  const dates = (await occurrences(dsl, patient.trialIdentifier, 'Weekly Symptom B')).map((p) => p.date)
  expect(dates, `weekly from day 36 until day 90 (exclusive): days 36, 43, 50, 57, 64, 71, 78 and 85, read ${JSON.stringify(dates)}`).toEqual(days(36, 8, 7))
})

test('T083 AC3 A weekly series bounded by its length', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, DAY0)
  const dates = (await occurrences(dsl, patient.trialIdentifier, 'Weekly vital signs')).map((p) => p.date)
  expect(dates, `days 0, 7, 14, 21, 28 and 35, read ${JSON.stringify(dates)}`).toEqual(days(0, 6, 7))
})

function weekly(module: string, every: number, bound: { lasts?: number; until?: boolean }): Step {
  return {
    kind: 'periodic',
    label: null,
    sourceEvent: null,
    controlPoint: { id: libraryKey('weekly-check'), occurrenceName: 'Weekly check', requests: [dayRequest(module, 0, 1)] },
    every: daysLong(every),
    startsAt: null,
    lasts: bound.lasts === undefined ? null : daysLong(bound.lasts),
    until: bound.until ? { eventType: 'surgery', subType: null } : null,
    on: null,
  }
}

function followUp(label: string, module: string, step: Step, key = libraryKey(label), name = alias(label)): ProgramTemplateInput {
  return {
    key,
    name,
    description: 'Weekly questionnaire from the activation.',
    technicalIdentifier: key,
    triggers: { activation: 'manual practitioner action', deactivation: 'manual practitioner action' },
    scenarios: [{ name: 'From the activation', anchor: { kind: 'program activation' }, steps: [step] }],
  }
}

test('T083 AC4 Bounds are exclusive', async ({ dsl }) => {
  const module = await programModule(dsl)
  const both = followUp('Bounded twice', module, weekly(module, 7, { lasts: 28, until: true }))
  expect(await dsl.developer.provisionProgramTemplate(both), 'a periodic step stating both a duration and an until-event is refused').toBeTruthy()
  expect(await dsl.developer.programTemplate(both.name), 'no Program Template is added').toBeNull()
  const one = followUp('Bounded once', module, weekly(module, 7, { lasts: 28 }))
  expect(await dsl.developer.provisionProgramTemplate(one), 'the same step with its duration only is accepted').toBeNull()
})

test('T083 AC5 A running program keeps what it was activated with', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const module = await programModule(dsl)
  const key = libraryKey('AURORA-2 Follow-up')
  const name = alias('AURORA-2 Follow-up')
  expect(await dsl.developer.provisionProgramTemplate(followUp('AURORA-2 Follow-up', module, weekly(module, 7, { lasts: 28 }), key, name))).toBeNull()
  const trial = await catalogTrial(dsl, 'AURORA-2')
  expect(await dsl.developer.associateProgramTemplates(trial, [name])).toBeNull()
  const team = await programTeam(dsl, fixed, trial)
  const before = await enrol(team.app, wholePatient(trial))
  const after = await enrol(team.app, wholePatient(trial))
  expect(await team.app.activateProgram(before.trialIdentifier, name), 'precondition: Patient D follows "AURORA-2 Follow-up"').toBeNull()
  const today = isoDayIn(NOW)
  const weeklyDates = [0, 7, 14, 21].map((d) => plusDays(today, d))
  const read = async (id: string) => (await occurrences(dsl, id, 'Weekly check')).map((p) => p.date)
  expect(await read(before.trialIdentifier), 'precondition: Patient D is planned weekly from the activation day').toEqual(weeklyDates)

  expect(await dsl.developer.provisionProgramTemplate(followUp('AURORA-2 Follow-up', module, weekly(module, 14, { lasts: 28 }), key, name)), 'the template is changed to every two weeks').toBeNull()
  expect(await read(before.trialIdentifier), 'what is planned for Patient D still follows the weekly questionnaire').toEqual(weeklyDates)
  expect(await team.app.activateProgram(after.trialIdentifier, name)).toBeNull()
  expect(await read(after.trialIdentifier), 'a patient activated after the change follows the two-week questionnaire').toEqual([0, 14].map((d) => plusDays(today, d)))
})
