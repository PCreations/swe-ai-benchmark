import type { AnswerEvaluationView, Dsl, QuestionInput } from '../dsl'
import { test, expect, judgedFrom } from '../fixed'
import { type Answering, answerEvaluationOf, answerWith, namedChoice, ownQuestionnaire, ownSensor, parisAt, practitionerOnNewDevice } from './given'

// Grades are set by a developer operation (no screen). The grade a date answer carries is first shown by the view of one answer of an
// evaluation (T132): both criteria are judged from it. The patient answers a questionnaire of its own on day X, inside its window; the
// date questions follow a required first question, so that they can be optional and left empty (the last one, then sent).
const X = '2027-01-11'
const NOW = parisAt(X, '10:05')

function dateQuestion(id: string, name: string): QuestionInput {
  return { id, internalName: `Date ${id}`, practitionerName: name, wording: `${name}: when did it happen?`, format: { kind: 'date' }, optional: true }
}

async function readAnswer(dsl: Dsl, g: Answering, name: string): Promise<AnswerEvaluationView> {
  const ready = (v: AnswerEvaluationView) => v.grade !== null || v.given !== null || v.unanswered !== null || v.score !== null
  return answerEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, g.module, [name], ready)
}

test('T107 AC1 Grade a date answer, filled or not', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const sensor = (await ownSensor(dsl, { label: 'Dated check', questions: [namedChoice('first', 'Tiredness'), dateQuestion('q2', 'Onset'), dateQuestion('q3', 'Recovery')] })).name
  for (const q of ['q2', 'q3']) expect(await dsl.developer.setFilledGrades(sensor, q, { filled: 'MODERATE', notFilled: 'NORMAL' }), `the grades of ${q} are set`).toBeNull()
  const g = await ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: NOW })
  expect(await answerWith(g.patientApp, g.module, [{ choose: 'Sometimes' }, { values: ['2027-01-08'] }, 'nothing']), 'the patient sends the answers').toBeNull()
  const filled = await readAnswer(dsl, g, 'Onset')
  expect(filled.grade, `a filled date carries the first grade, read ${JSON.stringify(filled)}`).toBe('MODERATE')
  const empty = await readAnswer(dsl, g, 'Recovery')
  expect(empty.grade, `a date not filled carries the second, read ${JSON.stringify(empty)}`).toBe('NORMAL')
})

test('T107 AC2 A date answer with no grade set carries no grade', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const sensor = (await ownSensor(dsl, { label: 'Dated check', questions: [namedChoice('first', 'Tiredness'), dateQuestion('q2', 'Onset')] })).name
  const g = await ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: NOW })
  expect(await answerWith(g.patientApp, g.module, [{ choose: 'Sometimes' }, { values: ['2027-01-08'] }]), 'the patient fills the date and sends').toBeNull()
  const view = await readAnswer(dsl, g, 'Onset')
  expect(view.given, `precondition: the date is answered, read ${JSON.stringify(view)}`).toBeTruthy()
  expect(view.grade, 'with no grade set, it carries no grade').toBeNull()
})
