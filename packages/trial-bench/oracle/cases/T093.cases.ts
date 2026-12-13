import type { Dsl, JournalCard, Patient } from '../dsl'
import { test, expect, judgedFrom, type Fixed } from '../fixed'
import {
  answeringPatient,
  cancelEventOn,
  closeAfter,
  countOf,
  type Engine,
  engineFollowing,
  engineRequest,
  eventRef,
  fold,
  journalAt,
  numericQuestion,
  choiceQuestion,
  openEventOn,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
} from './given'

// A task is the patient-side view of a capture: available while SENT, on-time deadline = the control point date (the whole control day is
// on time), hard deadline = the window's closing. The questionnaire requested on day X (the anchoring treatment infusion) opens at 10:00
// (Europe/Paris) that day and closes two days later unless stated: on day X + 1 it is past its on-time deadline, in its grace period.
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

/** Two questions: a choice, then a numeric value. */
const TWO_QUESTIONS = [[choiceQuestion('q1', { wording: 'How often did you feel tired?' }), numericQuestion('q2')]]

/** The Journal card of `module`, expected listed once. */
async function cardOf(patient: Patient, module: string): Promise<JournalCard> {
  const cards = (await patient.journalCards()).filter((c) => fold(c.name) === fold(module))
  expect(cards.length, `the Journal shows one card for ${module}, read ${JSON.stringify(cards)}`).toBe(1)
  return cards[0]
}

const offersAction = (actions: string[], label: string) => actions.some((a) => fold(a) === fold(label))
const offersResume = (actions: string[]) => actions.some((a) => fold(a).includes('resume'))
const offersStart = (actions: string[]) => actions.some((a) => fold(a).includes('start'))

test('T093 AC1 Task card visible and openable while available', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await answeringPatient(dsl, fixed, TWO_QUESTIONS, { anchorDay: X, at: at(0) })
  const onTime = await cardOf(g.patientApp, g.module)
  expect(onTime.openable, 'the card can be opened').toBe(true)
  expect(onTime.deadline, 'the card displays the deadline').toBeTruthy()
  expect(onTime.gracePeriod, 'on the control point day, no "Grace period" indication').toBe(false)
  await g.patientApp.openJournalCard(g.module)
  expect((await g.patientApp.questionnaireScreen()).screen, 'opening the card leads to the questionnaire').toBe('introduction')
})

test('T093 AC1 Task card visible and openable while available (in its grace period)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await answeringPatient(dsl, fixed, TWO_QUESTIONS, { anchorDay: X, at: at(1) })
  const card = await cardOf(g.patientApp, g.module)
  expect(card.openable, 'past its on-time deadline and before its hard deadline, the card can still be opened').toBe(true)
  expect(card.deadline, 'the card displays the deadline').toBeTruthy()
  expect(card.gracePeriod, 'past the on-time deadline, the card shows "Grace period"').toBe(true)
})

test('T093 AC2 Open the Introduction and start a fresh questionnaire', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await answeringPatient(dsl, fixed, TWO_QUESTIONS, { anchorDay: X, at: at(0) })
  await g.patientApp.openJournalCard(g.module)
  const intro = await g.patientApp.questionnaireIntroduction()
  expect(intro, "opening the card reaches the questionnaire's Introduction").not.toBeNull()
  expect(offersAction(intro!.actions, 'Start questionnaire'), `it shows "Start questionnaire", read ${JSON.stringify(intro!.actions)}`).toBe(true)
  expect(intro!.graceBanner, 'on the control point day, no grace banner').toBe(false)
  await g.patientApp.startFromIntroduction()
  const first = await g.patientApp.questionScreen()
  expect(first?.wording, 'starting takes me to the first question').toBe('How often did you feel tired?')
  // not observable: the session's start time and the active-time timer, never shown (the session in progress shows from T096 on)
})

test('T093 AC2 Open the Introduction and start a fresh questionnaire (grace banner)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await answeringPatient(dsl, fixed, TWO_QUESTIONS, { anchorDay: X, at: at(1) })
  await g.patientApp.openJournalCard(g.module)
  const intro = await g.patientApp.questionnaireIntroduction()
  expect(intro, 'the Introduction is reached').not.toBeNull()
  expect(intro!.graceBanner, 'past the on-time deadline, the Introduction shows a grace banner').toBe(true)
  expect(offersAction(intro!.actions, 'Start questionnaire'), `it still shows "Start questionnaire", read ${JSON.stringify(intro!.actions)}`).toBe(true)
})

test('T093 AC3 Back from the Introduction creates no session', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await answeringPatient(dsl, fixed, TWO_QUESTIONS, { anchorDay: X, at: at(0) })
  await g.patientApp.openJournalCard(g.module)
  await g.patientApp.leaveIntroduction()
  expect((await g.patientApp.questionnaireScreen()).screen, 'going back takes me to the Journal').toBe('journal')
  expect((await cardOf(g.patientApp, g.module)).inProgress, 'the card shows no answering in progress').toBe(false)
  await g.patientApp.openJournalCard(g.module)
  const intro = await g.patientApp.questionnaireIntroduction()
  expect(offersResume(intro?.actions ?? []), `no session to resume: the Introduction offers no "Resume", read ${JSON.stringify(intro?.actions)}`).toBe(false)
  expect(offersAction(intro?.actions ?? [], 'Start questionnaire'), 'it offers a fresh start').toBe(true)
})

