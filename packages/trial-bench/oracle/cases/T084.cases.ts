import type { Dsl, PlacedRequest } from '../dsl'
import { test, expect, retiredBy } from '../fixed'
import { closeAtNext, engineRequest, engineTemplate, engineTrial, fold, followingPatient, plusDays, pose, programModule, qolPatient } from './given'

const NOW = '2026-12-01T12:00:00Z'
const L = '2027-01-11'
const SYMPTOMS_A = 'Symptom questionnaire A'
const SYMPTOMS_B = 'Symptom questionnaire B'

/** The request on `module` of the control point the engine placed on `date` with this occurrence name (null: none), for the patient. */
async function requestOn(dsl: Dsl, trialIdentifier: string, occurrenceName: string | null, date: string, module: string): Promise<PlacedRequest> {
  const placed = (await dsl.developer.patientControlPoints(trialIdentifier)).filter(
    (p) => p.date === date && fold(p.occurrenceName ?? '') === fold(occurrenceName ?? ''),
  )
  const requests = placed.flatMap((p) => p.requests).filter((r) => fold(r.module) === fold(module))
  expect(requests.length, `one request on ${module} of "${occurrenceName}" on ${date}, read ${JSON.stringify(placed)}`).toBe(1)
  return requests[0]
}

test('T084 AC1 Each occurrence of a daily series closes when the next one opens', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L)
  const day3 = await requestOn(dsl, patient.trialIdentifier, 'Daily Symptom A', plusDays(L, 3), SYMPTOMS_A)
  const day4 = await requestOn(dsl, patient.trialIdentifier, 'Daily Symptom A', plusDays(L, 4), SYMPTOMS_A)
  expect(day4.opensOn, 'precondition: the occurrence of day 4 opens on day 4').toBe(plusDays(L, 4))
  expect(day3.closesOn, `the occurrence of day 3 stays open until the occurrence of day 4 opens, read ${JSON.stringify(day3)}`).toBe(day4.opensOn)
})

test('T084 AC2 The next occurrence is looked up across scenarios', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L, 'cure', 'lymphodepletion')
  await pose(by.app, patient.trialIdentifier, plusDays(L, 5))
  const baseline = await requestOn(dsl, patient.trialIdentifier, 'Baseline assessment set', plusDays(L, -3), SYMPTOMS_A)
  expect(baseline.opensOn, 'it opens on day L - 5').toBe(plusDays(L, -5))
  expect(baseline.closesOn, `it stays open until "Daily Symptom A" opens on day L + 5, read ${JSON.stringify(baseline)}`).toBe(plusDays(L, 5))
})

test('T084 AC2 The next occurrence is looked up across scenarios (however far it is)', async ({ dsl, fixed }) => {
  retiredBy('T089')
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L, 'cure', 'lymphodepletion')
  await pose(by.app, patient.trialIdentifier, plusDays(L, 20))
  const baseline = await requestOn(dsl, patient.trialIdentifier, 'Baseline assessment set', plusDays(L, -3), SYMPTOMS_A)
  expect(baseline.closesOn, `it stays open until "Daily Symptom A" opens on day L + 20, the fallback not applying, read ${JSON.stringify(baseline)}`).toBe(plusDays(L, 20))
})

test('T084 AC3 The last occurrence of a series closes at the next one of another scenario', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L)
  const month3 = await requestOn(dsl, patient.trialIdentifier, 'Month 3', plusDays(L, 90), SYMPTOMS_B)
  expect(month3.opensOn, 'precondition: Symptom questionnaire B of "Month 3" opens on day 90').toBe(plusDays(L, 90))
  const day85 = await requestOn(dsl, patient.trialIdentifier, 'Weekly Symptom B', plusDays(L, 85), SYMPTOMS_B)
  expect(day85.closesOn, `the occurrence of day 85 stays open until "Month 3" opens on day 90, read ${JSON.stringify(day85)}`).toBe(plusDays(L, 90))
})

test('T084 AC4 Fallback for the last occurrence', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L)
  const day35 = await requestOn(dsl, patient.trialIdentifier, 'Daily Symptom A', plusDays(L, 35), SYMPTOMS_A)
  expect(day35.closesOn, `the occurrence of day 35 closes on day 36, read ${JSON.stringify(day35)}`).toBe(plusDays(L, 36))
})

test('T084 AC4 Fallback for the last occurrence (baseline with no next occurrence)', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L, 'cure', 'lymphodepletion')
  const baseline = await requestOn(dsl, patient.trialIdentifier, 'Baseline assessment set', plusDays(L, -3), SYMPTOMS_A)
  expect(baseline.closesOn, `the baseline window closes on day L + 11, 14 days after its control point date, read ${JSON.stringify(baseline)}`).toBe(plusDays(L, 11))
})

test('T084 AC5 The fallback is optional (accepted at provisioning)', async ({ dsl }) => {
  retiredBy('T089')
  const module = await programModule(dsl)
  const template = engineTemplate('Open until next', [{ offset: 0, requests: [engineRequest(module, { close: closeAtNext(null) })] }])
  expect(await dsl.developer.provisionProgramTemplate(template), 'a window closing at the next occurrence without a fallback is accepted').toBeNull()
  const read = await dsl.developer.programTemplate(template.name)
  const step = read?.scenarios[0]?.steps[0]
  const close = step?.kind === 'explicit' ? step.controlPoints[0].requests[0].window.close : null
  expect(close, 'it is held as a closing at the next occurrence with no fallback').toEqual({ kind: 'at next', atMost: null })
})

test('T084 AC5 The fallback is optional (an occurrence with no next one stays open)', async ({ dsl, fixed }) => {
  retiredBy('T089')
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const module = await programModule(dsl)
  const template = engineTemplate('Open until next', [{ offset: 0, requests: [engineRequest(module, { close: closeAtNext(null) })] }], { eventType: 'surgery', subType: null })
  const trial = await engineTrial(dsl, [template])
  const { team, patient } = await followingPatient(dsl, fixed, trial, template.name, { invite: false })
  const S = L
  await pose(team.app, patient.trialIdentifier, S, 'surgery', null)
  const first = async () => {
    const placed = (await dsl.developer.patientControlPoints(patient.trialIdentifier)).filter((p) => p.date === S)
    expect(placed.length, `one control point on ${S}, read ${JSON.stringify(placed)}`).toBe(1)
    return placed[0].requests[0]
  }
  expect((await first()).closesOn, 'the occurrence with no next one has no closing date and stays open').toBeNull()
  await pose(team.app, patient.trialIdentifier, plusDays(S, 10), 'surgery', null)
  expect((await first()).closesOn, 'once a next opening of the same Module is planned, the window closes when it comes').toBe(plusDays(S, 10))
})
