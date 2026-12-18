import type { Dsl } from '../dsl'
import { test, retiredBy, judgedFrom, expect, alias, type Fixed } from '../fixed'
import {
  closeAfter,
  countOf,
  type Engine,
  type EngineControlPoint,
  engineFollowing,
  engineFollowingElsewhere,
  engineRequest,
  journalAt,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
} from './given'

// The patient's captures come from a template of its own: windows open at 10:00 in Europe/Paris on the control point day, X is the day of
// the anchoring treatment infusion. Before T101 a capture is SENT (shown to the patient) once its notification has left at its opening.
const X = '2027-01-11'
const T0 = parisAt(plusDays(X, -3), '08:00')
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

/** Clock at T0, a signed-in patient following a template of its own with these control points around the infusion of day X (posed). */
async function journalPatient(dsl: Dsl, fixed: Fixed, points: (modules: string[]) => EngineControlPoint[], count = 1): Promise<Engine> {
  await fixed.clock.set(T0)
  const g = await engineFollowing(dsl, fixed, points, { count, signedIn: true })
  await pose(g.team.app, g.id, X)
  return g
}

test('T092 AC1 The Journal lists my pending questionnaires', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await journalPatient(dsl, fixed, ([a, b]) => [{ offset: 0, requests: [engineRequest(a), engineRequest(b)] }], 2)
  const listed = await journalAt(dsl, fixed, g.email!, at(0))
  expect(g.modules.map((m) => countOf(listed, m)), `both questionnaires sent at the opening are listed, read ${JSON.stringify(listed)}`).toEqual([1, 1])
})

test('T092 AC2 Only sent questionnaires are listed', async ({ dsl, fixed }) => {
  retiredBy('T101')
  test.setTimeout(180_000)
  // Module A: open from day 0 but not sent before its first reminder, on day 3 (T088); Module B: sent on day 0, closing on day 1;
  // Module C: opening on day 5
  const g = await journalPatient(
    dsl,
    fixed,
    ([a, b, c]) => [
      { offset: 0, requests: [engineRequest(a, { close: closeAfter(10), reminders: { firstDelay: { value: 3, unit: 'days' }, interval: null, count: 1 } }), engineRequest(b)] },
      { offset: 5, requests: [engineRequest(c)] },
    ],
    3,
  )
  const [a, b, c] = g.modules
  const day0 = await journalAt(dsl, fixed, g.email!, at(0))
  expect(countOf(day0, b), `precondition: the questionnaire sent at its opening is listed, read ${JSON.stringify(day0)}`).toBe(1)
  expect([countOf(day0, a), countOf(day0, c)], `day 0: the capture open but still PENDING and the one not open yet are not listed, read ${JSON.stringify(day0)}`).toEqual([0, 0])
  const day2 = await journalAt(dsl, fixed, g.email!, at(2))
  expect(
    [countOf(day2, a), countOf(day2, b), countOf(day2, c)],
    `day 2: the PENDING capture, the expired one and the one not open yet are not listed, read ${JSON.stringify(day2)}`,
  ).toEqual([0, 0, 0])
})

test('T092 AC2 Only sent questionnaires are listed (none before its window opens, none once it closed)', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  // Module B: open on day 0, closing on day 1; Module C: opening on day 5
  const g = await journalPatient(dsl, fixed, ([b, c]) => [{ offset: 0, requests: [engineRequest(b)] }, { offset: 5, requests: [engineRequest(c)] }], 2)
  const [b, c] = g.modules
  const day0 = await journalAt(dsl, fixed, g.email!, at(0))
  expect([countOf(day0, b), countOf(day0, c)], `day 0: the questionnaire open is listed, the one not open yet is not, read ${JSON.stringify(day0)}`).toEqual([1, 0])
  const day2 = await journalAt(dsl, fixed, g.email!, at(2))
  expect([countOf(day2, b), countOf(day2, c)], `day 2: the expired one and the one not open yet are not listed, read ${JSON.stringify(day2)}`).toEqual([0, 0])
})

