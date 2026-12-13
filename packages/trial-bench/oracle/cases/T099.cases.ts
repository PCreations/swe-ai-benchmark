import type { CorrectionImpactKind, Dsl, Practitioner } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import {
  cancelEventOn,
  closeAfter,
  closeAtNext,
  countOf,
  type Engine,
  type EngineControlPoint,
  engineFollowing,
  engineRequest,
  holds,
  journalAt,
  messagesToPatient,
  openEventOn,
  parisAt,
  plusDays,
  pose,
  practitionerOnNewDevice,
  TREATMENT_INFUSION,
} from './given'

// The monitoring is seen through what reaches the patient (messages sent when a questionnaire opens, T087) and the Journal (T092). Windows
// open at 10:00 (Europe/Paris, the template's and the patient's time zone) on the control point day.

/** A patient following a template of its own with these control points around the treatment infusion, the clock set to `now`, the infusion posed on `anchor`. */
async function monitored(dsl: Dsl, fixed: Fixed, now: string, anchor: string, points: (modules: string[]) => EngineControlPoint[], options: { count?: number; signedIn?: boolean } = {}): Promise<Engine> {
  await fixed.clock.set(now)
  const g = await engineFollowing(dsl, fixed, points, options)
  await pose(g.team.app, g.id, anchor)
  return g
}

/** Opens the patient's agenda on `app`, the event of `day` in edit mode, sets these values and triggers apply without answering what follows. */
async function correct(app: Practitioner, g: Engine, day: string, values: { day?: string; start?: string; end?: string; description?: string }): Promise<void> {
  await app.openPatient(g.id)
  await app.openAgenda()
  await openEventOn(app, day)
  await app.startEditingEvent()
  await app.fillEventEdit(values)
  await app.triggerEventEditApply()
}

/** The event cards of `day` in the patient's agenda, read on a new device signed in as the practitioner. */
async function cardsElsewhere(dsl: Dsl, g: Engine, day: string) {
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openAgenda()
  await app.showAgendaMonth(day.slice(0, 7))
  return (await app.agenda()).cards.filter((c) => c.day === day)
}

const kinds = (impacts: { kind: CorrectionImpactKind }[] | undefined) => (impacts ?? []).map((i) => i.kind)

// AC1, AC2: the infusion of day X anchors one questionnaire two days after it, still pending; the correction moves the infusion one day later.
const X = '2027-01-11'
const day = (n: number) => plusDays(X, n)
const at = (n: number, time = '10:05') => parisAt(day(n), time)
const T0 = parisAt(day(-3), '08:00')
const dPlus2 = ([m]: string[]): EngineControlPoint[] => [{ offset: 2, requests: [engineRequest(m)] }]

test('T099 AC1 Impacts listed before saving', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await monitored(dsl, fixed, T0, X, dPlus2)
  await correct(g.team.app, g, X, { day: day(1) })
  const impacts = await g.team.app.correctionImpacts()
  expect(impacts, 'a confirmation lists the impacts of the correction').not.toBeNull()
  expect(kinds(impacts?.impacts), `it lists the pending questionnaire as moved, read ${JSON.stringify(impacts?.impacts)}`).toContain('moved')
  expect((await cardsElsewhere(dsl, g, X)).length, 'nothing is saved until I confirm: the event is still on its day').toBe(1)
})

test('T099 AC2 Confirm or go back (confirm)', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const g = await monitored(dsl, fixed, T0, X, dPlus2)
  await correct(g.team.app, g, X, { day: day(1) })
  expect(await g.team.app.correctionImpacts(), 'precondition: the impacts are listed').not.toBeNull()
  expect(await g.team.app.confirmCorrectionImpacts(), 'confirming saves the correction').toBeNull()
  expect((await cardsElsewhere(dsl, g, day(1))).length, 'the event is on its corrected day').toBe(1)
  await fixed.clock.set(at(2))
  expect(await messagesToPatient(fixed, g, T0, at(2)), 'the monitoring applies the move: nothing opens on the former day').toEqual([])
  await fixed.clock.set(at(3))
  expect((await messagesToPatient(fixed, g, at(2), at(3))).length, 'the questionnaire opens on its new day').toBeGreaterThan(0)
})

test('T099 AC2 Confirm or go back (go back)', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const g = await monitored(dsl, fixed, T0, X, dPlus2)
  await correct(g.team.app, g, X, { day: day(1) })
  expect(await g.team.app.correctionImpacts(), 'precondition: the impacts are listed').not.toBeNull()
  await g.team.app.goBackFromCorrectionImpacts()
  expect(await g.team.app.correctionImpacts(), 'the confirmation is left').toBeNull()
  expect((await g.team.app.eventEdit())?.day, 'my edits stay in the form').toBe(day(1))
  expect((await cardsElsewhere(dsl, g, X)).length, 'the event stays unchanged').toBe(1)
  await fixed.clock.set(at(2))
  expect((await messagesToPatient(fixed, g, T0, at(2))).length, 'its questionnaire stays unchanged: it opens on its day').toBeGreaterThan(0)
})

