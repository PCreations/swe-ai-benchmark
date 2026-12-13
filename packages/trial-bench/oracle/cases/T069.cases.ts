import type { AgendaCard, Practitioner } from '../dsl'
import { test, expect, judgedFrom } from '../fixed'
import { eventTypeLabels, fold, patientAgenda, TREATMENT_INFUSION, LYMPHODEPLETION } from './given'

/** The cards of `day` in the open agenda, moved to that day's month. */
async function cardsOn(app: Practitioner, day: string): Promise<AgendaCard[]> {
  await app.showAgendaMonth(day.slice(0, 7))
  return (await app.agenda()).cards.filter((c) => c.day === day)
}

/** Whether `label` names a treatment infusion: before T070 a card may read the type (cure) rather than the sub-type. */
const namesInfusion = (label: string | undefined, cure: string) => [fold(TREATMENT_INFUSION), fold(cure)].includes(fold(label ?? ''))

test('T069 AC1 Add a treatment infusion from a day of the calendar', async ({ dsl, fixed }) => {
  const { cure } = await eventTypeLabels(dsl)
  const { by } = await patientAgenda(dsl, fixed)
  expect(await by.app.addEvent({ day: '2026-10-14', type: TREATMENT_INFUSION, start: '09:00', end: '12:00' })).toBeNull()
  const cards = await cardsOn(by.app, '2026-10-14')
  expect(cards.length, `one event on 14 October, read ${JSON.stringify(cards)}`).toBe(1)
  expect(namesInfusion(cards[0].label, cure), `a treatment infusion, read "${cards[0].label}"`).toBe(true)
  expect(cards[0].time).toBe('09:00-12:00')
  // not observable: the addition recorded as added by hand, with its author and time - shown nowhere
})

test('T069 AC1 Add a treatment infusion from a day of the calendar (selectable like any other event)', async ({ dsl, fixed }) => {
  judgedFrom('T071')
  const { by } = await patientAgenda(dsl, fixed)
  expect(await by.app.addEvent({ day: '2026-10-14', type: TREATMENT_INFUSION, start: '09:00', end: '12:00' })).toBeNull()
  const card = (await cardsOn(by.app, '2026-10-14'))[0]
  expect(card, 'the card is on its day').toBeTruthy()
  await by.app.openAgendaEvent('2026-10-14', card.label)
  expect(await by.app.eventDetailTitle(), 'selecting it opens its detail').toBeTruthy()
})

test('T069 AC2 The hovered day is prefilled and editable', async ({ dsl, fixed }) => {
  const { surgery } = await eventTypeLabels(dsl)
  const { by } = await patientAgenda(dsl, fixed)
  await by.app.showAgendaMonth('2026-10')
  await by.app.startAddingEvent('2026-10-21')
  const addition = await by.app.eventAddition()
  expect(addition?.day, 'the day is prefilled with 21 October').toBe('2026-10-21')
  expect(addition?.dayEditable, 'the day stays editable').toBe(true)
  await by.app.chooseEventType(surgery)
  expect(await by.app.confirmEventAddition()).toBeNull()
  const cards = await cardsOn(by.app, '2026-10-21')
  expect(cards.map((c) => [fold(c.label), c.time]), 'a surgery on 21 October with no time').toEqual([[fold(surgery), null]])
})

