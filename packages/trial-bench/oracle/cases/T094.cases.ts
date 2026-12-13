import type { Dsl, QuestionInput, QuestionScreenView } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import { answeringPatient, choiceQuestion, compact, numericQuestion, parisAt } from './given'

// Each scenario starts a questionnaire of its own (T093) on day X, inside its window. The counter wording "Question N/Total" is the
// ticket's; it is compared with its whitespace removed. Stored values and answer times are not observable: no screen shows an answer set
// before the evaluations (T128-T132).
const X = '2027-01-11'
const NOW = parisAt(X, '10:05')

const choice = (id: string, wording: string, overrides: Partial<QuestionInput> = {}) => choiceQuestion(id, { wording, ...overrides })
const selected = (view: QuestionScreenView | null) => (view?.options ?? []).filter((o) => o.selected).map((o) => o.label)

/** A patient who started a questionnaire of its own made of these Sensors' questions, on its first question. */
async function started(dsl: Dsl, fixed: Fixed, sensors: QuestionInput[][]) {
  return answeringPatient(dsl, fixed, sensors, { anchorDay: X, at: NOW, start: true })
}

test('T094 AC1 Navigate forward and backward with answers saved and counter shown', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const { patientApp: patient } = await started(dsl, fixed, [[choice('q1', 'First question?'), choice('q2', 'Second question?'), choice('q3', 'Third question?')]])
  const first = await patient.questionScreen()
  expect(compact(first?.counter), `read "${first?.counter}"`).toBe(compact('Question 1/3'))
  await patient.answerQuestion({ choose: 'Sometimes' })
  await patient.nextQuestion()
  const second = await patient.questionScreen()
  expect(second?.wording, 'Next shows the next question').toBe('Second question?')
  expect(compact(second?.counter), `read "${second?.counter}"`).toBe(compact('Question 2/3'))
  await patient.answerQuestion({ choose: 'Often' })
  await patient.previousQuestion()
  const back = await patient.questionScreen()
  expect(back?.wording, 'going back shows the previous question').toBe('First question?')
  expect(selected(back), 'its answer was saved before navigating').toEqual(['Sometimes'])
  await patient.nextQuestion()
  expect(selected(await patient.questionScreen()), 'the answer of the question left by going back was saved too').toEqual(['Often'])
  await patient.previousQuestion()
  await patient.previousQuestion()
  expect((await patient.questionnaireScreen()).screen, 'going back from the first question leads to the Introduction').toBe('introduction')
  // not observable: the time each answer was given
})

/** A parent question (Never / Sometimes / Often) whose child shows unless it is answered "Never", then a last question in another Sensor. */
const WITH_CHILD: QuestionInput[][] = [
  [
    choice('parent', 'Did you have pain?'),
    choice('child', 'Where was the pain?', { condition: { source: 'parent', operator: 'not equals', values: ['never'] } }),
  ],
  [choice('last', 'How did you sleep?')],
]

test('T094 AC2 Conditional child questions are inserted and counted', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const { patientApp: patient } = await started(dsl, fixed, WITH_CHILD)
  expect(compact((await patient.questionScreen())?.counter).startsWith(compact('Question 1/')), 'precondition: the parent is the first question').toBe(true)
  await patient.answerQuestion({ choose: 'Often' })
  await patient.nextQuestion()
  const child = await patient.questionScreen()
  expect(child?.wording, 'the triggered child question is inserted after the parent').toBe('Where was the pain?')
  expect(compact(child?.counter), `the child shows the counter "Question 1b/Total", read "${child?.counter}"`).toMatch(/^question1b\/\d+$/)
})

