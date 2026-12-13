import type { AnswerEvaluationView, Dsl, QuestionInput } from '../dsl'
import { test, expect, judgedFrom, type Fixed } from '../fixed'
import {
  type Answering,
  type AnswerStep,
  answerEvaluationOf,
  answerWith,
  namedChoice,
  numericQuestion,
  ownQuestionnaire,
  ownSensor,
  PAIN_24H,
  painQuestion,
  parisAt,
  practitionerOnNewDevice,
} from './given'

// Scores are set by a developer operation (no screen). What an answer carries is first shown by the view of one answer of an evaluation
// (T132: each option with its score, the answer as given with its score, or what stands for a missing answer): those criteria are judged
// from it. Each scenario's patient answers a questionnaire of its own on day X, inside its window (opening at 10:00, Europe/Paris).
const X = '2027-01-11'
const NOW = parisAt(X, '10:05')

/** A Sensor of its own with these questions, set up by `configure`, then a signed-in patient whose questionnaire composes it, on day X. */
async function scored(dsl: Dsl, fixed: Fixed, questions: QuestionInput[], configure: (sensor: string) => Promise<void> = async () => {}): Promise<Answering> {
  const sensor = (await ownSensor(dsl, { label: 'Scored check', questions })).name
  await configure(sensor)
  return ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: NOW })
}

/** The patient answers with `steps`; then the practitioner, on a new device, reads the answer to the question whose line reads one of `names`. */
async function answerOf(dsl: Dsl, g: Answering, steps: AnswerStep[], names: string[], ready: (v: AnswerEvaluationView) => boolean): Promise<AnswerEvaluationView> {
  expect(await answerWith(g.patientApp, g.module, steps), 'the patient sends the answers').toBeNull()
  return readAnswer(dsl, g, names, ready)
}

/** The practitioner, on a new device, reads the answer to the question whose line reads one of `names`. */
async function readAnswer(dsl: Dsl, g: Answering, names: string[], ready: (v: AnswerEvaluationView) => boolean): Promise<AnswerEvaluationView> {
  return answerEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, g.module, names, ready)
}

const optionScores = (v: AnswerEvaluationView) => v.options.map((o) => [o.label, o.score])
const chosen = (v: AnswerEvaluationView) => v.options.filter((o) => o.chosen).map((o) => [o.label, o.score])
const settled = (v: AnswerEvaluationView) => v.score !== null || v.unanswered !== null || v.given !== null

/** A required first question, so that the questions under test can be optional (from the second question onward). */
const FIRST = namedChoice('first', 'Tiredness')

function freeText(id: string, name: string): QuestionInput {
  return { id, internalName: `Text ${id}`, practitionerName: name, wording: 'Anything else you want to tell your care team?', format: { kind: 'free text', length: 'long', maxLength: null }, optional: true }
}

function dateQuestion(id: string, name: string): QuestionInput {
  return { id, internalName: `Date ${id}`, practitionerName: name, wording: 'When did it start?', format: { kind: 'date' }, optional: true }
}

test('T104 AC1 Set the scores of a single choice question', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await scored(dsl, fixed, [namedChoice('q1', 'Nausea')], async (sensor) => {
    const scores = [
      { value: 'never', score: 0 },
      { value: 'sometimes', score: 5 },
      { value: 'often', score: 9 },
    ]
    expect(await dsl.developer.setOptionScores(sensor, 'q1', scores), 'a developer sets the score of each option').toBeNull()
  })
  const view = await answerOf(dsl, g, [{ choose: 'Sometimes' }], ['Nausea'], (v) => v.options.length > 0)
  expect(optionScores(view), `each option carries the score set, read ${JSON.stringify(view.options)}`).toEqual([['Never', 0], ['Sometimes', 5], ['Often', 9]])
  expect(chosen(view), 'the answer carries the score of the option chosen').toEqual([['Sometimes', 5]])
})

