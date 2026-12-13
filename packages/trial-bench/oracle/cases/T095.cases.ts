import type { Dsl, QuestionInput } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import { type Answering, answeringPatient, choiceQuestion, countOf, expectAgendaStatus, fold, parisAt, practitionerOnNewDevice } from './given'

// Each scenario starts a questionnaire of its own (T093) on day X, inside its window, and gives every question a valid answer up to the
// last one. A successful submission is seen as the Confirmation screen, the questionnaire leaving the Journal (T092) and its control point
// reading complete in the agenda (T090). The completion time, the active duration, the late flag and the submitted payload are shown on no
// screen: not observable.
const X = '2027-01-11'
const NOW = parisAt(X, '10:05')

const TWO = [[choiceQuestion('q1', { wording: 'First question?' }), choiceQuestion('q2', { wording: 'Last question?' })]]

/** A patient on the last question of a two-question questionnaire of its own, the first one answered. */
async function onLastQuestion(dsl: Dsl, fixed: Fixed, sensors: QuestionInput[][] = TWO): Promise<Answering> {
  const g = await answeringPatient(dsl, fixed, sensors, { anchorDay: X, at: NOW, start: true })
  await g.patientApp.answerQuestion({ choose: 'Sometimes' })
  await g.patientApp.nextQuestion()
  expect((await g.patientApp.questionScreen())?.wording, 'precondition: the last question is shown').toBe('Last question?')
  return g
}

/** Expects the questionnaire answered: gone from the Journal, and its control point complete in the agenda. */
async function expectReceived(dsl: Dsl, g: Answering): Promise<void> {
  expect(countOf(await g.patientApp.pendingQuestionnaires(), g.module), 'the questionnaire leaves the Journal').toBe(0)
  await expectAgendaStatus(await practitionerOnNewDevice(dsl, g.team.email), g.id, X, 'complete', 'the capture is RECEIVED: its control point reads complete')
}

test('T095 AC1 Last question shows the send action (a required last question)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await onLastQuestion(dsl, fixed)
  const last = await g.patientApp.questionScreen()
  expect(fold(last?.primary.label ?? ''), `the primary button reads "Send my answers" instead of "Next", read "${last?.primary.label}"`).toBe(fold('Send my answers'))
  expect(last?.primary.enabled, 'the last question is required: the button is disabled while it has no answer').toBe(false)
  await g.patientApp.answerQuestion({ choose: 'Often' })
  expect((await g.patientApp.questionScreen())?.primary.enabled, 'once it is answered, the button is enabled').toBe(true)
})

test('T095 AC1 Last question shows the send action (an optional last question)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await onLastQuestion(dsl, fixed, [[choiceQuestion('q1', { wording: 'First question?' }), choiceQuestion('q2', { wording: 'Last question?', optional: true })]])
  const last = await g.patientApp.questionScreen()
  expect(fold(last?.primary.label ?? ''), `read "${last?.primary.label}"`).toBe(fold('Send my answers'))
  expect(last?.primary.enabled, 'the last question is optional: the button is active immediately').toBe(true)
})

test('T095 AC2 Send the answers successfully', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await onLastQuestion(dsl, fixed)
  await g.patientApp.answerQuestion({ choose: 'Often' })
  const sent = await g.patientApp.sendAnswersWatching()
  expect(sent.loadingShown, 'the button enters a loading state while the submission is in flight').toBe(true)
  expect(sent.refusal, 'once the API answers, I am taken to the Confirmation screen').toBeNull()
  expect((await g.patientApp.questionnaireScreen()).screen).toBe('confirmation')
  await expectReceived(dsl, g)
  // not observable: the completion time, the active duration, the late flag and the payload sent, shown on no screen
})

test('T095 AC3 Submission failure keeps me on the send screen', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await onLastQuestion(dsl, fixed)
  await g.patientApp.answerQuestion({ choose: 'Often' })
  const failed = await g.patientApp.sendAnswersOffline()
  expect(failed, 'an error message is displayed').toBeTruthy()
  const still = await g.patientApp.questionScreen()
  expect(still?.wording, 'I remain on the send screen').toBe('Last question?')
  expect(still?.options.filter((o) => o.selected).map((o) => o.label), 'with my answer preserved').toEqual(['Often'])
  await g.patientApp.previousQuestion()
  expect((await g.patientApp.questionScreen())?.options.filter((o) => o.selected).map((o) => o.label), 'and my earlier answers too').toEqual(['Sometimes'])
  await g.patientApp.nextQuestion()
  expect(await g.patientApp.sendPreparedAnswers(), 'once the network is back, the same answers are sent').toBeNull()
  await expectReceived(dsl, g)
})

test('T095 AC4 Double submission is prevented client-side and reconciled server-side (a second click)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await onLastQuestion(dsl, fixed)
  await g.patientApp.answerQuestion({ choose: 'Often' })
  expect(await g.patientApp.sendAnswersClickingTwice(), 'the second click is ignored: the submission ends on the Confirmation screen, with no error').toBeNull()
  await expectReceived(dsl, g)
  // not observable: that no second request is issued, and that no duplicate clinical record exists - shown on no screen
})

test('T095 AC4 Double submission is prevented client-side and reconciled server-side (a lost response)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await onLastQuestion(dsl, fixed)
  await g.patientApp.answerQuestion({ choose: 'Often' })
  // the client may retry on its own or leave the retry to the patient: a retry from the send screen is made when it did not
  const first = await g.patientApp.sendAnswersLosingResponse()
  const outcome = first === null ? null : await g.patientApp.sendPreparedAnswers()
  expect(outcome, 'the retry with the same session is reconciled and treated as a success: the Confirmation screen is reached').toBeNull()
  await expectReceived(dsl, g)
})
