import type { AnswerEvaluationView, Dsl, Grade, QuestionInput } from '../dsl'
import { test, expect, judgedFrom, type Fixed } from '../fixed'
import {
  type Answering,
  type AnswerStep,
  answerEvaluationOf,
  answerWith,
  namedChoice,
  ownQuestionnaire,
  ownSensor,
  PAIN_24H,
  painQuestion,
  parisAt,
  practitionerOnNewDevice,
  scoreChoice,
} from './given'

// Grades are set by a developer operation (no screen). The grade an answer carries is first shown by the view of one answer of an
// evaluation (T132: each option with its score and its grade, the answer's grade): every criterion is judged from it. Each scenario's
// patient answers a questionnaire of its own on day X, inside its window (opening at 10:00, Europe/Paris).
const X = '2027-01-11'
const NOW = parisAt(X, '10:05')

/** A Sensor of its own with these questions, set up by `configure`, then a signed-in patient whose questionnaire composes it, on day X. */
async function graded(dsl: Dsl, fixed: Fixed, questions: QuestionInput[], configure: (sensor: string) => Promise<void>): Promise<Answering> {
  const sensor = (await ownSensor(dsl, { label: 'Graded check', questions })).name
  await configure(sensor)
  return ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: NOW })
}

/** The practitioner, on a new device, reads the answer to the question whose line reads one of `names`. */
async function readAnswer(dsl: Dsl, g: Answering, names: string[], ready: (v: AnswerEvaluationView) => boolean): Promise<AnswerEvaluationView> {
  return answerEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, g.module, names, ready)
}

async function answerOf(dsl: Dsl, g: Answering, steps: AnswerStep[], names: string[], ready: (v: AnswerEvaluationView) => boolean): Promise<AnswerEvaluationView> {
  expect(await answerWith(g.patientApp, g.module, steps), 'the patient sends the answers').toBeNull()
  return readAnswer(dsl, g, names, ready)
}

const withOptions = (v: AnswerEvaluationView) => v.options.length > 0
const chosenGrades = (v: AnswerEvaluationView) => v.options.filter((o) => o.chosen).map((o) => [o.label, o.grade])

/** Sets these grades on the options of `question`; expects it accepted. */
async function gradeOptions(dsl: Dsl, sensor: string, question: string, grades: { value: string; grade: Grade | null }[]): Promise<void> {
  expect(await dsl.developer.setOptionGrades(sensor, question, grades), `a developer sets the grade of each option of ${question}`).toBeNull()
}

const NEVER_SOMETIMES_OFTEN: { value: string; grade: Grade }[] = [
  { value: 'never', grade: 'NONE' },
  { value: 'sometimes', grade: 'MODERATE' },
  { value: 'often', grade: 'SEVERE' },
]

test('T105 AC1 Set the grades of a single choice question', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await graded(dsl, fixed, [namedChoice('q1', 'Nausea')], async (sensor) => {
    await scoreChoice(dsl, sensor, 'q1')
    await gradeOptions(dsl, sensor, 'q1', NEVER_SOMETIMES_OFTEN)
  })
  const view = await answerOf(dsl, g, [{ choose: 'Often' }], ['Nausea'], withOptions)
  expect(view.options.map((o) => o.grade), `each option carries the grade set, read ${JSON.stringify(view.options)}`).toEqual(['NONE', 'MODERATE', 'SEVERE'])
  expect(chosenGrades(view), 'the answer carries the grade of the option chosen').toEqual([['Often', 'SEVERE']])
})

test('T105 AC2 Set the grades of a multiple choice question', async ({ dsl, fixed }) => {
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
      ],
      presentation: 'vertical list',
    },
  }
  const g = await graded(dsl, fixed, [where], async (sensor) => {
    const scores = [
      { value: 'head', score: 3 },
      { value: 'back', score: 2 },
      { value: 'legs', score: 1 },
    ]
    expect(await dsl.developer.setOptionScores(sensor, 'q1', scores), 'the options are scored').toBeNull()
    await gradeOptions(dsl, sensor, 'q1', [
      { value: 'head', grade: 'SEVERE' },
      { value: 'back', grade: 'MODERATE' },
      { value: 'legs', grade: 'NORMAL' },
    ])
  })
  const view = await answerOf(dsl, g, [[{ toggle: 'Head' }, { toggle: 'Legs' }]], ['Pain location'], withOptions)
  expect(chosenGrades(view), `the answer carries the grade of each option chosen, read ${JSON.stringify(view.options)}`).toEqual([['Head', 'SEVERE'], ['Legs', 'NORMAL']])
})

