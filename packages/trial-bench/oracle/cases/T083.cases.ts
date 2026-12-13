import type { Dsl, ProgramTemplateInput, Step } from '../dsl'
import { test, expect, alias, judgedFrom, type Fixed } from '../fixed'
import { agendaCounts, catalogTrial, countsIn, daysLong, dayRequest, enrol, isoDayIn, libraryKey, plusDays, pose, programModule, programTeam, qolCountsFor, qolPatient, wholePatient } from './given'

const NOW = '2026-12-01T12:00:00Z'
const DAY0 = '2027-01-11'

// The engine's placement is seen in the patient's agenda, which shows each control point once on its due day (T090): the scenarios compare
// the number of control points shown per day with what the reference program (catalogue §8.2) places for a treatment infusion on day 0.

/** The control points per day the agenda shows over `months`, against what the reference program places from an infusion on day 0. */
async function placedFromDay0(dsl: Dsl, fixed: Fixed, months: string[]) {
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, DAY0)
  return { read: await agendaCounts(by.app, patient.trialIdentifier, months, DAY0), expected: countsIn(qolCountsFor({ infusion: [DAY0] }), months) }
}

test('T083 AC1 A daily series from a clinical event', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(90_000)
  const { read, expected } = await placedFromDay0(dsl, fixed, ['2027-01', '2027-02'])
  for (let d = 0; d <= 35; d += 1) expect(read[plusDays(DAY0, d)] ?? 0, `day ${d} shows "Daily Symptom A" among its control points`).toBeGreaterThanOrEqual(1)
  expect(read, '"Daily Symptom A" falls on every day from day 0 to day 35 (36 occurrences) and not on day 36, beside the other series').toEqual(expected)
})

test('T083 AC2 The second step starts where the first ended', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(90_000)
  const { read, expected } = await placedFromDay0(dsl, fixed, ['2027-02', '2027-03', '2027-04'])
  for (const d of [43, 50, 57, 64, 71, 78, 85]) expect(read[plusDays(DAY0, d)], `"Weekly Symptom B" alone on day ${d}`).toBe(1)
  expect(read, 'the second series is weekly from day 36 until day 90 (exclusive): days 36, 43, 50, 57, 64, 71, 78 and 85').toEqual(expected)
})

test('T083 AC3 A weekly series bounded by its length', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(90_000)
  const { read, expected } = await placedFromDay0(dsl, fixed, ['2027-01', '2027-02'])
  for (const d of [0, 7, 14, 21, 28]) expect(read[plusDays(DAY0, d)], `"Weekly vital signs" beside "Daily Symptom A" on day ${d}`).toBe(2)
  expect(read, '"Weekly vital signs" falls on days 0, 7, 14, 21, 28 and 35, beside the other series').toEqual(expected)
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
  judgedFrom('T090')
  test.setTimeout(120_000)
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
  const months = ['2026-12', '2027-01']
  const planned = (days: number[]) => Object.fromEntries(days.map((d) => [plusDays(today, d), 1]))
  expect(await agendaCounts(team.app, before.trialIdentifier, months, today), 'precondition: Patient D is planned weekly from the activation day').toEqual(planned([0, 7, 14, 21]))

  expect(await dsl.developer.provisionProgramTemplate(followUp('AURORA-2 Follow-up', module, weekly(module, 14, { lasts: 28 }), key, name)), 'the template is changed to every two weeks').toBeNull()
  expect(await agendaCounts(team.app, before.trialIdentifier, months, today), 'what is planned for Patient D still follows the weekly questionnaire').toEqual(planned([0, 7, 14, 21]))
  expect(await team.app.activateProgram(after.trialIdentifier, name)).toBeNull()
  expect(await agendaCounts(team.app, after.trialIdentifier, months, today), 'a patient activated after the change follows the two-week questionnaire').toEqual(planned([0, 14]))
})