test('T094 AC3 Deselecting a parent option clears its children', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const { patientApp: patient } = await started(dsl, fixed, WITH_CHILD)
  await patient.answerQuestion({ choose: 'Often' })
  await patient.nextQuestion()
  await patient.answerQuestion({ choose: 'Sometimes' })
  const withChild = Number(compact((await patient.questionScreen())?.counter).split('/')[1])
  expect(withChild, 'precondition: the child shows a total').toBeGreaterThan(0)
  await patient.previousQuestion()
  await patient.answerQuestion({ choose: 'Never' })
  await patient.nextQuestion()
  const next = await patient.questionScreen()
  expect(next?.wording, 'the child left the sequence: Next goes to the following question').toBe('How did you sleep?')
  expect(compact(next?.counter), `the total decreased by the removed child and the positions stay contiguous, read "${next?.counter}"`).toBe(compact(`Question 2/${withChild - 1}`))
  await patient.previousQuestion()
  await patient.answerQuestion({ choose: 'Often' })
  await patient.nextQuestion()
  const again = await patient.questionScreen()
  expect(again?.wording, 'the child comes back when triggered again').toBe('Where was the pain?')
  expect(selected(again), 'its former answer was cleared').toEqual([])
})

test('T094 AC4 Required question blocks Next until answered', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const { patientApp: patient } = await started(dsl, fixed, [[choice('q1', 'First question?'), choice('q2', 'Optional question?', { optional: true }), choice('q3', 'Last question?')]])
  const required = await patient.questionScreen()
  expect(required?.primary.enabled, 'a required question with no answer: Next is disabled').toBe(false)
  await patient.answerQuestion({ choose: 'Never' })
  expect((await patient.questionScreen())?.primary.enabled, 'once answered, Next is enabled').toBe(true)
  await patient.nextQuestion()
  const optional = await patient.questionScreen()
  expect(optional?.wording, 'precondition: the optional question is shown').toBe('Optional question?')
  expect(optional?.primary.enabled, 'an optional question with no answer: Next is disabled').toBe(false)
  expect(optional?.skip, '"Skip" is displayed').not.toBeNull()
  expect(optional?.skip?.enabled, 'and active').toBe(true)
  await patient.skipQuestion()
  expect((await patient.questionScreen())?.wording, 'skipping moves on').toBe('Last question?')
})

const FREQUENCY: QuestionInput = {
  id: 'frequency',
  internalName: 'Frequency',
  wording: 'How frequently did you feel nauseated?',
  format: {
    kind: 'single choice',
    options: [
      { label: 'Never', value: 'never' },
      { label: 'Rarely', value: 'rarely' },
      { label: 'Occasionally', value: 'occasionally' },
      { label: 'Frequently', value: 'frequently' },
      { label: 'Almost constantly', value: 'almost-constantly' },
    ],
    presentation: 'vertical list',
  },
}

const MULTIPLE: QuestionInput = {
  id: 'where',
  internalName: 'Where',
  wording: 'Where did it hurt?',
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

test('T094 AC5 Answer a single choice and a multiple choice question (single choice)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const { patientApp: patient } = await started(dsl, fixed, [[FREQUENCY, choice('q2', 'Last question?')]])
  await patient.answerQuestion({ choose: 'Rarely' })
  await patient.answerQuestion({ choose: 'Never' })
  expect(selected(await patient.questionScreen()), 'only "Never" is selected').toEqual(['Never'])
  await patient.nextQuestion()
  await patient.previousQuestion()
  expect(selected(await patient.questionScreen()), 'on Next, "Never" was kept as the answer').toEqual(['Never'])
  // not observable: the stored value `never` in the answer set (no screen shows an answer set before T132)
})

test('T094 AC5 Answer a single choice and a multiple choice question (multiple choice)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const { patientApp: patient } = await started(dsl, fixed, [[MULTIPLE, choice('q2', 'Last question?')]])
  await patient.answerQuestion({ toggle: 'Head' })
  expect(selected(await patient.questionScreen()), 'a click selects only that option').toEqual(['Head'])
  await patient.answerQuestion({ toggle: 'Legs' })
  expect(selected(await patient.questionScreen()), 'a second click leaves the first option selected').toEqual(['Head', 'Legs'])
  await patient.answerQuestion({ toggle: 'Head' })
  expect(selected(await patient.questionScreen()), 'clicking a selected option deselects only that one').toEqual(['Legs'])
  await patient.nextQuestion()
  await patient.previousQuestion()
  expect(selected(await patient.questionScreen()), 'on Next, the list of the selected options was kept as the answer').toEqual(['Legs'])
})