test('T105 AC3 Set the grades of a yes / no question', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const fever: QuestionInput = { id: 'q1', internalName: 'Fever q1', practitionerName: 'Fever', wording: 'Did you have a fever?', format: { kind: 'yes / no' } }
  const g = await graded(dsl, fixed, [fever], async (sensor) => {
    const scores = [
      { value: 'yes', score: 1 },
      { value: 'no', score: 0 },
    ]
    expect(await dsl.developer.setOptionScores(sensor, 'q1', scores), 'its two options are scored').toBeNull()
    await gradeOptions(dsl, sensor, 'q1', [
      { value: 'yes', grade: 'SEVERE' },
      { value: 'no', grade: 'NONE' },
    ])
  })
  const view = await answerOf(dsl, g, [{ choose: 'Yes' }], ['Fever'], withOptions)
  expect(view.options.map((o) => o.grade), `each option carries the grade set, read ${JSON.stringify(view.options)}`).toEqual(['SEVERE', 'NONE'])
  expect(view.options.filter((o) => o.chosen).map((o) => o.grade), 'the answer carries the grade of the option chosen').toEqual(['SEVERE'])
})

test('T105 AC4 Grade a free text answer, filled or not', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const text = (id: string, name: string): QuestionInput => ({
    id,
    internalName: `Text ${id}`,
    practitionerName: name,
    wording: `${name}: anything to tell your care team?`,
    format: { kind: 'free text', length: 'long', maxLength: null },
    optional: true,
  })
  const g = await graded(dsl, fixed, [namedChoice('first', 'Tiredness'), text('q2', 'Comment'), text('q3', 'Other comment')], async (sensor) => {
    for (const q of ['q2', 'q3']) expect(await dsl.developer.setFilledGrades(sensor, q, { filled: 'MODERATE', notFilled: 'NORMAL' }), `the grades of ${q} are set`).toBeNull()
  })
  const settled = (v: AnswerEvaluationView) => v.grade !== null || v.given !== null || v.unanswered !== null
  const filled = await answerOf(dsl, g, [{ choose: 'Sometimes' }, { text: 'Headache at night' }, 'nothing'], ['Comment'], settled)
  expect(filled.grade, `a filled answer carries the first grade, read ${JSON.stringify(filled)}`).toBe('MODERATE')
  const empty = await readAnswer(dsl, g, ['Other comment'], settled)
  expect(empty.grade, `an answer not filled carries the second, read ${JSON.stringify(empty)}`).toBe('NORMAL')
})

test('T105 AC5 An option with no grade set carries no grade', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await graded(dsl, fixed, [namedChoice('q1', 'Nausea')], (sensor) => scoreChoice(dsl, sensor, 'q1'))
  const view = await answerOf(dsl, g, [{ choose: 'Sometimes' }], ['Nausea'], withOptions)
  expect(chosenGrades(view), `the answer carries no grade, read ${JSON.stringify(view)}`).toEqual([['Sometimes', null]])
  expect(view.grade, 'no grade is read for it').toBeNull()
})

test('T105 AC6 A seeded answer is graded through its grade scale', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await ownQuestionnaire(dsl, fixed, [PAIN_24H], { anchorDay: X, at: NOW, label: 'Pain check' })
  const view = await answerOf(dsl, g, [{ choose: 'Rarely' }, { choose: 'Severe' }, { choose: 'Not at all' }], painQuestion('severity'), withOptions)
  const answer = view.options.filter((o) => o.chosen).map((o) => [o.label, o.score, o.grade])
  expect(answer, `"Severe" carries the score 3 and the grade SEVERE, read ${JSON.stringify(view.options)}`).toEqual([['Severe', 3, 'SEVERE']])
})
