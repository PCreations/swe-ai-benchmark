import type { AgendaCalendarView, Practitioner } from '../dsl'
import { test, expect, retiredBy } from '../fixed'
import { agendaOnNewDevice, agendaWith, cancelEventOn, colleagueOf, eventRef, isoDayIn, offers, openEventOn, rescheduleEventOn, TREATMENT_INFUSION } from './given'

const CURE = { day: '2026-10-14', type: TREATMENT_INFUSION, start: '09:00', end: '12:00' }

async function calendar(app: Practitioner): Promise<AgendaCalendarView> {
  const view = await app.agendaCalendar()
  expect(view, 'the calendar is in view').not.toBeNull()
  return view as AgendaCalendarView
}

const reschedulings = (history: import('../dsl').EventHistoryEntry[] | null) => (history ?? []).filter((e) => e.kind === 'rescheduling')

test('T075 AC1 Reschedule a cure to a later day with a note', async ({ dsl, fixed }) => {
  const { by, patient } = await agendaWith(dsl, fixed, [CURE])
  await rescheduleEventOn(by.app, '2026-10-14', { day: '2026-10-21', note: 'Lab results late' })
  const events = await by.app.requestPatientEvents(patient.trialIdentifier)
  expect(events.map((e) => [e.day, e.start, e.end]), 'the cure is planned on 21 October at 09:00-12:00').toEqual([['2026-10-21', '09:00', '12:00']])
  await by.app.showAgendaMonth('2026-10')
  const cards = (await by.app.agenda()).cards
  expect(cards.map((c) => [c.day, c.time]), 'shown on 21 October only').toEqual([['2026-10-21', '09:00-12:00']])
  // not observable: the practitioner who rescheduled it and the time of the action are recorded but shown nowhere
})

test('T075 AC1 Reschedule a cure to a later day with a note (its History holds the rescheduling)', async ({ dsl, fixed }) => {
  retiredBy('T077')
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const today = isoDayIn(await fixed.clock.now())
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await rescheduleEventOn(by.app, '2026-10-14', { day: '2026-10-21', note: 'Lab results late' })
  const entries = reschedulings((await openEventOn(by.app, '2026-10-21')).history)
  expect(entries, `one rescheduling dated today, from 14 October 09:00-12:00 to 21 October 09:00-12:00, with the note, read ${JSON.stringify(entries)}`).toEqual([
    { kind: 'rescheduling', date: today, former: { day: '2026-10-14', time: '09:00-12:00' }, next: { day: '2026-10-21', time: '09:00-12:00' }, note: 'Lab results late' },
  ])
})

test('T075 AC2 Pick the new day on the calendar', async ({ dsl, fixed }) => {
  const { by, patient } = await agendaWith(dsl, fixed, [CURE])
  await openEventOn(by.app, '2026-10-14')
  await by.app.startReschedulingEvent()
  await by.app.hoverAgendaDay('2026-10-23')
  let view = await calendar(by.app)
  expect(view.ghost?.day, `a ghost card follows the day I hover, read ${JSON.stringify(view.ghost)}`).toBe('2026-10-23')
  const original = view.days.find((d) => d.day === '2026-10-14')?.cards ?? []
  expect(original.map((c) => c.faded), 'the original card stays faded on 14 October').toEqual([true])
  await by.app.clickAgendaDay('2026-10-21')
  view = await calendar(by.app)
  expect(view.pending?.day, `the pending card is placed on 21 October, read ${JSON.stringify(view.pending)}`).toBe('2026-10-21')
  fixed.text.same((await by.app.eventRescheduling())?.confirmLabel, 'Reschedule to Oct 21')
  await by.app.goBackFromRescheduling()
  expect((await by.app.requestPatientEvents(patient.trialIdentifier)).map((e) => e.day), 'the cure is unchanged on 14 October').toEqual(['2026-10-14'])
  view = await calendar(by.app)
  expect([view.pending, view.ghost], 'the preview disappears').toEqual([null, null])
  expect(view.days.flatMap((d) => d.cards.map((c) => [d.day, c.faded])), 'the cure is shown on 14 October, no longer faded').toEqual([['2026-10-14', false]])
})

test('T075 AC3 Only a different and valid slot confirms', async ({ dsl, fixed }) => {
  const { by, patient } = await agendaWith(dsl, fixed, [CURE])
  await openEventOn(by.app, '2026-10-14')
  await by.app.startReschedulingEvent()
  await by.app.fillEventRescheduling({ day: '2026-10-14', start: '09:00', end: '12:00' })
  expect((await by.app.eventRescheduling())?.canConfirm, 'the current slot: I cannot confirm').toBe(false)
  expect(await by.app.confirmEventRescheduling(), 'the current slot: confirming is refused').not.toBeNull()
  await by.app.fillEventRescheduling({ start: '14:00', end: '16:00' })
  const timeOnly = await by.app.eventRescheduling()
  expect(timeOnly?.canConfirm, 'only the time changed: I can confirm').toBe(true)
  expect(timeOnly?.confirmLabel ?? '', `the action names the new time, read "${timeOnly?.confirmLabel}"`).toMatch(/14[:h.]00|2(:00)?\s*pm/i)
  await by.app.fillEventRescheduling({ start: '14:00', end: '13:00' })
  const refusal = await by.app.confirmEventRescheduling()
  expect(refusal, 'an end time earlier than the start time: I cannot confirm').not.toBeNull()
  const messages = [refusal ?? '', ...((await by.app.eventRescheduling())?.messages ?? [])].filter((m) => m.trim() !== '')
  expect(messages.length, 'I am told why').toBeGreaterThan(0)
  expect((await by.app.requestPatientEvents(patient.trialIdentifier)).map((e) => [e.day, e.start, e.end]), 'nothing was rescheduled').toEqual([['2026-10-14', '09:00', '12:00']])
})

