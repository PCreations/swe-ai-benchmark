import { test, expect } from '../fixed'
import type { RecallPeriod } from '../dsl'
import { choiceQuestion, ownModule, ownSensor } from './given'

/** A recall period in hours (24 hours and 1 day read the same), or null when none. */
const hours = (p: RecallPeriod | null | undefined) => (p ? p.value * (p.unit === 'days' ? 24 : 1) : null)

test('T065 AC1 A Module carries its recall period', async ({ dsl }) => {
  const sensor = await ownSensor(dsl, { label: 'Fatigue · 7 days', questions: [choiceQuestion()] })
  const name = await ownModule(dsl, [{ kind: 'question', sensor: sensor.name, required: true }], { label: 'Weekly symptoms', recallPeriod: { value: 7, unit: 'days' } })
  expect(hours((await dsl.developer.module(name))?.recallPeriod), 'the last 7 days, in hours').toBe(7 * 24)
})

test('T065 AC2 One Sensor, two recall periods', async ({ dsl }) => {
  const sensor = await ownSensor(dsl, { label: 'Fatigue', questions: [choiceQuestion()] })
  const block = { kind: 'question' as const, sensor: sensor.name, required: true }
  const daily = await ownModule(dsl, [block], { label: 'Daily symptoms', recallPeriod: { value: 24, unit: 'hours' } })
  const weekly = await ownModule(dsl, [block], { label: 'Weekly symptoms', recallPeriod: { value: 7, unit: 'days' } })
  const a = await dsl.developer.module(daily)
  const b = await dsl.developer.module(weekly)
  expect(hours(a?.recallPeriod), 'the daily Module: 24 hours').toBe(24)
  expect(hours(b?.recallPeriod), 'the weekly Module: 7 days, in hours').toBe(7 * 24)
  expect(a?.blocks[0].sensorId, 'the same Sensor in both').toBe(sensor.id)
  expect(b?.blocks[0].sensorId, 'the same Sensor in both').toBe(sensor.id)
})

test('T065 AC3 A Module without recall period', async ({ dsl }) => {
  const sensor = await ownSensor(dsl, { label: 'Fatigue', questions: [choiceQuestion()] })
  const name = await ownModule(dsl, [{ kind: 'question', sensor: sensor.name, required: true }])
  const module = await dsl.developer.module(name)
  expect(module, 'the Module is readable').not.toBeNull()
  expect(module!.recallPeriod, 'no recall period').toBeNull()
})

test('T065 AC4 The seeded symptom questionnaires carry their periods', async ({ dsl }) => {
  expect(hours((await dsl.developer.module('Symptom questionnaire A'))?.recallPeriod), 'A: 24 hours').toBe(24)
  expect(hours((await dsl.developer.module('Symptom questionnaire B'))?.recallPeriod), 'B: 7 days, in hours').toBe(7 * 24)
})
