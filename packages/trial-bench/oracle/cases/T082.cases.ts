import type { Dsl, LibraryProgramTemplate, PlacedControlPoint } from '../dsl'
import { test, expect } from '../fixed'
import { QOL_FOLLOWUP } from './catalogue'
import { fold, plusDays, pose, qolPatient, QOL_PROGRAM, TREATMENT_INFUSION } from './given'

const NOW = '2026-12-01T12:00:00Z'
const L = '2027-01-11'
const BASELINE = QOL_FOLLOWUP.scenarios[0].name
const MILESTONES = QOL_FOLLOWUP.scenarios[3].name

/** The control points the engine placed for the patient by the scenario named `scenario`, in date order. */
async function placedBy(dsl: Dsl, trialIdentifier: string, scenario: string): Promise<PlacedControlPoint[]> {
  const placed = await dsl.developer.patientControlPoints(trialIdentifier)
  return placed.filter((p) => fold(p.scenario) === fold(scenario)).sort((a, b) => a.date.localeCompare(b.date))
}

/** The ids the library holds for the control points of the first (explicit) step of the scenario named `scenario` of the reference program, in order. */
async function libraryIds(dsl: Dsl, scenario: string): Promise<string[]> {
  const t = (await dsl.developer.programTemplate(QOL_PROGRAM)) as LibraryProgramTemplate
  expect(t, 'the reference program is in the library').not.toBeNull()
  const step = t.scenarios.find((s) => fold(s.name) === fold(scenario))?.steps[0]
  return step?.kind === 'explicit' ? step.controlPoints.map((p) => p.id) : []
}

const show = (points: PlacedControlPoint[]) => JSON.stringify(points.map((p) => [p.controlPoint, p.occurrenceName, p.date]))

test('T082 AC1 A control point before its anchor event', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L, 'cure', 'lymphodepletion')
  const placed = await placedBy(dsl, patient.trialIdentifier, BASELINE)
  expect(placed.map((p) => p.date), `one control point, on day L - 3, read ${show(placed)}`).toEqual([plusDays(L, -3)])
  expect(fold(placed[0].occurrenceName ?? ''), 'named "Baseline assessment set"').toBe(fold('Baseline assessment set'))
  expect(placed[0].controlPoint, 'it keeps the stable id of the control point `baseline`').toBe((await libraryIds(dsl, BASELINE))[0])
})

test('T082 AC2 Several control points of one explicit step, each from its own offset', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L)
  const placed = await placedBy(dsl, patient.trialIdentifier, MILESTONES)
  expect(placed.map((p) => p.date), `they fall on days -8, 35, 90, 180, 270 and 360 (m3 on day 90, not 90 days after d35), read ${show(placed)}`).toEqual(
    [-8, 35, 90, 180, 270, 360].map((d) => plusDays(L, d)),
  )
  expect(placed.map((p) => (p.occurrenceName === null ? null : fold(p.occurrenceName))), `each with its own occurrence name, baseline-d0 with none, read ${show(placed)}`).toEqual(
    [null, 'Day +35 assessment set', 'Month 3', 'Month 6', 'Month 9', 'Month 12'].map((n) => (n === null ? null : fold(n))),
  )
  expect(placed.map((p) => p.controlPoint), `each with its own id, read ${show(placed)}`).toEqual(await libraryIds(dsl, MILESTONES))
})

test('T082 AC3 A scenario placed once per anchoring event', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L, 'cure', 'lymphodepletion')
  await pose(by.app, patient.trialIdentifier, plusDays(L, 30), 'cure', 'lymphodepletion')
  const placed = await placedBy(dsl, patient.trialIdentifier, BASELINE)
  expect(placed.map((p) => p.date), `a control point baseline on day -3 and another on day 27, read ${show(placed)}`).toEqual([plusDays(L, -3), plusDays(L, 27)])
  const [id] = await libraryIds(dsl, BASELINE)
  expect(placed.map((p) => p.controlPoint), 'both are the control point `baseline`').toEqual([id, id])
})

test('T082 AC4 No anchoring event, no control point', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L)
  const all = await dsl.developer.patientControlPoints(patient.trialIdentifier)
  expect(all.length, 'precondition: the engine placed the scenarios anchored on the treatment infusion posed').toBeGreaterThan(0)
  const placed = await placedBy(dsl, patient.trialIdentifier, BASELINE)
  expect(placed, `the scenario baseline places none, read ${show(placed)}`).toEqual([])
})

test('T082 AC5 Activation places only what is anchored on posed events, and a later event places the rest', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  expect(await placedBy(dsl, patient.trialIdentifier, BASELINE), 'no control point of the scenario baseline is placed at activation').toEqual([])
  await pose(by.app, patient.trialIdentifier, L, 'cure', 'lymphodepletion')
  const placed = await placedBy(dsl, patient.trialIdentifier, BASELINE)
  expect(placed.map((p) => p.date), `the control point baseline is placed on day L - 3, read ${show(placed)}`).toEqual([plusDays(L, -3)])
  expect(placed[0].requests.map((r) => fold(r.module)), 'with the requests it carries').toEqual(['Symptom questionnaire A', 'Vital signs'].map(fold))
})

test('T082 AC6 An event recorded with the anchor\'s sub-type anchors the scenario', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await by.app.openPatient(patient.trialIdentifier)
  await by.app.openAgenda()
  expect(await by.app.addEvent({ day: L, type: TREATMENT_INFUSION }), 'the treatment infusion is added to the agenda').toBeNull()
  const placed = await placedBy(dsl, patient.trialIdentifier, MILESTONES)
  expect(placed.map((p) => p.date), `the scenario milestones places its control points from day 0, read ${show(placed)}`).toEqual(
    [-8, 35, 90, 180, 270, 360].map((d) => plusDays(L, d)),
  )
})
