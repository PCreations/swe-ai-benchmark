import { test, expect } from '../fixed'
import { agendaWith, eventTypeLabels, fold, offers, openEventOn, TREATMENT_INFUSION } from './given'

/** Whether `title` names a treatment infusion by its type cure or its sub-type (AC1 states the type; T070 lets the sub-type name it, AC5). */
const namesInfusion = (title: string | undefined, cure: string) => [fold(TREATMENT_INFUSION), fold(cure)].includes(fold(title ?? ''))

test('T071 AC1 Read a planned event', async ({ dsl, fixed }) => {
  const { cure } = await eventTypeLabels(dsl)
  const { by } = await agendaWith(dsl, fixed, [{ day: '2026-10-14', type: TREATMENT_INFUSION, start: '09:00', end: '12:00', description: 'Cycle 4' }])
  const detail = await openEventOn(by.app, '2026-10-14')
  expect(namesInfusion(detail.title, cure), `the inspector is titled with the cure, read "${detail.title}"`).toBe(true)
  expect(detail.description).toBe('Cycle 4')
  expect(detail.day).toBe('2026-10-14')
  expect(detail.time).toBe('09:00-12:00')
  expect(detail.completionStatus, 'no completion status is shown').toBeNull()
  expect(offers(detail, 'edit'), `Edit is offered, read ${JSON.stringify(detail.actions)}`).toBe(true)
  expect(offers(detail, 'cancel'), `Cancel is offered, read ${JSON.stringify(detail.actions)}`).toBe(true)
})

test('T071 AC2 Read an event without time, description or history', async ({ dsl, fixed }) => {
  const { surgery } = await eventTypeLabels(dsl)
  const { by } = await agendaWith(dsl, fixed, [{ day: '2026-11-03', type: surgery }])
  const detail = await openEventOn(by.app, '2026-11-03')
  expect(fold(detail.title)).toBe(fold(surgery))
  expect(detail.time, 'no time row').toBeNull()
  expect(detail.description, 'no description').toBeNull()
  expect(detail.history, 'no History section').toBeNull()
})

test('T071 AC3 A past event keeps its gestures', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const { by } = await agendaWith(dsl, fixed, [{ day: '2026-09-14', type: TREATMENT_INFUSION }])
  const detail = await openEventOn(by.app, '2026-09-14')
  expect(offers(detail, 'edit'), `Edit is still offered, read ${JSON.stringify(detail.actions)}`).toBe(true)
  expect(offers(detail, 'cancel'), `Cancel is still offered, read ${JSON.stringify(detail.actions)}`).toBe(true)
})

test('T071 AC4 Close the inspector and keep the agenda context', async ({ dsl, fixed }) => {
  const { by } = await agendaWith(dsl, fixed, [{ day: '2026-12-09', type: TREATMENT_INFUSION }])
  await openEventOn(by.app, '2026-12-09')
  await by.app.closeEventDetail()
  expect(await by.app.eventDetail(), 'the inspector is closed').toBeNull()
  expect((await by.app.agenda()).month, 'the calendar still shows December 2026').toBe('2026-12')
})

test('T071 AC5 The inspector reads the sub-type', async ({ dsl, fixed }) => {
  const { by } = await agendaWith(dsl, fixed, [{ day: '2026-10-14', type: TREATMENT_INFUSION }])
  const detail = await openEventOn(by.app, '2026-10-14')
  expect(fold(detail.title), 'titled with its sub-type, not with its type cure').toBe(fold(TREATMENT_INFUSION))
})
