import type { Dsl } from '../dsl'
import { test, expect, judgedFrom, retiredBy, type Fixed } from '../fixed'
import {
  closeAtNext,
  countOf,
  engineFollowing,
  engineRequest,
  engineTemplate,
  journalAt,
  laAt,
  parisAt,
  plusDays,
  pose,
  practitionerOnNewDevice,
  programModule,
  qolJournalPatient,
} from './given'

// A window is seen through the patient's Journal (T092), which lists a questionnaire while its window is open and no longer once it closed:
// the scenarios count the Journal's entries of one Module before and after the instant a window should close. Every window of the reference
// program opens at 10:00 in America/Los_Angeles. The patient answers nothing.
const NOW = '2026-12-01T12:00:00Z'
const L = '2027-01-11'
const SYMPTOMS_A = 'Symptom questionnaire A'
const SYMPTOMS_B = 'Symptom questionnaire B'

/** A reference-program patient with these events posed (lymphodepletion cures and treatment infusions, as day shifts from L). */
async function timeline(dsl: Dsl, fixed: Fixed, events: { lymphodepletion?: number[]; infusion?: number[] }) {
  await fixed.clock.set(NOW)
  const given = await qolJournalPatient(dsl, fixed)
  for (const d of events.lymphodepletion ?? []) await pose(given.by.app, given.patient.trialIdentifier, plusDays(L, d), 'cure', 'lymphodepletion')
  for (const d of events.infusion ?? []) await pose(given.by.app, given.patient.trialIdentifier, plusDays(L, d))
  return given
}

/** The number of Journal entries of `module` at the local time `time` (America/Los_Angeles) of day L + `shift`. */
async function listedAt(dsl: Dsl, fixed: Fixed, email: string, module: string, shift: number, time: string): Promise<number> {
  return countOf(await journalAt(dsl, fixed, email, laAt(plusDays(L, shift), time)), module)
}

test('T084 AC1 Each occurrence of a daily series closes when the next one opens', async ({ dsl, fixed }) => {
  judgedFrom('T092')
  test.setTimeout(150_000)
  const { email } = await timeline(dsl, fixed, { infusion: [0] })
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_A, 4, '09:00'), 'before day 4 opens, the occurrence of day 3 is open').toBe(1)
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_A, 4, '10:05'), 'once the occurrence of day 4 opened, the occurrence of day 3 is closed: one questionnaire listed').toBe(1)
})

test('T084 AC2 The next occurrence is looked up across scenarios', async ({ dsl, fixed }) => {
  judgedFrom('T092')
  test.setTimeout(150_000)
  const { email } = await timeline(dsl, fixed, { lymphodepletion: [0], infusion: [5] })
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_A, -6, '10:05'), 'the baseline window is not open on day L - 6').toBe(0)
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_A, -5, '10:05'), 'it opens on day L - 5').toBe(1)
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_A, 5, '09:00'), 'it is still open on day L + 5 before "Daily Symptom A" opens').toBe(1)
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_A, 5, '10:05'), 'it closed when "Daily Symptom A" opened on day L + 5: one questionnaire listed').toBe(1)
})

test('T084 AC2 The next occurrence is looked up across scenarios (however far it is)', async ({ dsl, fixed }) => {
  retiredBy('T089')
  judgedFrom('T092')
  test.setTimeout(150_000)
  const { email } = await timeline(dsl, fixed, { lymphodepletion: [0], infusion: [20] })
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_A, 12, '10:05'), 'past its fallback (day L + 11), the baseline window stays open since a next occurrence exists').toBe(1)
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_A, 20, '10:05'), 'it closed when "Daily Symptom A" opened on day L + 20').toBe(1)
})

test('T084 AC3 The last occurrence of a series closes at the next one of another scenario', async ({ dsl, fixed }) => {
  judgedFrom('T092')
  test.setTimeout(150_000)
  const { email } = await timeline(dsl, fixed, { infusion: [0] })
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_B, 90, '09:00'), 'the occurrence of day 85 is open on day 90 before "Month 3" opens').toBe(1)
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_B, 90, '10:05'), 'it closed when Symptom questionnaire B of "Month 3" opened: one questionnaire listed').toBe(1)
})

test('T084 AC4 Fallback for the last occurrence', async ({ dsl, fixed }) => {
  judgedFrom('T092')
  test.setTimeout(150_000)
  const { email } = await timeline(dsl, fixed, { infusion: [0] })
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_A, 35, '10:05'), 'precondition: the occurrence of day 35 is open').toBe(1)
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_A, 37, '10:05'), 'it closed on day 36, its fallback of 1 day').toBe(0)
})

test('T084 AC4 Fallback for the last occurrence (baseline with no next occurrence)', async ({ dsl, fixed }) => {
  judgedFrom('T092')
  test.setTimeout(150_000)
  const { email } = await timeline(dsl, fixed, { lymphodepletion: [0] })
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_A, 10, '10:05'), 'the baseline window is still open on day L + 10').toBe(1)
  expect(await listedAt(dsl, fixed, email, SYMPTOMS_A, 12, '10:05'), 'it closed on day L + 11, its fallback of 14 days after its control point date').toBe(0)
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
  judgedFrom('T092')
  test.setTimeout(180_000)
  const S = L
  await fixed.clock.set(parisAt(plusDays(S, -1), '08:00'))
  const g = await engineFollowing(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAtNext(null) })] }], {
    signedIn: true,
    anchor: { eventType: 'surgery', subType: null },
  })
  const [module] = g.modules
  await pose(g.team.app, g.id, S, 'surgery', null)
  expect(countOf(await journalAt(dsl, fixed, g.email!, parisAt(plusDays(S, 5), '10:05')), module), 'with no next occurrence and no fallback, the window stays open').toBe(1)
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await pose(app, g.id, plusDays(S, 10), 'surgery', null)
  expect(countOf(await journalAt(dsl, fixed, g.email!, parisAt(plusDays(S, 9), '10:05')), module), 'a next opening is now planned: the window is still open until it comes').toBe(1)
  expect(countOf(await journalAt(dsl, fixed, g.email!, parisAt(plusDays(S, 10), '10:05')), module), 'the window closed when that opening came: one questionnaire listed').toBe(1)
})