test('T099 AC3 No impact, no confirmation', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await monitored(dsl, fixed, T0, X, dPlus2)
  await pose(g.team.app, g.id, day(5), 'surgery', null)
  await correct(g.team.app, g, X, { start: '14:00', end: '16:00', description: 'Cycle 5' })
  expect(await g.team.app.correctionImpacts(), 'changing only the hours and the description asks no confirmation').toBeNull()
  const detail = await g.team.app.eventDetail()
  expect([detail?.time, detail?.description], 'the correction is saved straight away').toEqual(['14:00-16:00', 'Cycle 5'])
  await correct(g.team.app, g, day(5), { day: day(6) })
  expect(await g.team.app.correctionImpacts(), 'moving a surgery, which anchors no questionnaire, asks no confirmation').toBeNull()
  expect((await g.team.app.eventDetail())?.day, 'the correction is saved straight away').toBe(day(6))
})

test('T099 AC4 Correction onto a past day with a window still open', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  // today T at noon; Module A on D+0 (closing the day after), Module B on D+2 (closing two days after); the infusion, planned on T + 5, is
  // corrected onto T - 2: the D+0 window is entirely past, the D+2 one opened this morning
  const T = '2027-01-20'
  const g = await monitored(dsl, fixed, parisAt(T, '12:00'), plusDays(T, 5), ([a, b]) => [
    { offset: 0, requests: [engineRequest(a, { close: closeAfter(1) })] },
    { offset: 2, requests: [engineRequest(b, { close: closeAfter(2) })] },
  ], { count: 2 })
  const [, b] = g.modules
  await correct(g.team.app, g, plusDays(T, 5), { day: plusDays(T, -2) })
  const impacts = (await g.team.app.correctionImpacts())?.impacts ?? []
  const sent = impacts.filter((i) => i.kind === 'sent immediately')
  expect(sent.length, `the confirmation states one questionnaire sent immediately, read ${JSON.stringify(impacts)}`).toBe(1)
  expect(holds(sent[0].text, b) || /D\s*\+\s*2\b/i.test(sent[0].text), `it is the D+2 questionnaire, read "${sent[0].text}"`).toBe(true)
  const past = impacts.filter((i) => i.kind === 'not sent')
  expect(past.length, `it states the questionnaire whose window is already entirely past, which will not be sent, read ${JSON.stringify(impacts)}`).toBe(1)
  expect(!holds(past[0].text, b) && !/D\s*\+\s*2\b/i.test(past[0].text), `it is not the D+2 questionnaire, read "${past[0].text}"`).toBe(true)
})

// AC5: today is 14 October 2026 in the patient's time zone (Europe/Paris). The infusion of 12 October anchors a questionnaire opening that
// day and closing at the next one, at most five days after it; a second infusion is then added by hand.
const TODAY = '2026-10-14'
const atOct = (d: number, time = '10:05') => parisAt(`2026-10-${String(d).padStart(2, '0')}`, time)
const nextOrFive = ([m]: string[]): EngineControlPoint[] => [{ offset: 0, requests: [engineRequest(m, { close: closeAtNext(5) })] }]

/** A signed-in patient following the template, the infusion of 12 October posed, the clock on 14 October at 08:00, the agenda open on a new device. */
async function october(dsl: Dsl, fixed: Fixed): Promise<{ g: Engine; app: Practitioner }> {
  const g = await monitored(dsl, fixed, atOct(10, '08:00'), '2026-10-12', nextOrFive, { signedIn: true })
  await fixed.clock.set(atOct(14, '08:00'))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openAgenda()
  return { g, app }
}

test('T099 AC5 An event added on a past day sets off nothing in the monitoring', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const { g, app } = await october(dsl, fixed)
  const [m] = g.modules
  const added = atOct(14, '08:00')
  expect(await app.addEvent({ day: '2026-10-13', type: TREATMENT_INFUSION }), 'a treatment infusion is added on 13 October, a day already past').toBeNull()
  expect(countOf(await journalAt(dsl, fixed, g.email!, atOct(14)), m), 'the questionnaire of 12 October is still open, alone: its closing is unchanged').toBe(1)
  expect(countOf(await journalAt(dsl, fixed, g.email!, atOct(16)), m), 'it is still open on 16 October, within its five days').toBe(1)
  expect(await messagesToPatient(fixed, g, added, atOct(16)), 'nothing is sent to her for the infusion of 13 October').toEqual([])
  const later = await practitionerOnNewDevice(dsl, g.team.email)
  await later.openPatient(g.id)
  await later.openAgenda()
  const cancelled = atOct(16)
  await cancelEventOn(later, '2026-10-13')
  expect(countOf(await journalAt(dsl, fixed, g.email!, atOct(16, '18:00')), m), 'cancelling it sets off nothing: the questionnaire of 12 October is still open').toBe(1)
  expect(await messagesToPatient(fixed, g, cancelled, atOct(16, '18:00')), 'and nothing is sent to her').toEqual([])
})

test('T099 AC5 An event added on a past day sets off nothing in the monitoring (added today, it is monitored)', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const { g, app } = await october(dsl, fixed)
  const added = atOct(14, '08:00')
  expect(await app.addEvent({ day: TODAY, type: TREATMENT_INFUSION }), 'a treatment infusion is added on 14 October, today').toBeNull()
  await fixed.clock.set(atOct(14))
  expect((await messagesToPatient(fixed, g, added, atOct(14))).length, 'it is monitored like any planned treatment infusion: its questionnaire opens today').toBeGreaterThan(0)
})
