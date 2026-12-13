import type { EventDetailView, Practitioner } from '../dsl'
import { test, expect, judgedFrom, retiredBy } from '../fixed'
import { agendaWith, cancelEventOn, colleagueOf, fold, isoDayIn, offers, openEventOn, TREATMENT_INFUSION } from './given'

const CURE = { day: '2026-10-14', type: TREATMENT_INFUSION }

/** The card(s) of `day` in the open agenda, moved to that day's month. */
async function cardsOn(app: Practitioner, day: string) {
  await app.showAgendaMonth(day.slice(0, 7))
  return ((await app.agendaCalendar())?.days.find((d) => d.day === day)?.cards ?? [])
}

const cancellations = (detail: EventDetailView | null) => (detail?.history ?? []).filter((e) => e.kind === 'cancellation')

test('T074 AC1 Cancel a planned cure with a note', async ({ dsl, fixed }) => {
  retiredBy('T077')
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const today = isoDayIn(await fixed.clock.now())
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await cancelEventOn(by.app, '2026-10-14', { note: 'Patient hospitalized' })
  const detail = await by.app.eventDetail()
  expect(detail?.cancelled, 'the cure is cancelled').toBe(true)
  const cards = await cardsOn(by.app, '2026-10-14')
  expect(cards.map((c) => c.cancelled), 'it stays on 14 October, identifiable as cancelled').toEqual([true])
  const entries = cancellations(await openEventOn(by.app, '2026-10-14'))
  expect(entries.map((e) => [e.date, e.note]), `its History holds a cancellation dated today with the note, read ${JSON.stringify(entries)}`).toEqual([[today, 'Patient hospitalized']])
  // not observable: the practitioner who cancelled it is recorded but shown nowhere
})

test('T074 AC2 Cancel without a note', async ({ dsl, fixed }) => {
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await cancelEventOn(by.app, '2026-10-14')
  expect((await by.app.eventDetail())?.cancelled, 'the cure is cancelled').toBe(true)
  expect((await cardsOn(by.app, '2026-10-14')).map((c) => c.cancelled), 'it stays on 14 October, identifiable as cancelled').toEqual([true])
})

test('T074 AC2 Cancel without a note (recorded in its History without a note)', async ({ dsl, fixed }) => {
  retiredBy('T077')
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await cancelEventOn(by.app, '2026-10-14')
  const entries = cancellations(await openEventOn(by.app, '2026-10-14'))
  expect(entries.map((e) => e.note), `one cancellation in its History, without a note, read ${JSON.stringify(entries)}`).toEqual([null])
})

test('T074 AC3 A past event that did not take place is cancelled', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const { by, patient } = await agendaWith(dsl, fixed, [{ day: '2026-09-14', type: TREATMENT_INFUSION }])
  await cancelEventOn(by.app, '2026-09-14')
  expect((await by.app.eventDetail())?.cancelled, 'the cure is cancelled').toBe(true)
  expect((await cardsOn(by.app, '2026-09-14')).map((c) => c.cancelled), 'it stays on 14 September').toEqual([true])
  expect((await by.app.requestPatientEvents(patient.trialIdentifier)).map((e) => e.day)).toEqual(['2026-09-14'])
})

test('T074 AC4 A cancellation is not reinstated', async ({ dsl, fixed }) => {
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await cancelEventOn(by.app, '2026-10-14')
  const detail = await openEventOn(by.app, '2026-10-14')
  expect(offers(detail, 'reinstate'), `no action reinstates it, read ${JSON.stringify(detail.actions)}`).toBe(false)
  expect(offers(detail, 'cancel'), `nothing cancels it again either, read ${JSON.stringify(detail.actions)}`).toBe(false)
})

test('T074 AC4 A cancellation is not reinstated ("Schedule again" starts a new event of the same type)', async ({ dsl, fixed }) => {
  judgedFrom('T076')
  const { by, patient } = await agendaWith(dsl, fixed, [CURE])
  await cancelEventOn(by.app, '2026-10-14')
  const detail = await openEventOn(by.app, '2026-10-14')
  expect(offers(detail, 'schedule again'), `"Schedule again" is offered, read ${JSON.stringify(detail.actions)}`).toBe(true)
  await by.app.scheduleEventAgain()
  const form = await by.app.eventAdditionForm()
  expect(form, '"Schedule again" opens the addition of a new event').not.toBeNull()
  expect(fold(form!.type ?? ''), `of the same type, read "${form!.type}"`).toContain(fold(TREATMENT_INFUSION))
  await by.app.leaveEventAddition()
  expect((await by.app.requestPatientEvents(patient.trialIdentifier)).length, 'no event was created by leaving it').toBe(1)
  expect((await openEventOn(by.app, '2026-10-14')).cancelled, 'the cancelled cure stays cancelled').toBe(true)
})

