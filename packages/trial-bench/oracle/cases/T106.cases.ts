import type { AnswerEvaluationView, Dsl, GradeBandInput, NumericField, QuestionInput } from '../dsl'
import { test, expect, judgedFrom, type Fixed } from '../fixed'
import { type Answering, type AnswerStep, answerEvaluationOf, answerWith, ownQuestionnaire, ownSensor, parisAt, practitionerOnNewDevice } from './given'

// Bands are set by a developer operation (no screen), which refuses the bands the ticket states. The grade an answer carries is first
// shown by the view of one answer of an evaluation (T132: a number's score, then its bands, the band reached identified; the answer's
// grade): those criteria are judged from it. Each scenario's patient answers a questionnaire of its own on day X, inside its window.
const X = '2027-01-11'
const NOW = parisAt(X, '10:05')

/** A numeric value question of its own (unit "{score}", a UCUM annotation), bounds 0 to 10, no decimal. */
function scaleQuestion(id: string, name: string, overrides: Partial<QuestionInput> = {}): QuestionInput {
  return {
    id,
    internalName: `Level ${id}`,
    practitionerName: name,
    wording: `${name}: from 0 to 10?`,
    format: { kind: 'numeric value', field: { label: null, unit: '{score}', decimals: 0, min: 0, max: 10 }, presentation: 'free entry' },
    ...overrides,
  }
}

/** A dual numeric entry question of its own with these two fields. */
function dualQuestion(id: string, name: string, fields: [NumericField, NumericField]): QuestionInput {
  return { id, internalName: `Pressure ${id}`, practitionerName: name, wording: 'What is your blood pressure?', format: { kind: 'dual numeric entry', fields, presentation: 'free entry' } }
}

const pressureField = (label: string, max: number): NumericField => ({ label, unit: 'mm[Hg]', decimals: 0, min: 0, max })

/** Adds these bands to `question` (field `field` of a dual numeric entry); expects each accepted. */
async function bands(dsl: Dsl, sensor: string, question: string, list: GradeBandInput[], field?: 0 | 1): Promise<void> {
  for (const band of list) expect(await dsl.developer.addGradeBand(sensor, question, band, field), `the band ${band.min} to ${band.max} is accepted`).toBeNull()
}

/** A Sensor of its own with these questions, set up by `configure`, then a signed-in patient whose questionnaire composes it, on day X. */
async function banded(dsl: Dsl, fixed: Fixed, questions: QuestionInput[], configure: (sensor: string) => Promise<void>): Promise<Answering> {
  const sensor = (await ownSensor(dsl, { label: 'Banded check', questions })).name
  await configure(sensor)
  return ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: NOW })
}

async function readAnswer(dsl: Dsl, g: Answering, name: string, ready: (v: AnswerEvaluationView) => boolean): Promise<AnswerEvaluationView> {
  return answerEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, g.module, [name], ready)
}

async function answerOf(dsl: Dsl, g: Answering, steps: AnswerStep[], name: string, ready: (v: AnswerEvaluationView) => boolean): Promise<AnswerEvaluationView> {
  expect(await answerWith(g.patientApp, g.module, steps), 'the patient sends the answers').toBeNull()
  return readAnswer(dsl, g, name, ready)
}

const scoredAnswer = (v: AnswerEvaluationView) => v.score !== null || v.unanswered !== null

test('T106 AC1 Grade a numeric value answer by its bands', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await banded(dsl, fixed, [scaleQuestion('q1', 'Pain level')], (sensor) =>
    bands(dsl, sensor, 'q1', [
      { min: 0, max: 3, grade: 'NORMAL' },
      { min: 4, max: 6, grade: 'MODERATE' },
      { min: 7, max: 10, grade: 'SEVERE' },
    ]),
  )
  const view = await answerOf(dsl, g, [{ values: ['5'] }], 'Pain level', scoredAnswer)
  expect([view.score, view.grade], `5 carries the grade of the band from 4 to 6, read ${JSON.stringify(view)}`).toEqual([5, 'MODERATE'])
})

test('T106 AC2 A band includes its bounds', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await banded(dsl, fixed, [scaleQuestion('q1', 'Pain level')], (sensor) =>
    bands(dsl, sensor, 'q1', [
      { min: 0, max: 3, grade: 'NORMAL' },
      { min: 4, max: 10, grade: 'SEVERE' },
    ]),
  )
  const view = await answerOf(dsl, g, [{ values: ['3'] }], 'Pain level', scoredAnswer)
  expect(view.grade, `3 carries the grade of the band from 0 to 3, read ${JSON.stringify(view)}`).toBe('NORMAL')
})