test('T093 AC4 Task no longer available is excluded from the Journal (past the hard deadline)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await answeringPatient(dsl, fixed, TWO_QUESTIONS, { anchorDay: X, at: at(1), close: 1 })
  expect(countOf(await g.patientApp.pendingQuestionnaires(), g.module), 'precondition: listed before its window closes').toBe(1)
  const after = await journalAt(dsl, fixed, g.email!, at(2))
  expect(countOf(after, g.module), `past the hard deadline, the card no longer appears, read ${JSON.stringify(after)}`).toBe(0)
})

/** Clock three days before X, a signed-in patient following Module A on day 0 (closing 3 days after) and Module B on day 2; infusion posed on X. */
async function twoDays(dsl: Dsl, fixed: Fixed): Promise<Engine> {
  await fixed.clock.set(parisAt(plusDays(X, -3), '08:00'))
  const g = await engineFollowing(
    dsl,
    fixed,
    ([a, b]) => [
      { offset: 0, requests: [engineRequest(a, { close: closeAfter(3) })] },
      { offset: 2, requests: [engineRequest(b)] },
    ],
    { count: 2, signedIn: true },
  )
  await pose(g.team.app, g.id, X)
  return g
}

test('T093 AC4 Task no longer available is excluded from the Journal (CANCELED)', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const g = await twoDays(dsl, fixed)
  const [a, b] = g.modules
  expect(countOf(await journalAt(dsl, fixed, g.email!, at(0)), a), 'precondition: the Journal lists the questionnaire of day 0').toBe(1)
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openAgenda()
  await cancelEventOn(app, X)
  const listed = await journalAt(dsl, fixed, g.email!, at(2))
  expect(countOf(listed, b), `the capture of day 2, CANCELED with its event, never appears, read ${JSON.stringify(listed)}`).toBe(0)
})

test('T093 AC4 Task no longer available is excluded from the Journal (SUPERSEDED)', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const g = await twoDays(dsl, fixed)
  const [, b] = g.modules
  await fixed.clock.set(at(0))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  expect(await app.requestEventRescheduling(g.id, eventRef(X), { day: plusDays(X, 3) }), 'the infusion moves three days later').toBeNull()
  const former = await journalAt(dsl, fixed, g.email!, at(2))
  expect(countOf(former, b), `the capture of the former day 2, SUPERSEDED, never appears, read ${JSON.stringify(former)}`).toBe(0)
  const moved = await journalAt(dsl, fixed, g.email!, at(5))
  expect(countOf(moved, b), `precondition: the slot of the new day is listed once open, read ${JSON.stringify(moved)}`).toBe(1)
})

test('T093 AC5 Opening a closed task directly shows an unavailable message (past the hard deadline)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await answeringPatient(dsl, fixed, TWO_QUESTIONS, { anchorDay: X, at: at(0), close: 1 })
  const retained = await g.patientApp.retainQuestionnaire(g.module)
  await fixed.clock.set(at(2))
  const patient = await patientOnNewDevice(dsl, g.email!)
  await patient.openQuestionnaireAt(retained)
  const shown = await patient.questionnaireScreen()
  expect(shown.screen, `a dedicated screen says the questionnaire is no longer available, read ${JSON.stringify(shown)}`).toBe('no longer available')
  expect(offersStart(shown.actions) || offersResume(shown.actions), `no "Start" or "Resume" action, read ${JSON.stringify(shown.actions)}`).toBe(false)
})

test('T093 AC5 Opening a closed task directly shows an unavailable message (CANCELED)', async ({ dsl, fixed }) => {
  // before T098 a capture is CANCELED only while PENDING, before any address of it reaches the patient; deleting its event cancels a SENT one
  judgedFrom('T098')
  test.setTimeout(150_000)
  const g = await answeringPatient(dsl, fixed, TWO_QUESTIONS, { anchorDay: X, at: at(0) })
  const retained = await g.patientApp.retainQuestionnaire(g.module)
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openAgenda()
  await openEventOn(app, X)
  await app.startDeletingEvent()
  expect(await app.confirmEventDeletion(), 'precondition: the anchoring infusion is deleted').toBeNull()
  await g.patientApp.openQuestionnaireAt(retained)
  const shown = await g.patientApp.questionnaireScreen()
  expect(shown.screen, `a dedicated screen says the questionnaire is no longer available, read ${JSON.stringify(shown)}`).toBe('no longer available')
  expect(offersStart(shown.actions) || offersResume(shown.actions), `no "Start" or "Resume" action, read ${JSON.stringify(shown.actions)}`).toBe(false)
})
