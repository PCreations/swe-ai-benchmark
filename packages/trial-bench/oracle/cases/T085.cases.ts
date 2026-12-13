import type { Dsl, PlacedRequest } from '../dsl'
import { test, expect } from '../fixed'
import { fold, plusDays, pose, qolPatient, QOL_PROGRAM, sameInstant, zonedInstant } from './given'

const NOW = '2026-12-01T12:00:00Z'
const DAY0 = '2027-01-11'

async function requestOn(dsl: Dsl, trialIdentifier: string, occurrenceName: string, date: string): Promise<PlacedRequest> {
  const placed = (await dsl.developer.patientControlPoints(trialIdentifier)).filter((p) => p.date === date && fold(p.occurrenceName ?? '') === fold(occurrenceName))
  expect(placed.length, `one "${occurrenceName}" on ${date}, read ${JSON.stringify(placed)}`).toBe(1)
  expect(placed[0].requests.length, `"${occurrenceName}" carries requests, read ${JSON.stringify(placed[0])}`).toBeGreaterThan(0)
  return placed[0].requests[0]
}

test('T085 AC1 The program\'s time zone', async ({ dsl }) => {
  const program = await dsl.developer.programTemplate(QOL_PROGRAM)
  expect(program, 'the reference program is in the library').not.toBeNull()
  expect(program!.timeZone, 'its time zone is America/Los_Angeles').toBe('America/Los_Angeles')
})

test('T085 AC2 An opening time of day in the program\'s time zone', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  // the patient's organization keeps the default Timezone Europe/Paris, which its care pathway takes at activation
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, DAY0)
  const request = await requestOn(dsl, patient.trialIdentifier, 'Daily Symptom A', DAY0)
  const expected = zonedInstant(DAY0, '10:00', 'America/Los_Angeles')
  expect(request.opensOn, 'it opens on day 0').toBe(DAY0)
  expect(sameInstant(request.opensAt, expected), `it opens at 10:00 in America/Los_Angeles (${expected}), read ${request.opensAt}`).toBe(true)
  expect(sameInstant(request.opensAt, zonedInstant(DAY0, '10:00', 'UTC')), 'not at 10:00 UTC').toBe(false)
  expect(sameInstant(request.opensAt, zonedInstant(DAY0, '10:00', 'Europe/Paris')), 'not at 10:00 in Europe/Paris').toBe(false)
})

test('T085 AC3 No closing time of day', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, DAY0)
  // the windows whose closing is a day of their own: the "Month 12" offset closing and the last "Daily Symptom A", which has no next occurrence
  const month12 = await requestOn(dsl, patient.trialIdentifier, 'Month 12', plusDays(DAY0, 360))
  const lastDaily = await requestOn(dsl, patient.trialIdentifier, 'Daily Symptom A', plusDays(DAY0, 35))
  for (const [what, request] of [['Month 12', month12], ['the last Daily Symptom A', lastDaily]] as const) {
    expect(request.closesOn, `${what}: its closing is a day, read ${JSON.stringify(request)}`).not.toBeNull()
    expect(request.closingTime, `${what}: with no time of day, read ${JSON.stringify(request)}`).toBeNull()
  }
})