test('T075 AC4 A past event is rescheduled to its real day', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const { by, patient } = await agendaWith(dsl, fixed, [{ day: '2026-09-14', type: TREATMENT_INFUSION }])
  await rescheduleEventOn(by.app, '2026-09-14', { day: '2026-09-15' })
  expect((await by.app.requestPatientEvents(patient.trialIdentifier)).map((e) => e.day), 'the cure is planned on 15 September').toEqual(['2026-09-15'])
})

test('T075 AC4 A past event is rescheduled to its real day (its History keeps the former slot)', async ({ dsl, fixed }) => {
  retiredBy('T077')
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const { by } = await agendaWith(dsl, fixed, [{ day: '2026-09-14', type: TREATMENT_INFUSION }])
  await rescheduleEventOn(by.app, '2026-09-14', { day: '2026-09-15' })
  const entries = reschedulings((await openEventOn(by.app, '2026-09-15')).history)
  expect(entries.map((e) => [e.former?.day, e.next?.day, e.note]), `14 September kept as the former slot, without a note, read ${JSON.stringify(entries)}`).toEqual([['2026-09-14', '2026-09-15', null]])
})

test('T075 AC5 A cancelled event cannot be rescheduled', async ({ dsl, fixed }) => {
  const { by, patient } = await agendaWith(dsl, fixed, [CURE])
  await cancelEventOn(by.app, '2026-10-14')
  const detail = await openEventOn(by.app, '2026-10-14')
  expect(offers(detail, 'reschedule'), `no rescheduling is offered, read ${JSON.stringify(detail.actions)}`).toBe(false)
  const direct = await by.app.requestEventRescheduling(patient.trialIdentifier, eventRef('2026-10-14'), { day: '2026-10-21', start: '09:00', end: '12:00' })
  expect(direct, 'a rescheduling addressed directly to it is refused').toBeTruthy()
  expect((await by.app.requestPatientEvents(patient.trialIdentifier)).map((e) => e.day), 'it stays on 14 October').toEqual(['2026-10-14'])
})

test('T075 AC6 Refuse a rescheduling on an event changed meanwhile', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const { by, patient } = await agendaWith(dsl, fixed, [CURE, { day: '2026-10-15', type: TREATMENT_INFUSION, description: 'Cycle 4' }])
  const colleague = await colleagueOf(dsl, fixed, by)
  await colleague.openPatient(patient.trialIdentifier)
  await colleague.openAgenda()

  // a colleague cancels the event I am rescheduling
  await openEventOn(by.app, '2026-10-14')
  await by.app.startReschedulingEvent()
  await by.app.fillEventRescheduling({ day: '2026-10-21' })
  await cancelEventOn(colleague, '2026-10-14')
  expect(await by.app.confirmEventRescheduling(), 'cancelled meanwhile: the rescheduling is refused, and I am told the event changed meanwhile').toBeTruthy()
  await by.app.reloadChangedEvent()
  expect((await by.app.eventDetail())?.cancelled, 'once reloaded, the event reads as cancelled').toBe(true)

  // a colleague changes the event I am rescheduling
  await openEventOn(by.app, '2026-10-15')
  await by.app.startReschedulingEvent()
  await by.app.fillEventRescheduling({ day: '2026-10-22' })
  await openEventOn(colleague, '2026-10-15')
  await colleague.startEditingEvent()
  await colleague.fillEventEdit({ description: 'Cycle 6' })
  expect(await colleague.applyEventEdit(), "precondition: the colleague's change is applied").toBeNull()
  expect(await by.app.confirmEventRescheduling(), 'changed meanwhile: the rescheduling is refused, and I am told the event changed meanwhile').toBeTruthy()
  await by.app.reloadChangedEvent()
  expect((await by.app.eventDetail())?.description, 'once reloaded, the event reads as the colleague left it').toBe('Cycle 6')

  const events = await by.app.requestPatientEvents(patient.trialIdentifier)
  expect(events.map((e) => e.day).sort(), 'neither event was rescheduled').toEqual(['2026-10-14', '2026-10-15'])
})

test('T075 AC7 Read the history of an event rescheduled twice then cancelled', async ({ dsl, fixed }) => {
  retiredBy('T077')
  test.setTimeout(90_000)
  await fixed.clock.set('2026-09-20T08:00:00Z')
  const { by, patient } = await agendaWith(dsl, fixed, [{ day: '2026-10-14', type: TREATMENT_INFUSION }])
  await rescheduleEventOn(by.app, '2026-10-14', { day: '2026-10-16', note: 'Lab results late' })
  await fixed.clock.set('2026-09-25T08:00:00Z')
  let app = await agendaOnNewDevice(dsl, by.email, patient.trialIdentifier)
  await rescheduleEventOn(app, '2026-10-16', { day: '2026-10-17' })
  await fixed.clock.set('2026-09-30T08:00:00Z')
  app = await agendaOnNewDevice(dsl, by.email, patient.trialIdentifier)
  await cancelEventOn(app, '2026-10-17', { note: 'Patient hospitalized' })
  const history = (await openEventOn(app, '2026-10-17')).history ?? []
  expect(
    history.map((e) => [e.kind, e.date, e.former?.day ?? null, e.next?.day ?? null, e.note]),
    `the cancellation first, then the two reschedulings, most recent first, read ${JSON.stringify(history)}`,
  ).toEqual([
    ['cancellation', '2026-09-30', null, null, 'Patient hospitalized'],
    ['rescheduling', '2026-09-25', '2026-10-16', '2026-10-17', null],
    ['rescheduling', '2026-09-20', '2026-10-14', '2026-10-16', 'Lab results late'],
  ])
})