test('T104 AC2 Set the scores of a multiple choice question', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const where: QuestionInput = {
    id: 'q1',
    internalName: 'Where q1',
    practitionerName: 'Pain location',
    wording: 'Where did you have pain?',
    format: {
      kind: 'multiple choice',
      options: [
        { label: 'Head', value: 'head' },
        { label: 'Back', value: 'back' },
        { label: 'Legs', value: 'legs' },
        { label: 'Arms', value: 'arms' },
      ],
      presentation: 'vertical list',
    },
  }
  const g = await scored(dsl, fixed, [where], async (sensor) => {
    const scores = [
      { value: 'head', score: 1 },
      { value: 'back', score: 2 },
      { value: 'legs', score: 4 },
      { value: 'arms', score: 8 },
    ]
    expect(await dsl.developer.setOptionScores(sensor, 'q1', scores), 'a developer sets the score of each option').toBeNull()
  })
  const view = await answerOf(dsl, g, [[{ toggle: 'Back' }, { toggle: 'Arms' }]], ['Pain location'], (v) => v.options.length > 0)
  expect(optionScores(view), `each option carries the score set, read ${JSON.stringify(view.options)}`).toEqual([['Head', 1], ['Back', 2], ['Legs', 4], ['Arms', 8]])
  expect(chosen(view), 'the answer carries the score of each option chosen').toEqual([['Back', 2], ['Arms', 8]])
})

test('T104 AC3 Set the scores of a yes / no question', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const fever: QuestionInput = { id: 'q1', internalName: 'Fever q1', practitionerName: 'Fever', wording: 'Did you have a fever?', format: { kind: 'yes / no' } }
  const g = await scored(dsl, fixed, [fever], async (sensor) => {
    const scores = [
      { value: 'yes', score: 3 },
      { value: 'no', score: 1 },
    ]
    expect(await dsl.developer.setOptionScores(sensor, 'q1', scores), 'a developer sets the score of its two options').toBeNull()
  })
  const view = await answerOf(dsl, g, [{ choose: 'Yes' }], ['Fever'], (v) => v.options.length > 0)
  expect(view.options.map((o) => o.score), `each option carries the score set, read ${JSON.stringify(view.options)}`).toEqual([3, 1])
  expect(view.options.filter((o) => o.chosen).map((o) => o.score), 'the answer carries the score of the option chosen').toEqual([3])
})

test('T104 AC4 Refuse an option left without a score', async ({ dsl }) => {
  const sensor = (await ownSensor(dsl, { label: 'Scored check', questions: [namedChoice('q1', 'Nausea')] })).name
  const absent = await dsl.developer.setOptionScores(sensor, 'q1', [
    { value: 'never', score: 0 },
    { value: 'often', score: 2 },
  ])
  expect(absent, 'scoring the options while leaving "Sometimes" out is refused with an error').toBeTruthy()
  const unset = await dsl.developer.setOptionScores(sensor, 'q1', [
    { value: 'never', score: 0 },
    { value: 'sometimes', score: null },
    { value: 'often', score: 2 },
  ])
  expect(unset, 'scoring the options while leaving "Sometimes" without a score is refused with an error').toBeTruthy()
})

test('T104 AC5 The score of a numeric value answer is the value entered', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await scored(dsl, fixed, [numericQuestion('q1', { practitionerName: 'Weight' }), numericQuestion('q2', { practitionerName: 'Waist', wording: 'What is your waist size?', optional: true })])
  const entered = await answerOf(dsl, g, [{ values: ['72.5'] }, 'nothing'], ['Weight'], settled)
  expect(entered.score, `the answer carries the value entered as its score, read ${JSON.stringify(entered)}`).toBe(72.5)
  const empty = await readAnswer(dsl, g, ['Waist'], settled)
  expect(empty.score, `answered without entering a value, it carries no score, read ${JSON.stringify(empty)}`).toBeNull()
})

