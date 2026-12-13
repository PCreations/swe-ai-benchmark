import { test, expect, alias } from '../fixed'
import { choiceQuestion, libraryKey, numericQuestion, ownObservable, ownSensor } from './given'

test('T062 AC1 Add a PRO Sensor with a single question', async ({ dsl }) => {
  const dev = dsl.developer
  const observable = await ownObservable(dsl, 'Body weight')
  const source = (await dev.sensorSources('pro'))[0]
  const question = numericQuestion('weight', {
    internalName: 'Weight',
    preamble: 'Use the same scale every time.',
    instructions: 'One decimal place.',
    format: { kind: 'numeric value', field: { label: null, unit: '[lb_av]', decimals: 1, min: 50, max: 600 }, presentation: 'slider' },
  })
  const sensor = await ownSensor(dsl, { label: 'Home weight', observable, questions: [question] })
  expect(sensor.channel).toBe('pro')
  expect(sensor.observable).toBe(observable)
  expect(sensor.source).toBe(source)
  expect(sensor.questions.map((q) => q.id), 'its single question').toEqual(['weight'])
  const read = sensor.questions[0]
  expect(read.wording).toBe('What is your weight?')
  expect(read.preamble).toBe('Use the same scale every time.')
  expect(read.instructions).toBe('One decimal place.')
  expect(read.format, 'the response format with all its parameters').toEqual(question.format)
  // "before any self-service creation exists": the library offers no creation screen; the Sensor was read back from the library
})

test('T062 AC2 Add a PRO Sensor with several questions, a reusable scale and a visibility condition', async ({ dsl }) => {
  const dev = dsl.developer
  const scale = alias('Frequency 5-point')
  const options = [
    { label: 'Never', value: 'never' },
    { label: 'Rarely', value: 'rarely' },
    { label: 'Often', value: 'often' },
  ]
  expect(await dev.provisionResponseScale({ key: libraryKey('frequency-5'), name: scale, options })).toBeNull()
  const sensor = await ownSensor(dsl, {
    label: 'Nausea · 24 hours',
    questions: [
      choiceQuestion('frequency', { format: { kind: 'single choice', options: [], presentation: 'vertical list' }, scale }),
      choiceQuestion('severity', { optional: true, condition: { source: 'frequency', operator: 'not equals', values: ['never'] } }),
    ],
  })
  expect(sensor.questions.map((q) => q.id), 'two questions in order').toEqual(['frequency', 'severity'])
  const [first, second] = sensor.questions
  expect(first.scale).toBe(scale)
  expect(first.format.kind).toBe('single choice')
  const copied = first.format.kind === 'single choice' ? first.format.options : []
  expect(copied, "the scale's options are copied in").toEqual(options)
  const never = copied.find((o) => o.label === 'Never')!.value
  expect(second.condition, `condition read ${JSON.stringify(second.condition)}`).toEqual({ source: 'frequency', operator: 'not equals', values: [never] })
  expect(second.optional, 'the second question is marked optional').toBe(true)
})

test('T062 AC3 Add a non-PRO Sensor as an opaque envelope', async ({ dsl }) => {
  const sensor = await ownSensor(dsl, { label: 'Neutrophil count', channel: 'bio' })
  expect(sensor.channel).toBe('bio')
  expect(sensor.payloadDescription).toBe('Laboratory result envelope: value, unit, reference range')
  expect(sensor.questions, 'no question').toEqual([])
})

test('T062 AC4 Retain immutable published revisions', async ({ dsl, fixed }) => {
  const dev = dsl.developer
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const observable = await ownObservable(dsl, 'Body weight')
  const sensor = await ownSensor(dsl, { label: 'Home weight', observable })
  const first = await dev.publishSensorRevision(sensor.name, 'Dr Ada Lovelace')
  await fixed.clock.advance(24 * 60)
  const second = await dev.publishSensorRevision(sensor.name, 'Dr Grace Hopper')
  expect(second, `two distinct revision numbers, read ${first} then ${second}`).not.toBe(first)

  const r1 = await dev.sensorRevision(sensor.name, first)
  const r2 = await dev.sensorRevision(sensor.name, second)
  expect(r1, `revision ${first} is retained`).not.toBeNull()
  expect(r2, `revision ${second} is retained`).not.toBeNull()
  expect(r1!.number).toBe(first)
  expect(r2!.number).toBe(second)
  expect(r1!.author).toBe('Dr Ada Lovelace')
  expect(r2!.author).toBe('Dr Grace Hopper')
  for (const r of [r1!, r2!]) expect(Number.isNaN(Date.parse(r.publishedAt)), `revision ${r.number} records its publication timestamp, read "${r.publishedAt}"`).toBe(false)
  expect(Date.parse(r2!.publishedAt) >= Date.parse(r1!.publishedAt), `published in order: ${r1!.publishedAt}, ${r2!.publishedAt}`).toBe(true)

  const frozen = JSON.stringify(r1)
  expect(await dev.requestSensorRevisionChange(sensor.name, first, { questions: [numericQuestion('q1', { wording: 'Altered wording' })] }), 'altering a revision is refused').toBeTruthy()
  expect(JSON.stringify(await dev.sensorRevision(sensor.name, first)), 'the revision is unchanged').toBe(frozen)
  expect((await dev.sensor(sensor.name))!.lastRevision, 'superseded by the later one').toBe(second)
})
