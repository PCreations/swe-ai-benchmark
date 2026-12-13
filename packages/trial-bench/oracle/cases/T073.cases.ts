import type { Practitioner } from '../dsl'
import { test, expect } from '../fixed'
import { agendaWith, colleagueOf, eventRef, eventTypeLabels, fold, openEventOn, TREATMENT_INFUSION } from './given'

const CURE = { day: '2026-10-14', type: TREATMENT_INFUSION, start: '09:00', end: '12:00', description: 'Cycle 4' }

/** Days holding a card in the agenda in view, the pending (preview) card included. */
async function daysShown(app: Practitioner): Promise<string[]> {
  const view = await app.agenda()
  return [...view.cards.map((c) => c.day), ...(view.pending ? [view.pending.day] : [])]
}

test('T073 AC1 Correct the description and the time', async ({ dsl, fixed }) => {
  const { by, patient } = await agendaWith(dsl, fixed, [CURE])
  const before = await openEventOn(by.app, '2026-10-14')
  await by.app.startEditingEvent()
  await by.app.fillEventEdit({ description: 'Cycle 5', start: '14:00', end: '16:00' })
  expect(await by.app.applyEventEdit()).toBeNull()
  const after = await by.app.eventDetail()
  expect([after?.description, after?.day, after?.time], 'the cure reads "Cycle 5" at 14:00-16:00 on 14 October').toEqual(['Cycle 5', '2026-10-14', '14:00-16:00'])
  const events = await by.app.requestPatientEvents(patient.trialIdentifier)
  expect(events.map((e) => [e.day, e.start, e.end, e.description])).toEqual([['2026-10-14', '14:00', '16:00', 'Cycle 5']])
  const cards = (await by.app.agenda()).cards.filter((c) => c.day === '2026-10-14')
  expect(cards.map((c) => c.time), 'its card shows the new time').toEqual(['14:00-16:00'])
  expect(after?.history ?? null, 'its History has no new entry').toEqual(before.history)
})

test('T073 AC2 Correct the day', async ({ dsl, fixed }) => {
  const { by, patient } = await agendaWith(dsl, fixed, [CURE])
  const before = await openEventOn(by.app, '2026-10-14')
  await by.app.startEditingEvent()
  await by.app.fillEventEdit({ day: '2026-10-15' })
  expect(await daysShown(by.app), 'the card is previewed on 15 October before I apply').toContain('2026-10-15')
  expect(await by.app.requestPatientEvents(patient.trialIdentifier), 'nothing is applied yet').toEqual([expect.objectContaining({ day: '2026-10-14' })])
  expect(await by.app.applyEventEdit()).toBeNull()
  expect((await by.app.requestPatientEvents(patient.trialIdentifier)).map((e) => e.day), 'the cure is planned on 15 October').toEqual(['2026-10-15'])
  const view = await by.app.agenda()
  expect(view.cards.filter((c) => c.day === '2026-10-15').length, 'shown on 15 October').toBe(1)
  expect(view.cards.filter((c) => c.day === '2026-10-14'), 'no longer shown on 14 October').toEqual([])
  expect((await by.app.eventDetail())?.history ?? null, 'its History has no new entry').toEqual(before.history)
})

test('T073 AC3 The type is not changed after creation', async ({ dsl, fixed }) => {
  const { surgery } = await eventTypeLabels(dsl)
  const { by, patient } = await agendaWith(dsl, fixed, [CURE])
  await openEventOn(by.app, '2026-10-14')
  await by.app.startEditingEvent()
  const edit = await by.app.eventEdit()
  expect(edit, 'edit mode is open').not.toBeNull()
  expect(fold(edit!.type.value), `the type is displayed, read "${edit!.type.value}"`).toMatch(new RegExp(`${fold(TREATMENT_INFUSION)}|cure`))
  expect(edit!.type.editable, 'the type is not editable').toBe(false)
  const refused = await by.app.requestEventCorrection(patient.trialIdentifier, eventRef('2026-10-14'), { type: 'surgery', subType: null })
  expect(refused, `a type change addressed directly to the server is refused (to ${surgery})`).toBeTruthy()
  const events = await by.app.requestPatientEvents(patient.trialIdentifier)
  expect(events.map((e) => [e.type, e.subType]), 'the event keeps its type').toEqual([['cure', 'treatment-infusion']])
})

test('T073 AC4 Refuse an inconsistent slot', async ({ dsl, fixed }) => {
  const { by, patient } = await agendaWith(dsl, fixed, [CURE])
  await openEventOn(by.app, '2026-10-14')
  await by.app.startEditingEvent()
  for (const [what, values] of [
    ['an end time earlier than the start time', { start: '12:00', end: '09:00' }],
    ['a cleared day', { start: '09:00', end: '12:00', day: '' }],
  ] as const) {
    await by.app.fillEventEdit(values)
    const refusal = await by.app.applyEventEdit()
    expect(refusal, `${what}: I cannot apply`).not.toBeNull()
    const messages = [refusal ?? '', ...((await by.app.eventEdit())?.messages ?? [])].filter((m) => m.trim() !== '')
    expect(messages.length, `${what}: I am told why`).toBeGreaterThan(0)
    await by.app.fillEventEdit({ day: '2026-10-14', start: '09:00', end: '12:00' })
  }
  const events = await by.app.requestPatientEvents(patient.trialIdentifier)
  expect(events.map((e) => [e.day, e.start, e.end]), 'the event is unchanged').toEqual([['2026-10-14', '09:00', '12:00']])
})

test('T073 AC5 Refuse an edit on an event changed meanwhile', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  const { by, patient } = await agendaWith(dsl, fixed, [CURE])
  const colleague = await colleagueOf(dsl, fixed, by)
  await openEventOn(by.app, '2026-10-14')
  await by.app.startEditingEvent()
  await by.app.fillEventEdit({ description: 'Cycle 5' })

  await colleague.openPatient(patient.trialIdentifier)
  await colleague.openAgenda()
  await openEventOn(colleague, '2026-10-14')
  await colleague.startEditingEvent()
  await colleague.fillEventEdit({ description: 'Cycle 6' })
  expect(await colleague.applyEventEdit(), "precondition: the colleague's change is applied").toBeNull()

  const refusal = await by.app.applyEventEdit()
  expect(refusal, 'the correction is refused, and I am told the event changed meanwhile').toBeTruthy()
  expect((await by.app.requestPatientEvents(patient.trialIdentifier)).map((e) => e.description), 'my correction was not applied').toEqual(['Cycle 6'])
  await by.app.reloadChangedEvent()
  const shown = (await by.app.eventEdit())?.description ?? (await by.app.eventDetail())?.description
  expect(shown, 'once reloaded, the event reads as the colleague left it').toBe('Cycle 6')
})

test('T073 AC6 Leave without applying', async ({ dsl, fixed }) => {
  const { by, patient } = await agendaWith(dsl, fixed, [CURE])
  await openEventOn(by.app, '2026-10-14')
  await by.app.startEditingEvent()
  await by.app.fillEventEdit({ day: '2026-10-20' })
  await by.app.leaveEventEdit()
  const events = await by.app.requestPatientEvents(patient.trialIdentifier)
  expect(events.map((e) => [e.day, e.start, e.end, e.description]), 'the cure is unchanged').toEqual([['2026-10-14', '09:00', '12:00', 'Cycle 4']])
  await by.app.showAgendaMonth('2026-10')
  const view = await by.app.agenda()
  expect(view.pending, 'the preview disappears').toBeNull()
  expect(view.cards.map((c) => c.day), 'the cure is shown on 14 October only').toEqual(['2026-10-14'])
})
