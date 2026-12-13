import type { Dsl, EventDeletionRefusalView, Practitioner } from '../dsl'
import { test, retiredBy, expect, type Fixed } from '../fixed'
import {
  agendaControlPointsIn,
  agendaCounts,
  agendaWith,
  cancelEventOn,
  colleagueOf,
  type Engine,
  engineFollowing,
  engineRequest,
  eventTypeLabels,
  expectAgendaStatus,
  messagesToPatient,
  openEventOn,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  TREATMENT_INFUSION,
} from './given'

const CURE = { day: '2026-10-14', type: TREATMENT_INFUSION }

/** The event cards of `day` in the open agenda, moved to that day's month (cancelled ones included). */
async function cardsOn(app: Practitioner, day: string) {
  await app.showAgendaMonth(day.slice(0, 7))
  return (await app.agendaCalendar())?.days.find((d) => d.day === day)?.cards ?? []
}

/**
 * In the open inspector, chooses Delete; when a confirmation opens, confirms it. Returns the refusal then shown (the one shown in place of
 * the confirmation, or after confirming), or null when none is shown.
 */
async function tryDeleting(app: Practitioner): Promise<EventDeletionRefusalView | null> {
  await app.startDeletingEvent()
  if (await app.eventDeletion()) await app.confirmEventDeletion()
  return app.deletionRefusal()
}

test('T097 AC1 Delete an event entered by mistake', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await openEventOn(by.app, CURE.day)
  await by.app.startDeletingEvent()
  expect(await by.app.eventDeletion(), 'a confirmation explains what deleting implies').not.toBeNull()
  expect(await by.app.confirmEventDeletion(), 'the deletion goes through').toBeNull()
  expect(await by.app.eventDetail(), 'the inspector closes').toBeNull()
  expect(await cardsOn(by.app, CURE.day), 'the cure disappears from 14 October').toEqual([])
  // not observable: the cure archived rather than erased - no screen shows archived events
})

test('T097 AC2 Delete a cancelled event entered by mistake', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await cancelEventOn(by.app, CURE.day)
  await openEventOn(by.app, CURE.day)
  await by.app.startDeletingEvent()
  expect(await by.app.confirmEventDeletion(), 'the deletion goes through').toBeNull()
  expect(await cardsOn(by.app, CURE.day), 'no card of it remains on 14 October, cancelled or not').toEqual([])
  const month = (await by.app.agendaCalendar())?.days.flatMap((d) => d.cards) ?? []
  expect(month, 'nor anywhere in the calendar').toEqual([])
  expect(await by.app.eventDetail(), 'nor in the inspector').toBeNull()
})

// The engine scenarios: windows open at 10:00 (Europe/Paris) on the control point day; X is the day of the anchoring treatment infusion.
const X = '2027-01-11'
const day = (n: number) => plusDays(X, n)
const at = (n: number, time = '10:05') => parisAt(day(n), time)

/** Clock three days before X; a patient following a template of its own with these control points; infusion posed on X. */
async function anchored(dsl: Dsl, fixed: Fixed, offsets: number[], options: { signedIn?: boolean } = {}): Promise<Engine> {
  await fixed.clock.set(parisAt(day(-3), '08:00'))
  const g = await engineFollowing(dsl, fixed, ([m]) => offsets.map((offset) => ({ offset, requests: [engineRequest(m)] })), { signedIn: options.signedIn })
  await pose(g.team.app, g.id, X)
  return g
}

/** A patient who answered the questionnaire of the control point of X (window open on day X), the practitioner's agenda then opened on a new device. */
async function answered(dsl: Dsl, fixed: Fixed): Promise<{ g: Engine; app: Practitioner }> {
  const g = await anchored(dsl, fixed, [0, 2], { signedIn: true })
  await fixed.clock.set(at(0))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(g.modules[0]), 'precondition: the patient answers the questionnaire of day X').toBeNull()
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await expectAgendaStatus(app, g.id, X, 'complete', 'precondition: its control point holds the answer')
  return { g, app }
}

test('T097 AC3 A deletion is refused when the patient already answered for the event', async ({ dsl, fixed }) => {
  retiredBy('T102')
  test.setTimeout(180_000)
  const { app } = await answered(dsl, fixed)
  await openEventOn(app, X)
  const refusal = await tryDeleting(app)
  expect(refusal?.message, 'the deletion is refused and I am told why').toBeTruthy()
  expect(refusal?.cancelInsteadOffered, 'I am offered to cancel the cure instead').toBe(true)
  await app.cancelInsteadOfDeleting()
  expect(await app.eventCancellation(), 'which opens the cancellation').not.toBeNull()
  await app.goBackFromCancellation()
  const detail = await openEventOn(app, X)
  expect(detail.cancelled, 'the cure is unchanged: still planned').toBe(false)
  expect(detail.day, 'on its day').toBe(X)
  // not observable: the wording "answers collected from the patient are attached to it" - the ticket gives the idea, not the wording
})

test('T097 AC4 Deleting an anchoring event stops its follow-up', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const g = await anchored(dsl, fixed, [0, 2])
  await g.team.app.openPatient(g.id)
  await g.team.app.openAgenda()
  await openEventOn(g.team.app, X)
  await g.team.app.startDeletingEvent()
  expect(await g.team.app.confirmEventDeletion(), 'the cure is deleted').toBeNull()
  await fixed.clock.set(at(3))
  expect(await messagesToPatient(fixed, g, parisAt(day(-3), '08:00'), at(3)), 'no questionnaire of the deleted cure is sent to the patient').toEqual([])
})

