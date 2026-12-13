import { test, expect } from '../fixed'
import { agendaWith, cancelEventOn, fold, LYMPHODEPLETION, offers, openEventOn, TREATMENT_INFUSION } from './given'

const CANCELLED = { day: '2026-10-14', type: LYMPHODEPLETION, start: '09:00', end: '12:00', description: 'Cycle 2' }

test('T076 AC1 Schedule a cancelled cure again from its prefilled values', async ({ dsl, fixed }) => {
  const { by, patient } = await agendaWith(dsl, fixed, [CANCELLED])
  await cancelEventOn(by.app, '2026-10-14')
  await openEventOn(by.app, '2026-10-14')
  await by.app.scheduleEventAgain()
  const form = await by.app.eventAdditionForm()
  expect(form, 'the add form opens').not.toBeNull()
  expect(fold(form!.type ?? ''), `the type cure with the sub-type lymphodepletion is prefilled, read "${form!.type}"`).toContain(fold(LYMPHODEPLETION))
  expect(form!.description, 'the description is prefilled').toBe('Cycle 2')
  expect([form!.day, form!.start, form!.end], 'the day and the times are empty').toEqual([null, null, null])
  await by.app.fillEvent({ day: '2026-10-28' })
  expect(await by.app.confirmEventAddition()).toBeNull()

  const events = await by.app.requestPatientEvents(patient.trialIdentifier)
  const sorted = events.map((e) => [e.type, e.subType, e.day, e.start, e.end, e.description]).sort((a, b) => String(a[2]).localeCompare(String(b[2])))
  expect(sorted, 'a new cure with the sub-type lymphodepletion on 28 October, beside the cancelled one, unchanged').toEqual([
    ['cure', 'lymphodepletion', '2026-10-14', '09:00', '12:00', 'Cycle 2'],
    ['cure', 'lymphodepletion', '2026-10-28', null, null, 'Cycle 2'],
  ])
  const added = await openEventOn(by.app, '2026-10-28')
  expect(added.cancelled, 'the new event is planned').toBe(false)
  expect(added.history ?? [], 'it has no History').toEqual([])
  const cancelled = await openEventOn(by.app, '2026-10-14')
  expect(cancelled.cancelled, 'the cancelled cure stays cancelled on 14 October').toBe(true)
  expect(cancelled.time).toBe('09:00-12:00')
})

test('T076 AC2 A day must be chosen before confirming', async ({ dsl, fixed }) => {
  const { by, patient } = await agendaWith(dsl, fixed, [CANCELLED])
  await cancelEventOn(by.app, '2026-10-14')
  await openEventOn(by.app, '2026-10-14')
  await by.app.scheduleEventAgain()
  expect((await by.app.eventAdditionForm())?.day, 'no day is chosen').toBeNull()
  expect(await by.app.confirmEventAddition(), 'I cannot confirm').not.toBeNull()
  expect((await by.app.requestPatientEvents(patient.trialIdentifier)).length, 'no event was created').toBe(1)
})

test('T076 AC3 Leave without scheduling', async ({ dsl, fixed }) => {
  const { by, patient } = await agendaWith(dsl, fixed, [CANCELLED])
  await cancelEventOn(by.app, '2026-10-14')
  await openEventOn(by.app, '2026-10-14')
  await by.app.scheduleEventAgain()
  await by.app.leaveEventAddition()
  const events = await by.app.requestPatientEvents(patient.trialIdentifier)
  expect(events.map((e) => [e.day, e.start, e.end, e.description]), 'no event is created').toEqual([['2026-10-14', '09:00', '12:00', 'Cycle 2']])
  const detail = await openEventOn(by.app, '2026-10-14')
  expect([detail.cancelled, detail.description, detail.time], 'the cancelled cure is shown unchanged').toEqual([true, 'Cycle 2', '09:00-12:00'])
})

test('T076 AC4 A planned event offers no "Schedule again"', async ({ dsl, fixed }) => {
  const { by } = await agendaWith(dsl, fixed, [{ day: '2026-10-14', type: TREATMENT_INFUSION }])
  const detail = await openEventOn(by.app, '2026-10-14')
  expect(offers(detail, 'schedule again'), `"Schedule again" is not offered, read ${JSON.stringify(detail.actions)}`).toBe(false)
})
