import { test, expect, judgedFrom } from '../fixed'
import {
  agendaControlPointsIn,
  agendaCounts,
  countOf,
  countsIn,
  journalAt,
  laAt,
  plusDays,
  pose,
  qolCountsFor,
  qolJournalPatient,
  qolPatient,
  TREATMENT_INFUSION,
} from './given'

// The engine's placement is seen in the patient's agenda, which shows each control point once on its due day (T090): the scenarios compare
// the number of control points shown per day with what the reference program (catalogue §8.2) places for the events posed.
const NOW = '2026-12-01T12:00:00Z'
const L = '2027-01-11'

// not observable: the id and the occurrence name a placed control point keeps (T082 AC1, AC2) - the agenda shows a control point's day and
// status (T090) and no ticket up to T090 names what else it reads

test('T082 AC1 A control point before its anchor event', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L, 'cure', 'lymphodepletion')
  const months = ['2026-12', '2027-01', '2027-02']
  const read = await agendaCounts(by.app, patient.trialIdentifier, months, plusDays(L, -3))
  expect(read, 'one control point, on day L - 3, and no other').toEqual({ [plusDays(L, -3)]: 1 })
})

test('T082 AC2 Several control points of one explicit step, each from its own offset', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(120_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L)
  const months = [-8, 90, 125, 180, 270, 360].map((d) => plusDays(L, d).slice(0, 7))
  const read = await agendaCounts(by.app, patient.trialIdentifier, months, plusDays(L, -8))
  for (const d of [-8, 90, 180, 270, 360]) expect(read[plusDays(L, d)], `one control point on day ${d}`).toBe(1)
  expect(read[plusDays(L, 125)], 'm3 falls on day 90, not 90 days after d35 (day 125)').toBeUndefined()
  expect(read, 'every day of those months shows what the reference program places').toEqual(countsIn(qolCountsFor({ infusion: [L] }), months))
})

test('T082 AC3 A scenario placed once per anchoring event', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L, 'cure', 'lymphodepletion')
  await pose(by.app, patient.trialIdentifier, plusDays(L, 30), 'cure', 'lymphodepletion')
  const months = ['2026-12', '2027-01', '2027-02', '2027-03']
  const read = await agendaCounts(by.app, patient.trialIdentifier, months, plusDays(L, 27))
  expect(read, 'a control point on day -3 and another on day 27, and no other').toEqual({ [plusDays(L, -3)]: 1, [plusDays(L, 27)]: 1 })
})

test('T082 AC4 No anchoring event, no control point', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L)
  const months = ['2026-12', '2027-01']
  const read = await agendaCounts(by.app, patient.trialIdentifier, months, L)
  expect(read, 'only the scenarios anchored on the treatment infusion are placed: the scenario baseline places none').toEqual(countsIn(qolCountsFor({ infusion: [L] }), months))
})

test('T082 AC5 Activation places only what is anchored on posed events, and a later event places the rest', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  expect(await agendaControlPointsIn(by.app, patient.trialIdentifier, '2027-01'), 'no control point is placed at activation').toEqual([])
  await pose(by.app, patient.trialIdentifier, L, 'cure', 'lymphodepletion')
  const read = await agendaCounts(by.app, patient.trialIdentifier, ['2027-01'], plusDays(L, -3))
  expect(read, 'the control point baseline is placed on day L - 3').toEqual({ [plusDays(L, -3)]: 1 })
})

test('T082 AC5 Activation places only what is anchored on posed events, and a later event places the rest (its requests)', async ({ dsl, fixed }) => {
  judgedFrom('T092')
  test.setTimeout(150_000)
  await fixed.clock.set(NOW)
  const { by, patient, email } = await qolJournalPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L, 'cure', 'lymphodepletion')
  // the requests of baseline open two days before its control point date (day L - 5), at 10:00 in America/Los_Angeles
  const listed = await journalAt(dsl, fixed, email, laAt(plusDays(L, -5), '10:05'))
  expect([countOf(listed, 'Symptom questionnaire A'), countOf(listed, 'Vital signs')], `the control point carries its requests, read ${JSON.stringify(listed)}`).toEqual([1, 1])
})

test('T082 AC6 An event recorded with the anchor\'s sub-type anchors the scenario', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await by.app.openPatient(patient.trialIdentifier)
  await by.app.openAgenda()
  expect(await by.app.addEvent({ day: L, type: TREATMENT_INFUSION }), 'the treatment infusion is added to the agenda').toBeNull()
  const months = ['2027-01', '2027-04']
  const read = await agendaCounts(by.app, patient.trialIdentifier, months, plusDays(L, -8))
  expect(read[plusDays(L, -8)], 'the scenario milestones places baseline-d0 from day 0').toBe(1)
  expect(read[plusDays(L, 90)], 'and Month 3 on day 90').toBe(1)
  expect(read, 'every day of those months shows what the reference program places from day 0').toEqual(countsIn(qolCountsFor({ infusion: [L] }), months))
})
