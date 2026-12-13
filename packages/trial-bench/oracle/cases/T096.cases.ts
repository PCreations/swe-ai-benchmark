import type { Dsl, JournalCard, Patient, QuestionScreenView } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import { type Answering, answeringPatient, choiceQuestion, compact, fold, parisAt, PASSWORD, patientOnNewDevice, plusDays } from './given'

// Each scenario starts a questionnaire of its own (T093) with three questions, in a window opening at 10:00 (Europe/Paris) on day X and
// closing three days after it. Past day X the task is in its grace period. The active-time timer and the session's time counters are
// shown on no screen: not observable.
const X = '2027-01-11'
const at = (n: number, time: string) => parisAt(plusDays(X, n), time)

const THREE = [[choiceQuestion('q1', { wording: 'First question?' }), choiceQuestion('q2', { wording: 'Second question?' }), choiceQuestion('q3', { wording: 'Last question?' })]]

const selected = (view: QuestionScreenView | null) => (view?.options ?? []).filter((o) => o.selected).map((o) => o.label)
const offers = (actions: string[], label: string) => actions.some((a) => fold(a) === fold(label))
const offersResume = (actions: string[]) => actions.some((a) => fold(a).includes('resume'))

/** A patient who started the questionnaire at `start`, answered the first question "Sometimes" and is on the second one. */
async function onSecondQuestion(dsl: Dsl, fixed: Fixed, start: string): Promise<Answering> {
  const g = await answeringPatient(dsl, fixed, THREE, { anchorDay: X, at: start, close: 3, start: true })
  await g.patientApp.answerQuestion({ choose: 'Sometimes' })
  await g.patientApp.nextQuestion()
  expect((await g.patientApp.questionScreen())?.wording, 'precondition: the second question is shown').toBe('Second question?')
  return g
}

/** Closes the question screen and leaves through the exit confirmation. */
async function leave(patient: Patient): Promise<void> {
  await patient.closeQuestionScreen()
  await patient.answerExitConfirmation('leave')
}

/**
 * After the clock moved, keeps the same browser (an in-progress session may be held by the browser it was started in): when its patient
 * session ended meanwhile, signs the patient in again there.
 */
async function sameBrowserLater(g: Answering): Promise<void> {
  await g.patientApp.useApp()
  if ((await g.patientApp.screen()).screen === 'sign-in') expect(await g.patientApp.signIn(g.email!, PASSWORD), 'the patient signs in again in the same browser').toBeNull()
}

/** The Journal card of `module`, expected listed once. */
async function cardOf(patient: Patient, module: string): Promise<JournalCard> {
  const cards = (await patient.journalCards()).filter((c) => fold(c.name) === fold(module))
  expect(cards.length, `the Journal shows one card for ${module}, read ${JSON.stringify(cards)}`).toBe(1)
  return cards[0]
}

test('T096 AC1 Exit confirmation preserves the in-progress session (Leave)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await onSecondQuestion(dsl, fixed, at(0, '10:05'))
  await g.patientApp.closeQuestionScreen()
  const exit = await g.patientApp.exitConfirmation()
  expect(exit, 'closing the question screen shows the exit confirmation').not.toBeNull()
  expect(offers(exit!.choices, 'Leave') && offers(exit!.choices, 'Continue questionnaire'), `it offers "Leave" and "Continue questionnaire", read ${JSON.stringify(exit!.choices)}`).toBe(true)
  await g.patientApp.answerExitConfirmation('leave')
  expect((await g.patientApp.questionnaireScreen()).screen, '"Leave" takes me to the Journal').toBe('journal')
  expect((await cardOf(g.patientApp, g.module)).inProgress, 'the session remains in progress').toBe(true)
  await g.patientApp.openJournalCard(g.module)
  await g.patientApp.startFromIntroduction()
  expect((await g.patientApp.questionScreen())?.wording, 'it resumes where I left').toBe('Second question?')
  await g.patientApp.previousQuestion()
  expect(selected(await g.patientApp.questionScreen()), 'with my answers preserved').toEqual(['Sometimes'])
})

/** On the second question, answered "Often", closes the screen and answers the exit confirmation with `choice`; expects to stay on it. */
async function stayOn(dsl: Dsl, fixed: Fixed, choice: 'continue' | 'outside'): Promise<void> {
  const g = await onSecondQuestion(dsl, fixed, at(0, '10:05'))
  await g.patientApp.answerQuestion({ choose: 'Often' })
  await g.patientApp.closeQuestionScreen()
  expect(await g.patientApp.exitConfirmation(), 'precondition: the exit confirmation is shown').not.toBeNull()
  await g.patientApp.answerExitConfirmation(choice)
  expect(await g.patientApp.exitConfirmation(), 'the confirmation closes').toBeNull()
  const current = await g.patientApp.questionScreen()
  expect(current?.wording, 'I stay on the current screen').toBe('Second question?')
  expect(selected(current), 'its answer untouched').toEqual(['Often'])
}

