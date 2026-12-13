import type { Dsl, LibraryRequest, PlacedRequest } from '../dsl'
import { test, expect } from '../fixed'
import { QOL_FOLLOWUP } from './catalogue'
import { closeAtNext, engineRequest, engineTemplate, fold, inDays, plusDays, pose, programModule, qolPatient, QOL_PROGRAM } from './given'

const NOW = '2026-12-01T12:00:00Z'
const L = '2027-01-11'
const SYMPTOMS_A = 'Symptom questionnaire A'

async function requestOn(dsl: Dsl, trialIdentifier: string, occurrenceName: string, date: string, module: string): Promise<PlacedRequest> {
  const placed = (await dsl.developer.patientControlPoints(trialIdentifier)).filter((p) => p.date === date && fold(p.occurrenceName ?? '') === fold(occurrenceName))
  const requests = placed.flatMap((p) => p.requests).filter((r) => fold(r.module) === fold(module))
  expect(requests.length, `one request on ${module} of "${occurrenceName}" on ${date}, read ${JSON.stringify(placed)}`).toBe(1)
  return requests[0]
}

test('T089 AC1 The cap closes an occurrence whose next one comes late', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L, 'cure', 'lymphodepletion')
  await pose(by.app, patient.trialIdentifier, plusDays(L, 20))
  const baseline = await requestOn(dsl, patient.trialIdentifier, 'Baseline assessment set', plusDays(L, -3), SYMPTOMS_A)
  expect(baseline.closesOn, `it closes on day L + 11, 14 days after its control point date, no longer on day L + 20, read ${JSON.stringify(baseline)}`).toBe(plusDays(L, 11))
})

test('T089 AC2 The next opening still closes the window when it comes before the cap', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L, 'cure', 'lymphodepletion')
  await pose(by.app, patient.trialIdentifier, plusDays(L, 5))
  const baseline = await requestOn(dsl, patient.trialIdentifier, 'Baseline assessment set', plusDays(L, -3), SYMPTOMS_A)
  expect(baseline.closesOn, `it stays open until "Daily Symptom A" opens on day L + 5, read ${JSON.stringify(baseline)}`).toBe(plusDays(L, 5))
})

test('T089 AC3 The cap closes an occurrence with no next one', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set(NOW)
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, L)
  const day35 = await requestOn(dsl, patient.trialIdentifier, 'Daily Symptom A', plusDays(L, 35), SYMPTOMS_A)
  expect(day35.closesOn, `the occurrence of day 35 closes no later than day 36, read ${JSON.stringify(day35)}`).not.toBeNull()
  expect(day35.closesOn! <= plusDays(L, 36), `the occurrence of day 35 closes no later than day 36, read ${JSON.stringify(day35)}`).toBe(true)
})

test('T089 AC4 The bound is mandatory', async ({ dsl }) => {
  const module = await programModule(dsl)
  const unbounded = engineTemplate('Open until next', [{ offset: 0, requests: [engineRequest(module, { close: closeAtNext(null) })] }])
  expect(await dsl.developer.provisionProgramTemplate(unbounded), 'a window closing at the next occurrence without an "at most" bound is refused').toBeTruthy()
  expect(await dsl.developer.programTemplate(unbounded.name), 'no Program Template is added').toBeNull()
  const bounded = engineTemplate('Open until next', [{ offset: 0, requests: [engineRequest(module, { close: closeAtNext(3) })] }])
  expect(await dsl.developer.provisionProgramTemplate(bounded), 'the same window with its bound is accepted').toBeNull()
})

test('T089 AC5 The seeded program carries caps without re-seeding', async ({ dsl }) => {
  const before = await dsl.developer.programTemplate(QOL_PROGRAM)
  expect(before, 'the reference program is in the library').not.toBeNull()
  for (const expected of QOL_FOLLOWUP.scenarios) {
    const scenario = before!.scenarios.find((s) => fold(s.name) === fold(expected.name))
    expect(scenario, `scenario "${expected.name}" is held`).toBeTruthy()
    expected.steps.forEach((step, i) => {
      const held = scenario!.steps[i]
      const pairs: [LibraryRequest[], { atNextAtMost: number } | { offset: number }][] =
        step.kind === 'explicit'
          ? step.controlPoints.map((p, j) => [held?.kind === 'explicit' ? (held.controlPoints[j]?.requests ?? []) : [], p.close])
          : [[held?.kind === 'periodic' ? held.controlPoint.requests : [], step.close]]
      for (const [requests, close] of pairs) {
        if (!('atNextAtMost' in close)) continue
        for (const r of requests) {
          const at = `${expected.name}, step ${i + 1}, ${r.module}`
          expect(r.window.close.kind, `${at}: closes at the next occurrence`).toBe('at next')
          const cap = r.window.close.kind === 'at next' ? inDays(r.window.close.atMost) : null
          expect(cap, `${at}: carries its "at most ${close.atNextAtMost} days" as its cap, read ${JSON.stringify(r.window.close)}`).toBe(close.atNextAtMost)
        }
        expect(requests.length, `${expected.name}, step ${i + 1}: its requests are held`).toBeGreaterThan(0)
      }
    })
  }
  expect(await dsl.developer.runSeed(), 'seeding again succeeds').toBeNull()
  expect(await dsl.developer.programTemplate(QOL_PROGRAM), 'seeding again leaves the library unchanged').toEqual(before)
})

// not observable: T089 AC6 (A template provisioned without a bound before the change can no longer be activated) - from this change on
// such a template is refused at provisioning, so it only exists in data provisioned before the change
