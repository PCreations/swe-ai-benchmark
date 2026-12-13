import { test, expect } from '../fixed'
import { numericQuestion, ownSensor } from './given'

const NOT_MEASURED = { label: 'Not measured', value: 'not-measured' }

const temperature = numericQuestion('body-temperature', {
  internalName: 'Body temperature',
  wording: 'What is your body temperature?',
  format: { kind: 'numeric value', field: { label: null, unit: '[degF]', decimals: 1, min: null, max: null }, presentation: 'free entry' },
  specialAnswers: [NOT_MEASURED],
})

test('T063 AC1 A numeric question offers "Not measured"', async ({ dsl }) => {
  const sensor = await ownSensor(dsl, { label: 'Body temperature', questions: [temperature] })
  const question = sensor.questions[0]
  expect(question.specialAnswers, 'the special answer with its stored value').toEqual([NOT_MEASURED])
  expect(question.format, 'alongside its numeric format').toEqual(temperature.format)
})

test('T063 AC2 Special answers are read back with the Sensor', async ({ dsl }) => {
  const sensor = await ownSensor(dsl, { label: 'Body temperature', questions: [temperature] })
  const again = await dsl.developer.sensor(sensor.name)
  const question = again!.questions.find((q) => q.id === 'body-temperature')!
  expect(question.specialAnswers, 'listed on that question').toEqual([NOT_MEASURED])
  expect(question.format.kind, 'its format stays numeric').toBe('numeric value')
  expect(JSON.stringify(question.format), 'the special answer is not part of the format').not.toContain('not-measured')
})

test('T063 AC3 A question without special answer carries none', async ({ dsl }) => {
  const sensor = await ownSensor(dsl, { label: 'Vitals pair', questions: [temperature, numericQuestion('weight', { optional: true })] })
  const weight = (await dsl.developer.sensor(sensor.name))!.questions.find((q) => q.id === 'weight')!
  expect(weight.specialAnswers, 'no special answer returned').toEqual([])
})