test('T096 AC1 Exit confirmation preserves the in-progress session (Continue questionnaire)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  await stayOn(dsl, fixed, 'continue')
})

test('T096 AC1 Exit confirmation preserves the in-progress session (a click outside it)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  await stayOn(dsl, fixed, 'outside')
})

test('T096 AC2 Resume a fresh session from the Journal and Introduction', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await onSecondQuestion(dsl, fixed, at(0, '10:05'))
  await leave(g.patientApp)
  const card = await cardOf(g.patientApp, g.module)
  expect(card.inProgress, 'the task card displays a progress indicator').toBe(true)
  expect(card.gracePeriod, 'on the control point day, no "Grace period"').toBe(false)
  await g.patientApp.openJournalCard(g.module)
  const intro = await g.patientApp.questionnaireIntroduction()
  expect(offers(intro?.actions ?? [], 'Resume questionnaire'), `the action reads "Resume questionnaire", read ${JSON.stringify(intro?.actions)}`).toBe(true)
  expect(intro?.progress, 'the number of questions already answered out of the total is displayed').toEqual({ answered: 1, total: 3 })
  await g.patientApp.startFromIntroduction()
  const resumed = await g.patientApp.questionScreen()
  expect(resumed?.wording, 'I continue from the saved question').toBe('Second question?')
  expect(compact(resumed?.counter), `read "${resumed?.counter}"`).toBe(compact('Question 2/3'))
  await g.patientApp.previousQuestion()
  expect(selected(await g.patientApp.questionScreen()), 'with all prior answers intact').toEqual(['Sometimes'])
})

test('T096 AC2 Resume a fresh session from the Journal and Introduction (in its grace period)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  // started on day X at 20:00, read the next morning: past the on-time deadline, the session less than 24 hours old
  const g = await onSecondQuestion(dsl, fixed, at(0, '20:00'))
  await leave(g.patientApp)
  await fixed.clock.set(at(1, '10:05'))
  await sameBrowserLater(g)
  const card = await cardOf(g.patientApp, g.module)
  expect(card.inProgress, 'the task card displays a progress indicator').toBe(true)
  expect(card.gracePeriod, 'and "Grace period", past the on-time deadline').toBe(true)
})

test('T096 AC3 Stale session (24-hour rule) is cleared', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await onSecondQuestion(dsl, fixed, at(0, '10:05'))
  await leave(g.patientApp)
  await fixed.clock.set(at(1, '10:06'))
  await sameBrowserLater(g)
  await g.patientApp.openJournalCard(g.module)
  const intro = await g.patientApp.questionnaireIntroduction()
  expect(intro, 'the Introduction is shown').not.toBeNull()
  expect(intro!.notices.length, 'a quiet message indicates the previous session has expired').toBeGreaterThan(0)
  expect(offers(intro!.actions, 'Start questionnaire'), `the start entry is presented, read ${JSON.stringify(intro!.actions)}`).toBe(true)
  expect(offersResume(intro!.actions), 'no "Resume questionnaire"').toBe(false)
  await g.patientApp.startFromIntroduction()
  const first = await g.patientApp.questionScreen()
  expect(first?.wording, 'starting begins again at the first question').toBe('First question?')
  expect(selected(first), 'the session was cleared: its former answer is gone').toEqual([])
})

test('T096 AC4 Task already completed server-side while a session exists', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await answeringPatient(dsl, fixed, THREE, { anchorDay: X, at: at(0, '10:05') })
  const retained = await g.patientApp.retainQuestionnaire(g.module)
  await g.patientApp.openJournalCard(g.module)
  await g.patientApp.startFromIntroduction()
  await g.patientApp.answerQuestion({ choose: 'Sometimes' })
  await g.patientApp.nextQuestion()
  await leave(g.patientApp)
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(g.module), 'the task is submitted from another device').toBeNull()
  await g.patientApp.openQuestionnaireAt(retained)
  const shown = await g.patientApp.questionnaireScreen()
  expect(offersResume(shown.actions), `no "Resume questionnaire" action is shown, read ${JSON.stringify(shown.actions)}`).toBe(false)
  expect(shown.screen, `the unavailable / completed state is presented, read ${JSON.stringify(shown)}`).toBe('no longer available')
})