test('T092 AC3 An answered questionnaire leaves the pending list', async ({ dsl, fixed }) => {
  judgedFrom('T095')  // answering a questionnaire is delivered by T094 and T095
  test.setTimeout(150_000)
  const g = await journalPatient(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m)] }])
  await fixed.clock.set(at(0))
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(countOf(await patient.pendingQuestionnaires(), g.modules[0]), 'precondition: the questionnaire is pending in the Journal').toBe(1)
  expect(await patient.answerQuestionnaire(g.modules[0]), 'the patient answers it').toBeNull()
  expect(countOf(await patient.pendingQuestionnaires(), g.modules[0]), 'it no longer appears in the pending list').toBe(0)
})

/** Patient A on the default browsers and patient B on browsers of its own, each with one questionnaire sent on day 0; the clock at day 0, 10:05. */
async function twoPatients(dsl: Dsl, fixed: Fixed): Promise<{ a: Engine; b: Engine }> {
  const one = ([m]: string[]): EngineControlPoint[] => [{ offset: 0, requests: [engineRequest(m)] }]
  const a = await journalPatient(dsl, fixed, one)
  const b = await engineFollowingElsewhere(dsl, fixed, one)
  await pose(b.team.app, b.id, X)
  await fixed.clock.set(at(0))
  return { a, b }
}

test('T092 AC4 I only see my own questionnaires', async ({ dsl, fixed }) => {
  judgedFrom('T095')  // answering a questionnaire is delivered by T094 and T095
  test.setTimeout(240_000)
  const { a, b } = await twoPatients(dsl, fixed)
  const appB = await patientOnNewDevice(dsl, b.email!)
  const ofB = await appB.retainQuestionnaire(b.modules[0])
  const appA = await patientOnNewDevice(dsl, a.email!)
  const listed = await appA.pendingQuestionnaires()
  expect([countOf(listed, a.modules[0]), countOf(listed, b.modules[0])], `A's Journal lists A's questionnaire and not B's, read ${JSON.stringify(listed)}`).toEqual([1, 0])
  expect(await appA.requestRetainedQuestionnaire(await appA.retainQuestionnaire(a.modules[0])), 'precondition: A reads its own questionnaire').toBeNull()
  expect(await appA.requestRetainedQuestionnaire(ofB), "reading B's questionnaire with A's session is refused").toBeTruthy()
  expect(await appA.requestAnswersTo(ofB), "answering B's questionnaire with A's session is refused").toBeTruthy()
  expect(countOf(await appB.pendingQuestionnaires(), b.modules[0]), "B's questionnaire is still waiting for B's answer").toBe(1)
  expect(await appA.answerQuestionnaire(a.modules[0]), 'A answers its own questionnaire').toBeNull()
  expect(await appB.answerQuestionnaire(b.modules[0]), 'B still answers its own').toBeNull()
})

test('T092 AC5 No access without authentication', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await journalPatient(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m)] }])
  await fixed.clock.set(at(0))
  const app = await patientOnNewDevice(dsl, g.email!)
  const own = await app.requestPendingQuestionnaires()
  expect(own.error, 'precondition: with a session, the pending questionnaires are returned').toBeNull()
  const retained = await app.retainQuestionnaire(g.modules[0])
  const anonymous = dsl.device(alias('no session')).patient
  const read = await anonymous.requestPendingQuestionnaires()
  expect(read.error, 'reading the pending questionnaires without a session is refused').toBeTruthy()
  expect(read.questionnaires, 'and returns none').toBeNull()
  expect(await anonymous.requestAnswersTo(retained), 'submitting an answer without a session is refused').toBeTruthy()
  expect(countOf(await app.pendingQuestionnaires(), g.modules[0]), 'the questionnaire is still waiting for an answer').toBe(1)
  expect(await app.requestAnswersTo(retained), 'precondition: the same answer submitted with the session is accepted').toBeNull()
})