test('T094 AC6 A numeric question enforces its configured bounds', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  // kg, one decimal, 20 to 300
  const { patientApp: patient } = await started(dsl, fixed, [[numericQuestion('q1'), choice('q2', 'Last question?')]])
  await patient.answerQuestion({ values: ['10'] })
  const outside = await patient.questionScreen()
  expect(outside?.primary.enabled, 'a value below the minimum keeps Next disabled').toBe(false)
  const error = outside?.errors.join(' ') ?? ''
  expect(['20', '300', 'kg'].every((part) => error.includes(part)), `an inline error gives the valid range in kg, read "${error}"`).toBe(true)
  await patient.answerQuestion({ values: ['72.5'] })
  const inside = await patient.questionScreen()
  expect(inside?.primary.enabled, 'a value within the bounds enables Next').toBe(true)
  expect(inside?.errors, 'and no error is shown').toEqual([])
  await patient.nextQuestion()
  expect((await patient.questionScreen())?.wording, 'Next moves on').toBe('Last question?')
  // not observable: the value stored in kg, with no conversion
})

test('T094 AC7 A vital sign with no bound, in its seeded unit', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const { patientApp: patient } = await answeringPatient(dsl, fixed, { module: 'Vital signs' }, { anchorDay: X, at: NOW, start: true })
  const question = await patient.questionScreen()
  expect(question?.wording, 'precondition: the body temperature question').toBe('What is your body temperature?')
  expect(question?.fields.map((f) => compact(f.unit)), `the value is entered in °F, read ${JSON.stringify(question?.fields)}`).toEqual([compact('°F')])
  await patient.answerQuestion({ values: ['99.1'] })
  expect((await patient.questionScreen())?.primary.enabled, '99.1 is accepted').toBe(true)
  await patient.answerQuestion({ values: ['250.0'] })
  const unbounded = await patient.questionScreen()
  expect(unbounded?.primary.enabled, 'a question with no bound accepts any value').toBe(true)
  expect(unbounded?.errors, 'with no error').toEqual([])
  await patient.answerQuestion({ values: ['99.1'] })
  await patient.nextQuestion()
  await patient.previousQuestion()
  expect((await patient.questionScreen())?.fields.map((f) => f.value), '99.1 was kept as the answer').toEqual(['99.1'])
  const offered = (await patient.questionScreen())?.specialAnswers.map((s) => s.label) ?? []
  expect(offered, 'the special answer "Not measured" is offered').toContain('Not measured')
  await patient.answerQuestion({ special: 'Not measured' })
  const special = await patient.questionScreen()
  expect(special?.specialAnswers.filter((s) => s.selected).map((s) => s.label), '"Not measured" is chosen instead').toEqual(['Not measured'])
  expect(special?.primary.enabled, 'and Next can be triggered').toBe(true)
  // not observable: 99.1 stored in °F, and the special answer stored as `not-measured` (no screen shows an answer set before T132)
})

test('T094 AC8 Free text enforces the maximum length', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const text: QuestionInput = { id: 'q1', internalName: 'Comment', wording: 'Anything to add?', format: { kind: 'free text', length: 'short', maxLength: 10 } }
  const { patientApp: patient } = await started(dsl, fixed, [[text, choice('q2', 'Last question?')]])
  await patient.answerQuestion({ text: 'abc' })
  const typing = await patient.questionScreen()
  expect(compact(typing?.textCounter?.text), `the counter reads "X / maxLength", read "${typing?.textCounter?.text}"`).toBe(compact('3 / 10'))
  expect(typing?.textCounter?.error, 'below the maximum, no error state').toBe(false)
  await patient.answerQuestion({ text: 'abcdefghijklmno' })
  const full = await patient.questionScreen()
  expect(full?.fields[0]?.value, 'input beyond the maximum length is blocked').toBe('abcdefghij')
  expect(compact(full?.textCounter?.text), `read "${full?.textCounter?.text}"`).toBe(compact('10 / 10'))
  expect(full?.textCounter?.error, 'the counter shows an error state').toBe(true)
})