test('T106 AC3 Grade each field of a dual numeric entry answer by its own bands', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await banded(dsl, fixed, [dualQuestion('q1', 'Blood pressure', [pressureField('Systolic', 300), pressureField('Diastolic', 300)])], async (sensor) => {
    await bands(dsl, sensor, 'q1', [
      { min: 0, max: 139, grade: 'NORMAL' },
      { min: 140, max: 300, grade: 'SEVERE' },
    ], 0)
    await bands(dsl, sensor, 'q1', [
      { min: 0, max: 89, grade: 'NORMAL' },
      { min: 90, max: 300, grade: 'MODERATE' },
    ], 1)
  })
  const view = await answerOf(dsl, g, [{ values: ['150', '80'] }], 'Blood pressure', (v) => v.fields.length > 0)
  expect(view.fields.map((f) => f.grade), `each field carries the grade of the band its value falls in, read ${JSON.stringify(view.fields)}`).toEqual(['SEVERE', 'NORMAL'])
})

test('T106 AC4 A value outside every band carries no grade', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await banded(dsl, fixed, [scaleQuestion('q1', 'Pain level'), scaleQuestion('q2', 'Pain at night', { optional: true })], async (sensor) => {
    for (const q of ['q1', 'q2']) await bands(dsl, sensor, q, [{ min: 0, max: 3, grade: 'NORMAL' }])
  })
  const outside = await answerOf(dsl, g, [{ values: ['8'] }, 'nothing'], 'Pain level', scoredAnswer)
  expect([outside.score, outside.grade], `8, which no band covers, carries no grade, read ${JSON.stringify(outside)}`).toEqual([8, null])
  const empty = await readAnswer(dsl, g, 'Pain at night', (v) => scoredAnswer(v) || v.given !== null)
  expect(empty.grade, `answered without entering a value, it carries no grade, read ${JSON.stringify(empty)}`).toBeNull()
})

test('T106 AC5 Refuse overlapping bands', async ({ dsl }) => {
  const sensor = (await ownSensor(dsl, { label: 'Banded check', questions: [scaleQuestion('q1', 'Pain level')] })).name
  expect(await dsl.developer.addGradeBand(sensor, 'q1', { min: 0, max: 3, grade: 'NORMAL' }), 'precondition: the band from 0 to 3 is set').toBeNull()
  expect(await dsl.developer.addGradeBand(sensor, 'q1', { min: 3, max: 5, grade: 'MODERATE' }), 'a second band from 3 to 5 is refused, both including 3').toBeTruthy()
  expect(await dsl.developer.addGradeBand(sensor, 'q1', { min: 4, max: 5, grade: 'MODERATE' }), 'a band from 4 to 5, sharing no value, is accepted').toBeNull()
})

test('T106 AC6 Refuse a band outside the bounds of the question', async ({ dsl }) => {
  const numeric = (await ownSensor(dsl, { label: 'Banded check', questions: [scaleQuestion('q1', 'Pain level')] })).name
  expect(await dsl.developer.addGradeBand(numeric, 'q1', { min: -1, max: 3, grade: 'NORMAL' }), 'a band starting below the lower bound (0) is refused').toBeTruthy()
  expect(await dsl.developer.addGradeBand(numeric, 'q1', { min: 7, max: 11, grade: 'SEVERE' }), 'a band ending above the upper bound (10) is refused').toBeTruthy()
  expect(await dsl.developer.addGradeBand(numeric, 'q1', { min: 0, max: 10, grade: 'NORMAL' }), 'a band within the bounds is accepted').toBeNull()
  const dual = (await ownSensor(dsl, { label: 'Banded pressure', questions: [dualQuestion('q1', 'Blood pressure', [pressureField('Systolic', 300), pressureField('Diastolic', 200)])] })).name
  expect(await dsl.developer.addGradeBand(dual, 'q1', { min: 150, max: 250, grade: 'SEVERE' }, 1), "a band on the second field reaching past that field's upper bound (200) is refused").toBeTruthy()
  expect(await dsl.developer.addGradeBand(dual, 'q1', { min: 150, max: 250, grade: 'SEVERE' }, 0), 'the same band on the first field, within its bounds (300), is accepted').toBeNull()
})
