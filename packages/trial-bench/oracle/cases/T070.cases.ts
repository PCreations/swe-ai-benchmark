import type { EventTypePickerView } from '../dsl'
import { test, expect } from '../fixed'
import { eventTypeLabels, fold, LYMPHODEPLETION, patientAgenda, TREATMENT_INFUSION } from './given'

/** The groups whose entries hold `label` (folded match). */
const groupsOf = (picker: EventTypePickerView, label: string) => picker.groups.filter((g) => g.entries.some((e) => fold(e) === fold(label)))
/** How many entries of the whole picker read `label`. */
const count = (picker: EventTypePickerView, label: string) => picker.groups.flatMap((g) => g.entries).filter((e) => fold(e) === fold(label)).length

test('T070 AC1 Add an event with a sub-type', async ({ dsl, fixed }) => {
  const { by, patient } = await patientAgenda(dsl, fixed)
  expect(await by.app.addEvent({ day: '2026-10-14', type: TREATMENT_INFUSION })).toBeNull()
  const events = await by.app.requestPatientEvents(patient.trialIdentifier)
  expect(events.map((e) => [e.type, e.subType, e.day]), 'a cure with the sub-type treatment-infusion on 14 October').toEqual([['cure', 'treatment-infusion', '2026-10-14']])
})

test('T070 AC2 Find a sub-type in the type search', async ({ dsl, fixed }) => {
  const { cure } = await eventTypeLabels(dsl)
  const { by } = await patientAgenda(dsl, fixed)
  await by.app.startAddingEvent('2026-10-14')
  for (const query of ['lymphodeplet', 'LYMPHODÉPLET']) {
    const picker = await by.app.searchEventTypes(query)
    const groups = groupsOf(picker, LYMPHODEPLETION)
    expect(groups.length, `"${query}" proposes ${LYMPHODEPLETION}, read ${JSON.stringify(picker.groups)}`).toBe(1)
    expect(fold(groups[0].heading ?? ''), `"${query}": proposed under cure, read heading "${groups[0].heading}"`).toContain(fold(cure))
  }
})

test('T070 AC3 A type with sub-types cannot be chosen on its own', async ({ dsl, fixed }) => {
  const { cure } = await eventTypeLabels(dsl)
  const { by } = await patientAgenda(dsl, fixed)
  await by.app.startAddingEvent('2026-10-14')
  for (const query of [cure, '']) {
    const picker = await by.app.searchEventTypes(query)
    const shown = JSON.stringify(picker.groups)
    for (const subType of [LYMPHODEPLETION, TREATMENT_INFUSION]) {
      expect(count(picker, subType), `"${query}": ${subType} proposed once, read ${shown}`).toBe(1)
      expect(fold(groupsOf(picker, subType)[0]?.heading ?? ''), `"${query}": ${subType} proposed under cure, read ${shown}`).toContain(fold(cure))
    }
    expect(count(picker, cure), `"${query}": no entry records a cure on its own, read ${shown}`).toBe(0)
    const heading = picker.groups.filter((g) => g.heading && fold(g.heading).includes(fold(cure)))
    expect(heading.some((g) => g.headingChoosable), `"${query}": the cure heading cannot be chosen, read ${shown}`).toBe(false)
  }
})

test('T070 AC4 The types without sub-types are gathered as other types', async ({ dsl, fixed }) => {
  const { surgery, radiotherapy } = await eventTypeLabels(dsl)
  const { by, patient } = await patientAgenda(dsl, fixed)
  await by.app.startAddingEvent('2026-10-14')
  const picker = await by.app.searchEventTypes('')
  const shown = JSON.stringify(picker.groups)
  const surgeryGroups = groupsOf(picker, surgery)
  expect(surgeryGroups.length, `surgery is proposed in one group, read ${shown}`).toBe(1)
  expect(surgeryGroups[0].entries.map(fold), `radiotherapy-session is in the same group, read ${shown}`).toContain(fold(radiotherapy))
  fixed.text.same(surgeryGroups[0].heading, 'Other types')
  expect(picker.groups.some((g) => g.heading && [fold(surgery), fold(radiotherapy)].includes(fold(g.heading))), `neither has a heading of its own, read ${shown}`).toBe(false)

  await by.app.chooseEventType(surgery)
  expect(await by.app.confirmEventAddition()).toBeNull()
  const events = await by.app.requestPatientEvents(patient.trialIdentifier)
  expect(events.map((e) => [e.type, e.subType]), 'a surgery with no sub-type is recorded').toEqual([['surgery', null]])
})

test('T070 AC5 Changing the entry replaces the sub-type', async ({ dsl, fixed }) => {
  const { surgery } = await eventTypeLabels(dsl)
  const { by, patient } = await patientAgenda(dsl, fixed)
  await by.app.startAddingEvent('2026-10-14')
  await by.app.chooseEventType(LYMPHODEPLETION)
  await by.app.chooseEventType(surgery)
  expect(await by.app.confirmEventAddition()).toBeNull()
  const events = await by.app.requestPatientEvents(patient.trialIdentifier)
  expect(events.map((e) => [e.type, e.subType, e.day]), 'a surgery with no sub-type').toEqual([['surgery', null, '2026-10-14']])
})

test('T070 AC6 Read the sub-type of an event', async ({ dsl, fixed }) => {
  const { by } = await patientAgenda(dsl, fixed)
  expect(await by.app.addEvent({ day: '2026-10-14', type: TREATMENT_INFUSION })).toBeNull()
  await by.app.showAgendaMonth('2026-10')
  const cards = (await by.app.agenda()).cards.filter((c) => c.day === '2026-10-14')
  expect(cards.map((c) => fold(c.label)), 'its card reads as its sub-type, not as its type cure').toEqual([fold(TREATMENT_INFUSION)])
})

test('T070 AC7 A sub-type its type does not have is refused', async ({ dsl, fixed }) => {
  const { by, patient } = await patientAgenda(dsl, fixed)
  const id = patient.trialIdentifier
  expect(await by.app.requestEventAddition(id, { type: 'cure', subType: 'treatment-infusion', day: '2026-10-14' }), 'precondition: a valid direct addition is accepted').toBeNull()
  expect(await by.app.requestEventAddition(id, { type: 'surgery', subType: 'lymphodepletion', day: '2026-10-15' }), 'surgery has no sub-type lymphodepletion: refused').toBeTruthy()
  expect(await by.app.requestEventAddition(id, { type: 'cure', subType: 'radiotherapy-session', day: '2026-10-16' }), 'cure has no sub-type radiotherapy-session: refused').toBeTruthy()
  const events = await by.app.requestPatientEvents(id)
  expect(events.map((e) => e.day), 'no event is created by the refused additions').toEqual(['2026-10-14'])
})
