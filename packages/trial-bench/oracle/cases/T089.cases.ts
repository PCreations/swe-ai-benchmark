import type { Dsl, LibraryRequest } from '../dsl'
import { test, expect, judgedFrom, type Fixed } from '../fixed'
import { QOL_FOLLOWUP } from './catalogue'
import { closeAtNext, countOf, engineRequest, engineTemplate, fold, inDays, journalAt, laAt, plusDays, pose, programModule, qolJournalPatient, QOL_PROGRAM } from './given'

const NOW = '2026-12-01T12:00:00Z'
const L = '2027-01-11'
const SYMPTOMS_A = 'Symptom questionnaire A'

// A window is seen through the patient's Journal (T092), which lists a questionnaire while its window is open and no longer once it closed.
// Every window of the reference program opens at 10:00 in America/Los_Angeles. The patient answers nothing.

async function timeline(dsl: Dsl, fixed: Fixed, events: { lymphodepletion?: number[]; infusion?: number[] }) {
  await fixed.clock.set(NOW)
  const given = await qolJournalPatient(dsl, fixed)
  for (const d of events.lymphodepletion ?? []) await pose(given.by.app, given.patient.trialIdentifier, plusDays(L, d), 'cure', 'lymphodepletion')
  for (const d of events.infusion ?? []) await pose(given.by.app, given.patient.trialIdentifier, plusDays(L, d))
  return given
}

async function listedAt(dsl: Dsl, fixed: Fixed, email: string, shift: number, time: string): Promise<number> {
  return countOf(await journalAt(dsl, fixed, email, laAt(plusDays(L, shift), time)), SYMPTOMS_A)
}

test('T089 AC1 The cap closes an occurrence whose next one comes late', async ({ dsl, fixed }) => {
  judgedFrom('T092')
  test.setTimeout(150_000)
  const { email } = await timeline(dsl, fixed, { lymphodepletion: [0], infusion: [20] })
  expect(await listedAt(dsl, fixed, email, 10, '10:05'), 'precondition: the baseline window is open on day L + 10').toBe(1)
  expect(await listedAt(dsl, fixed, email, 12, '10:05'), 'it closed no later than day L + 11, 14 days after its control point date, not waiting for day L + 20').toBe(0)
})

test('T089 AC2 The next opening still closes the window when it comes before the cap', async ({ dsl, fixed }) => {
  judgedFrom('T092')
  test.setTimeout(150_000)
  const { email } = await timeline(dsl, fixed, { lymphodepletion: [0], infusion: [5] })
  expect(await listedAt(dsl, fixed, email, 5, '09:00'), 'the baseline window is open on day L + 5 before "Daily Symptom A" opens').toBe(1)
  expect(await listedAt(dsl, fixed, email, 5, '10:05'), 'it closed when "Daily Symptom A" opened on day L + 5: one questionnaire listed').toBe(1)
})

test('T089 AC3 The cap closes an occurrence with no next one', async ({ dsl, fixed }) => {
  judgedFrom('T092')
  test.setTimeout(150_000)
  const { email } = await timeline(dsl, fixed, { infusion: [0] })
  expect(await listedAt(dsl, fixed, email, 35, '10:05'), 'precondition: the occurrence of day 35 is open').toBe(1)
  expect(await listedAt(dsl, fixed, email, 37, '10:05'), 'it closed no later than day 36').toBe(0)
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