test('T104 AC6 Each field of a dual numeric entry answer carries its own score', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const field = (label: string) => ({ label, unit: 'mm[Hg]', decimals: 0 as const, min: 0, max: 300 })
  const pressure: QuestionInput = {
    id: 'q1',
    internalName: 'Pressure q1',
    practitionerName: 'Blood pressure',
    wording: 'What is your blood pressure?',
    format: { kind: 'dual numeric entry', fields: [field('Systolic'), field('Diastolic')], presentation: 'free entry' },
  }
  const g = await scored(dsl, fixed, [pressure])
  const view = await answerOf(dsl, g, [{ values: ['127', '79'] }], ['Blood pressure'], (v) => v.fields.length > 0 || settled(v))
  expect(view.fields.map((f) => f.score), `each field carries the value entered in it as its score, read ${JSON.stringify(view)}`).toEqual([127, 79])
})

test('T104 AC7 Score a free text or date answer, filled or left empty (filled)', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await scored(dsl, fixed, [FIRST, freeText('q2', 'Comment'), dateQuestion('q3', 'Onset')])
  const text = await answerOf(dsl, g, [{ choose: 'Sometimes' }, { text: 'Slept badly all week' }, { values: [X] }], ['Comment'], settled)
  expect(text.score, `a filled free text carries the score 1, read ${JSON.stringify(text)}`).toBe(1)
  expect(text.given, 'the text entered is kept').toContain('Slept badly all week')
  const date = await readAnswer(dsl, g, ['Onset'], settled)
  expect(date.score, `a filled date carries the score 1, read ${JSON.stringify(date)}`).toBe(1)
  expect(date.given, 'the date entered is kept').toBeTruthy()
})

test('T104 AC7 Score a free text or date answer, filled or left empty (a free text made only of spaces)', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await scored(dsl, fixed, [FIRST, freeText('q2', 'Comment')])
  const view = await answerOf(dsl, g, [{ choose: 'Sometimes' }, { text: '    ' }], ['Comment'], settled)
  expect(view.score, `a free text made only of spaces carries the score 0, read ${JSON.stringify(view)}`).toBe(0)
})

test('T104 AC7 Score a free text or date answer, filled or left empty (a date left empty)', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await scored(dsl, fixed, [FIRST, dateQuestion('q2', 'Onset')])
  const view = await answerOf(dsl, g, [{ choose: 'Sometimes' }, 'nothing'], ['Onset'], settled)
  expect(view.score, `a date left empty carries the score 0, read ${JSON.stringify(view)}`).toBe(0)
})

test('T104 AC8 A question not posed carries no score unless its rule declares one', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const follow = namedChoice('q2', 'Nausea severity', { condition: { source: 'q1', operator: 'not equals', values: ['never'] } })
  const g = await scored(dsl, fixed, [namedChoice('q1', 'Nausea'), follow], async (sensor) => {
    for (const q of ['q1', 'q2']) {
      const scores = [
        { value: 'never', score: 0 },
        { value: 'sometimes', score: 1 },
        { value: 'often', score: 2 },
      ]
      expect(await dsl.developer.setOptionScores(sensor, q, scores), `the options of ${q} are scored, no score declared for not asked`).toBeNull()
    }
  })
  const view = await answerOf(dsl, g, [{ choose: 'Never' }], ['Nausea severity'], (v) => v.unanswered !== null)
  expect(view.unanswered, `the hidden question is recorded as not posed because of its condition, read ${JSON.stringify(view)}`).toBe('not asked')
  expect([view.score, view.grade], 'it carries no score and no grade').toEqual([null, null])
})

test('T104 AC8 A question not posed carries no score unless its rule declares one (the seeded pain-24h)', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await ownQuestionnaire(dsl, fixed, [PAIN_24H], { anchorDay: X, at: NOW, label: 'Pain check' })
  const view = await answerOf(dsl, g, [{ choose: 'Never' }], painQuestion('severity'), (v) => v.unanswered !== null)
  expect(view.unanswered, `severity, hidden because frequency is "Never", is recorded as not asked, read ${JSON.stringify(view)}`).toBe('not asked')
  // not observable: the score 0 it carries - the view of an answer (T132) reads "Not asked" for it and states no score for a question
  // without an answer (T131 reads none for a skipped one); the sensor score of T103 is the only reading of it, and T103 AC2 checks it
})