test('T097 AC4 Deleting an anchoring event stops its follow-up (deleted right after its addition)', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  await fixed.clock.set(parisAt(day(-3), '08:00'))
  const g = await engineFollowing(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m)] }])
  await g.team.app.openPatient(g.id)
  await g.team.app.openAgenda()
  expect(await g.team.app.addEvent({ day: X, type: TREATMENT_INFUSION }), 'the cure is added').toBeNull()
  // deleted at once, whether or not the monitoring already processed its planning
  await openEventOn(g.team.app, X)
  await g.team.app.startDeletingEvent()
  expect(await g.team.app.confirmEventDeletion(), 'the cure is deleted').toBeNull()
  await fixed.clock.set(at(1))
  expect(await messagesToPatient(fixed, g, parisAt(day(-3), '08:00'), at(1)), 'its follow-up never reaches the patient').toEqual([])
})

test('T097 AC5 Abandon the deletion', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const { by } = await agendaWith(dsl, fixed, [{ ...CURE, description: 'Cycle 4' }])
  const before = await openEventOn(by.app, CURE.day)
  await by.app.startDeletingEvent()
  expect(await by.app.eventDeletion(), 'precondition: the confirmation is shown').not.toBeNull()
  await by.app.abandonEventDeletion()
  expect(await by.app.eventDeletion(), 'the confirmation is left').toBeNull()
  const detail = await by.app.eventDetail()
  expect(detail, 'the inspector stays open on the cure').not.toBeNull()
  expect([detail?.title, detail?.day, detail?.description, detail?.cancelled], 'the cure is unchanged').toEqual([before.title, before.day, before.description, before.cancelled])
  expect((await cardsOn(by.app, CURE.day)).length, 'it is still in the agenda').toBe(1)
})

test('T097 AC6 Refuse a deletion on an event changed meanwhile', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const { by, patient } = await agendaWith(dsl, fixed, [{ ...CURE, description: 'Cycle 4' }])
  const colleague = await colleagueOf(dsl, fixed, by)
  await openEventOn(by.app, CURE.day)

  await colleague.openPatient(patient.trialIdentifier)
  await colleague.openAgenda()
  await openEventOn(colleague, CURE.day)
  await colleague.startEditingEvent()
  await colleague.fillEventEdit({ description: 'Cycle 6' })
  expect(await colleague.applyEventEdit(), "precondition: the colleague's change is applied").toBeNull()

  await by.app.startDeletingEvent()
  const refused = (await by.app.eventDeletion()) ? await by.app.confirmEventDeletion() : ((await by.app.deletionRefusal())?.message ?? null)
  expect(refused, 'the deletion is refused, and I am told the event changed meanwhile').toBeTruthy()
  await by.app.reloadChangedEvent()
  const detail = await by.app.eventDetail()
  expect(detail?.description, 'once reloaded, the event reads as the colleague left it').toBe('Cycle 6')
  expect((await cardsOn(by.app, CURE.day)).length, 'it is still in the agenda').toBe(1)
})

test('T097 AC7 Delete is reached from the menu of a planned or a cancelled event', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const { surgery } = await eventTypeLabels(dsl)
  const { by } = await agendaWith(dsl, fixed, [CURE, { day: '2026-10-21', type: surgery }])
  await cancelEventOn(by.app, '2026-10-21')
  for (const day of [CURE.day, '2026-10-21']) {
    const actions = (await openEventOn(by.app, day)).actions
    const inMenu = (kind: string) => actions.some((a) => a.kind === kind && a.inMenu)
    expect(inMenu('delete') && inMenu('edit'), `the event of ${day} offers "Delete" in its "more actions" menu, beside Edit, read ${JSON.stringify(actions)}`).toBe(true)
  }
})

test('T097 AC8 Deleting an event archives its control points', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await anchored(dsl, fixed, [0, 3])
  expect(await agendaCounts(g.team.app, g.id, [X.slice(0, 7)], day(3)), 'precondition: the cure anchors control points on its day and three days later').toEqual({ [X]: 1, [day(3)]: 1 })
  await openEventOn(g.team.app, X)
  await g.team.app.startDeletingEvent()
  expect(await g.team.app.confirmEventDeletion(), 'the cure is deleted').toBeNull()
  await expect
    .poll(async () => (await agendaControlPointsIn(g.team.app, g.id, X.slice(0, 7))).map((p) => p.day), { message: 'its control points leave the agenda with it', timeout: 30_000 })
    .toEqual([])
  // not observable: the control points archived rather than erased - no screen shows archived control points
})

test('T097 AC9 An answered control point still takes the event\'s status when the event is cancelled', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const { g, app } = await answered(dsl, fixed)
  await cancelEventOn(app, X)
  await expectAgendaStatus(app, g.id, X, 'canceled', 'the answered control point is marked canceled')
  // not observable: the collected answer staying unchanged and in use - first shown by the evaluations (T128-T132)
})

test('T097 AC10 An event holding an answered control point is not deleted', async ({ dsl, fixed }) => {
  retiredBy('T102')
  test.setTimeout(180_000)
  const { g, app } = await answered(dsl, fixed)
  await openEventOn(app, X)
  const refusal = await tryDeleting(app)
  expect(refusal?.message, 'the deletion is refused').toBeTruthy()
  expect(refusal?.cancelInsteadOffered, 'I am offered to cancel the cure instead').toBe(true)
  const detail = await openEventOn(app, X)
  expect([detail.day, detail.cancelled], 'the cure stays unchanged').toEqual([X, false])
  await expectAgendaStatus(app, g.id, X, 'complete', 'the control point and its answer stay unchanged: it still reads complete')
})