test('T074 AC5 Refuse a cancellation on an event changed meanwhile', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  const { by, patient } = await agendaWith(dsl, fixed, [{ ...CURE, description: 'Cycle 4' }])
  const colleague = await colleagueOf(dsl, fixed, by)
  await openEventOn(by.app, '2026-10-14')
  await by.app.startCancellingEvent()

  await colleague.openPatient(patient.trialIdentifier)
  await colleague.openAgenda()
  await openEventOn(colleague, '2026-10-14')
  await colleague.startEditingEvent()
  await colleague.fillEventEdit({ description: 'Cycle 6' })
  expect(await colleague.applyEventEdit(), "precondition: the colleague's change is applied").toBeNull()

  expect(await by.app.confirmEventCancellation(), 'the cancellation is refused, and I am told the event changed meanwhile').toBeTruthy()
  await by.app.reloadChangedEvent()
  const detail = await by.app.eventDetail()
  expect(detail?.description, 'once reloaded, the event reads as the colleague left it').toBe('Cycle 6')
  expect(detail?.cancelled, 'it is still planned').toBe(false)
})

test('T074 AC6 Go back without cancelling', async ({ dsl, fixed }) => {
  retiredBy('T077')
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await openEventOn(by.app, '2026-10-14')
  await by.app.startCancellingEvent()
  await by.app.writeCancellationNote('Patient hospitalized')
  await by.app.goBackFromCancellation()
  expect(await by.app.eventCancellation(), 'cancel mode is left').toBeNull()
  const detail = await by.app.eventDetail()
  expect(detail, 'the inspector shows it in read mode').not.toBeNull()
  expect(detail?.cancelled, 'the cure is still planned').toBe(false)
  await by.app.startCancellingEvent()
  expect((await by.app.eventCancellation())?.note, 'no note is kept').toBe('')
})

test('T074 AC7 Read a cancelled event', async ({ dsl, fixed }) => {
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await cancelEventOn(by.app, '2026-10-14')
  const detail = await openEventOn(by.app, '2026-10-14')
  expect(detail.cancelled, 'the inspector shows it as cancelled').toBe(true)
  expect(offers(detail, 'cancel'), `Cancel is no longer offered, read ${JSON.stringify(detail.actions)}`).toBe(false)
  expect(offers(detail, 'edit'), `I can still correct it with Edit, read ${JSON.stringify(detail.actions)}`).toBe(true)
})

test('T074 AC7 Read a cancelled event (its History shows the cancellation with its date and the note)', async ({ dsl, fixed }) => {
  retiredBy('T077')
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const today = isoDayIn(await fixed.clock.now())
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await cancelEventOn(by.app, '2026-10-14', { note: 'Patient hospitalized' })
  const entries = cancellations(await openEventOn(by.app, '2026-10-14'))
  expect(entries.map((e) => [e.date, e.note]), `read ${JSON.stringify(entries)}`).toEqual([[today, 'Patient hospitalized']])
})

test('T074 AC8 Correct a cancelled event', async ({ dsl, fixed }) => {
  const { by, patient } = await agendaWith(dsl, fixed, [{ ...CURE, description: 'Cycle 4' }])
  await cancelEventOn(by.app, '2026-10-14')
  await openEventOn(by.app, '2026-10-14')
  await by.app.startEditingEvent()
  await by.app.fillEventEdit({ description: 'Cycle 5' })
  expect(await by.app.applyEventEdit()).toBeNull()
  expect((await by.app.requestPatientEvents(patient.trialIdentifier)).map((e) => e.description), 'the description is corrected').toEqual(['Cycle 5'])
  const detail = await openEventOn(by.app, '2026-10-14')
  expect(detail.description).toBe('Cycle 5')
  expect(detail.cancelled, 'the event stays cancelled').toBe(true)
})

test('T074 AC8 Correct a cancelled event (its History has no new entry)', async ({ dsl, fixed }) => {
  retiredBy('T077')
  const { by } = await agendaWith(dsl, fixed, [{ ...CURE, description: 'Cycle 4' }])
  await cancelEventOn(by.app, '2026-10-14')
  const before = (await openEventOn(by.app, '2026-10-14')).history
  await by.app.startEditingEvent()
  await by.app.fillEventEdit({ description: 'Cycle 5' })
  expect(await by.app.applyEventEdit()).toBeNull()
  expect((await openEventOn(by.app, '2026-10-14')).history, 'its History has no new entry').toEqual(before)
})