test('T069 AC3 Pick the type from the referential', async ({ dsl, fixed }) => {
  const referential = await dsl.developer.eventTypeReferential()
  const { cure, surgery, radiotherapy } = await eventTypeLabels(dsl)
  const known = referential.flatMap((e) => [e.label, ...e.subTypes.map((s) => s.label)]).map(fold)
  const { by } = await patientAgenda(dsl, fixed)
  await by.app.startAddingEvent('2026-10-14')
  const picker = await by.app.searchEventTypes('')
  const choosable = picker.groups.flatMap((g) => [...(g.headingChoosable && g.heading ? [g.heading] : []), ...g.entries])
  for (const label of choosable) expect(known, `"${label}" is an entry of the referential`).toContain(fold(label))
  for (const label of [LYMPHODEPLETION, TREATMENT_INFUSION, surgery, radiotherapy])
    expect(choosable.map(fold), `"${label}" is proposed, read ${JSON.stringify(choosable)}`).toContain(fold(label))

  await by.app.chooseEventType(TREATMENT_INFUSION)
  const first = (await by.app.agenda()).pending
  expect(namesInfusion(first?.label, cure), `the pending card reads the treatment infusion, read ${JSON.stringify(first)}`).toBe(true)
  await by.app.chooseEventType(surgery)
  expect(fold((await by.app.agenda()).pending?.label ?? ''), 'the pending card follows the type now chosen').toBe(fold(surgery))
})

test('T069 AC4 Preview the pending event before confirming', async ({ dsl, fixed }) => {
  const { cure } = await eventTypeLabels(dsl)
  const { by, patient } = await patientAgenda(dsl, fixed)
  await by.app.startAddingEvent('2026-10-14')
  await by.app.chooseEventType(TREATMENT_INFUSION)
  let view = await by.app.agenda()
  expect(view.pending?.day, `a pending card on the chosen day, read ${JSON.stringify(view.pending)}`).toBe('2026-10-14')
  expect(namesInfusion(view.pending?.label, cure), 'it previews the treatment infusion').toBe(true)
  await by.app.fillEvent({ day: '2026-11-05' })
  view = await by.app.agenda()
  expect(view.month, 'the calendar moves to November 2026').toBe('2026-11')
  expect(view.pending?.day, 'the preview follows the day').toBe('2026-11-05')
  await by.app.leaveEventAddition()
  view = await by.app.agenda()
  expect(view.pending, 'the preview disappears').toBeNull()
  expect(view.cards.filter((c) => c.day === '2026-11-05'), 'no card on 5 November').toEqual([])
  expect(await by.app.requestPatientEvents(patient.trialIdentifier), 'no event was created').toEqual([])
})

test('T069 AC5 Refuse an incomplete or inconsistent slot', async ({ dsl, fixed }) => {
  const { by, patient } = await patientAgenda(dsl, fixed)
  await by.app.startAddingEvent('2026-10-14')
  expect(await by.app.confirmEventAddition(), 'no type chosen: I cannot confirm').not.toBeNull()
  await by.app.chooseEventType(TREATMENT_INFUSION)
  await by.app.fillEvent({ day: '' })
  expect(await by.app.confirmEventAddition(), 'no day set: I cannot confirm').not.toBeNull()
  await by.app.fillEvent({ day: '2026-10-14', start: '12:00', end: '09:00' })
  const refusal = await by.app.confirmEventAddition()
  expect(refusal, 'an end before the start: I cannot confirm').not.toBeNull()
  const messages = [refusal ?? '', ...((await by.app.eventAddition())?.messages ?? [])].filter((m) => m.trim() !== '')
  expect(messages.length, 'I am told why').toBeGreaterThan(0)
  expect(await by.app.requestPatientEvents(patient.trialIdentifier), 'no event was created').toEqual([])
})

test('T069 AC6 Add a past event', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const { cure } = await eventTypeLabels(dsl)
  const { by } = await patientAgenda(dsl, fixed)
  expect(await by.app.addEvent({ day: '2026-09-14', type: TREATMENT_INFUSION })).toBeNull()
  const cards = await cardsOn(by.app, '2026-09-14')
  expect(cards.length, `the treatment infusion shows in September's grid, read ${JSON.stringify(cards)}`).toBe(1)
  expect(namesInfusion(cards[0].label, cure)).toBe(true)
})

// not observable: T069 AC7 (Refuse an addition for a patient with no time zone) - every patient takes the mandatory Timezone of their
// referring organization at creation (T002, T042), so a patient with no time zone cannot be built
