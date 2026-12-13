import type { Practitioner } from '../dsl'
import { test, expect } from '../fixed'
import { agendaOnNewDevice, agendaWith, cancelEventOn, fold, openEventOn, rescheduleEventOn, TREATMENT_INFUSION } from './given'

const CURE = { day: '2026-10-14', type: TREATMENT_INFUSION, start: '09:00', end: '12:00' }
const REASONS = ['Patient hospitalized', 'Medical contraindication', "Patient's request", 'Organizational issue', 'Other']

const same = (a: string | null | undefined, b: string) => fold(a ?? '') === fold(b)

/** The card(s) of `day` in the open agenda, moved to that day's month. */
async function cardsOn(app: Practitioner, day: string) {
  await app.showAgendaMonth(day.slice(0, 7))
  return (await app.agendaCalendar())?.days.find((d) => d.day === day)?.cards ?? []
}

test('T077 AC1 No history is shown', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set('2026-09-20T08:00:00Z')
  const { by, patient } = await agendaWith(dsl, fixed, [{ day: '2026-10-14', type: TREATMENT_INFUSION }])
  await rescheduleEventOn(by.app, '2026-10-14', { day: '2026-10-16', note: 'Lab results late' })
  await fixed.clock.set('2026-09-25T08:00:00Z')
  let app = await agendaOnNewDevice(dsl, by.email, patient.trialIdentifier)
  await rescheduleEventOn(app, '2026-10-16', { day: '2026-10-17', note: 'Patient absent' })
  await fixed.clock.set('2026-09-30T08:00:00Z')
  app = await agendaOnNewDevice(dsl, by.email, patient.trialIdentifier)
  await cancelEventOn(app, '2026-10-17', { reason: 'Patient hospitalized' })
  const detail = await openEventOn(app, '2026-10-17')
  expect(detail.cancelled, 'I read that it is cancelled').toBe(true)
  fixed.text.same(detail.cancellationReason, 'Patient hospitalized')
  fixed.text.same(detail.lastReschedulingNote, 'Patient absent')
  expect(detail.history, 'no list of its real changes is shown').toBeNull()
})

test('T077 AC2 Cancel a planned cure with a reason', async ({ dsl, fixed }) => {
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await cancelEventOn(by.app, '2026-10-14', { reason: 'Patient hospitalized' })
  const detail = await openEventOn(by.app, '2026-10-14')
  expect(detail.cancelled, 'the inspector shows it as cancelled').toBe(true)
  fixed.text.same(detail.cancellationReason, 'Patient hospitalized')
  expect((await cardsOn(by.app, '2026-10-14')).map((c) => c.cancelled), 'it stays on 14 October, identifiable as cancelled').toEqual([true])
  // not observable: the cancellation date and the practitioner who cancelled it are recorded but shown nowhere since the History went
})

test('T077 AC3 Cancel without a reason', async ({ dsl, fixed }) => {
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await cancelEventOn(by.app, '2026-10-14')
  const detail = await openEventOn(by.app, '2026-10-14')
  expect(detail.cancelled, 'the cure is cancelled').toBe(true)
  expect(detail.cancellationReason, 'without a reason').toBeNull()
  expect((await cardsOn(by.app, '2026-10-14')).map((c) => c.cancelled), 'it stays on 14 October, identifiable as cancelled').toEqual([true])
})

test('T077 AC4 "Other" needs its text', async ({ dsl, fixed }) => {
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await openEventOn(by.app, '2026-10-14')
  await by.app.startCancellingEvent()
  await by.app.pickCancellationReason('Other', '')
  expect((await by.app.eventCancellation())?.canConfirm, '"Other" with an empty text: I cannot confirm').toBe(false)
  expect(await by.app.confirmEventCancellation(), '"Other" with an empty text: confirming is refused').not.toBeNull()
  expect((await by.app.eventCancellation()), 'cancel mode stays open').not.toBeNull()
  await by.app.pickCancellationReason('Other', 'Transport strike')
  expect((await by.app.eventCancellation())?.canConfirm, 'with its text: I can confirm').toBe(true)
  expect(await by.app.confirmEventCancellation()).toBeNull()
  const detail = await openEventOn(by.app, '2026-10-14')
  expect(detail.cancelled).toBe(true)
  fixed.text.same(detail.cancellationReason, 'Transport strike')
})

test('T077 AC5 The free-text note is gone from Cancel', async ({ dsl, fixed }) => {
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await openEventOn(by.app, '2026-10-14')
  await by.app.startCancellingEvent()
  const view = await by.app.eventCancellation()
  expect(view, 'cancel mode is open').not.toBeNull()
  expect(view!.noteOffered, 'no free-text note is offered').toBe(false)
  expect([...view!.reasons].map(fold).sort(), `the reason list, read ${JSON.stringify(view!.reasons)}`).toEqual(REASONS.map(fold).sort())
  await by.app.pickCancellationReason('Other')
  expect((await by.app.eventCancellation())?.otherText.shown, '"Other" comes with its text').toBe(true)
})

test('T077 AC6 Go back without cancelling', async ({ dsl, fixed }) => {
  const { by } = await agendaWith(dsl, fixed, [CURE])
  await openEventOn(by.app, '2026-10-14')
  await by.app.startCancellingEvent()
  await by.app.pickCancellationReason('Patient hospitalized')
  await by.app.goBackFromCancellation()
  expect(await by.app.eventCancellation(), 'cancel mode is left').toBeNull()
  const detail = await by.app.eventDetail()
  expect(detail, 'the inspector shows it in read mode').not.toBeNull()
  expect(detail?.cancelled, 'the cure is still planned').toBe(false)
  await by.app.startCancellingEvent()
  expect((await by.app.eventCancellation())?.reason ?? null, 'no reason is kept').toBeNull()
})

test('T077 AC7 A rescheduling shows its note, not a history entry', async ({ dsl, fixed }) => {
  const { by, patient } = await agendaWith(dsl, fixed, [CURE])
  await rescheduleEventOn(by.app, '2026-10-14', { day: '2026-10-21', note: 'Lab results late' })
  expect((await by.app.requestPatientEvents(patient.trialIdentifier)).map((e) => [e.day, e.start, e.end]), 'rescheduled to 21 October').toEqual([['2026-10-21', '09:00', '12:00']])
  const detail = await openEventOn(by.app, '2026-10-21')
  fixed.text.same(detail.lastReschedulingNote, 'Lab results late')
  expect(detail.history, 'no history entry').toBeNull()
  // not observable: the former slot, the practitioner and the time of the action are recorded but shown nowhere
})

test('T077 AC8 A correction keeps the recorded reason and note', async ({ dsl, fixed }) => {
  const { by } = await agendaWith(dsl, fixed, [{ ...CURE, description: 'Cycle 4' }])
  await cancelEventOn(by.app, '2026-10-14', { reason: 'Patient hospitalized' })
  await openEventOn(by.app, '2026-10-14')
  await by.app.startEditingEvent()
  await by.app.fillEventEdit({ description: 'Cycle 5' })
  expect(await by.app.applyEventEdit()).toBeNull()
  const detail = await openEventOn(by.app, '2026-10-14')
  expect([detail.description, detail.cancelled], 'corrected, and still cancelled').toEqual(['Cycle 5', true])
  expect(same(detail.cancellationReason, 'Patient hospitalized'), `with the reason "Patient hospitalized", read "${detail.cancellationReason}"`).toBe(true)
})

// not observable: T077 AC9 (A cancellation recorded before the change) - a cancellation carrying a free-text note only exists in data
// recorded before this change, which a scenario cannot build once the change is delivered
