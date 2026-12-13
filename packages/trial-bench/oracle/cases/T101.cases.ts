import type { Dsl, Reminders } from '../dsl'
import { test, expect, judgedFrom, type Fixed } from '../fixed'
import {
  cancelEventOn,
  closeAfter,
  countOf,
  type Engine,
  type EngineControlPoint,
  engineFollowing,
  engineFollowingModules,
  engineRequest,
  evaluationEntriesOf,
  eventRef,
  expectAgendaStatus,
  fold,
  journalAt,
  messagesBetween,
  messagesToPatient,
  moduleEvaluationOf,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
} from './given'

// A capture is seen from outside through the patient's Journal (T092: the questionnaires available and not answered), the messages the
// patient receives (the SMS of T087 is now a reaction to a capture becoming available), the status of its control point in the agenda (T090)
// and, once they exist, the evaluation views (T128: one entry per module made available or missed; T129: its state, "Expired on",
// "Never made available" and its signals). Windows open at 10:00 in Europe/Paris (the template's time zone) on the control point day;
// X is the day the anchoring treatment infusion is posed on, while the clock reads T0.
const X = '2027-01-11'
const T0 = parisAt(plusDays(X, -3), '08:00')
const day = (n: number) => plusDays(X, n)
const at = (n: number, time = '10:05') => parisAt(day(n), time)

/** Clock at T0; a patient following a template of its own with these control points around the infusion of day X (posed). */
async function engine(dsl: Dsl, fixed: Fixed, points: (modules: string[]) => EngineControlPoint[], options: { count?: number; signedIn?: boolean } = {}): Promise<Engine> {
  await fixed.clock.set(T0)
  const g = await engineFollowing(dsl, fixed, points, options)
  await pose(g.team.app, g.id, X)
  return g
}

/** One request on the infusion day, opening at 10:00 and closing `close` days after it. */
const oneRequest = (close = 1) => ([m]: string[]): EngineControlPoint[] => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(close) })] }]

/** A reminder chain whose first notification is due `first` days after the opening (none at the opening, T088). */
const remindedAfter = (first: number, count = 1): Reminders => ({ firstDelay: { value: first, unit: 'days' }, interval: count > 1 ? { value: 1, unit: 'days' } : null, count })

/** The request of a control point three days after the infusion, opening at 10:00 that day, chased first two days after its opening. */
const onDay3 = ([m]: string[]): EngineControlPoint[] => [{ offset: 3, requests: [engineRequest(m, { close: closeAfter(3), reminders: remindedAfter(2) })] }]

test('T101 AC1 A capture becomes available when its window opens, without any notification', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await engine(dsl, fixed, onDay3, { signedIn: true })
  const [m] = g.modules
  const before = await journalAt(dsl, fixed, g.email!, at(2, '23:30'))
  expect(countOf(before, m), `at the end of day 2 nothing is available to the patient, read ${JSON.stringify(before)}`).toBe(0)
  const opened = await journalAt(dsl, fixed, g.email!, at(3))
  expect(await messagesToPatient(fixed, g, at(2, '23:30'), at(3)), 'no notification is sent at its opening (its reminder is not due yet)').toEqual([])
  expect(countOf(opened, m), `on day 3 its capture is available: listed in the Journal, read ${JSON.stringify(opened)}`).toBe(1)
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(await patient.answerQuestionnaire(m), 'the patient provides content').toBeNull()
  expect(countOf(await patient.pendingQuestionnaires(), m), 'the fulfilled capture leaves the Journal').toBe(0)
  await expectAgendaStatus(await practitionerOnNewDevice(dsl, g.team.email), g.id, day(3), 'complete', 'the capture is FULFILLED: its control point reads complete')
})

test('T101 AC1 A capture becomes available when its window opens, without any notification (no capture before it opens)', async ({ dsl, fixed }) => {
  judgedFrom('T128')
  test.setTimeout(240_000)
  const g = await engine(dsl, fixed, onDay3)
  const [m] = g.modules
  await fixed.clock.set(at(2, '23:30'))
  const before = (await evaluationEntriesOf(await practitionerOnNewDevice(dsl, g.team.email), g.id)).filter((e) => fold(e.module) === fold(m))
  expect(before, 'at the end of day 2 no capture exists for the request: the evaluation list has no entry for it').toEqual([])
  await fixed.clock.set(at(3))
  const opened = (await evaluationEntriesOf(await practitionerOnNewDevice(dsl, g.team.email), g.id)).filter((e) => fold(e.module) === fold(m))
  expect(opened.map((e) => e.state), `on day 3 its capture is available, awaited, read ${JSON.stringify(opened)}`).toEqual(['awaited'])
})

test('T101 AC2 A failed notification no longer keeps a capture from the patient', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await engine(dsl, fixed, oneRequest(), { signedIn: true })
  const [m] = g.modules
  expect(await g.team.app.requestPatientContactChange(g.id, { phoneNumber: '' }), 'precondition: the patient has no phone number on record').toBeNull()
  const listed = await journalAt(dsl, fixed, g.email!, at(0))
  expect(await messagesBetween(fixed, g.phone!.e164, T0, at(0)), 'no SMS is sent (to the number formerly on record)').toEqual([])
  // not observable: the failure report, internal to the platform
  expect(countOf(listed, m), `the capture is available all the same: listed in the Journal, read ${JSON.stringify(listed)}`).toBe(1)
  const closed = await journalAt(dsl, fixed, g.email!, at(2, '08:00'))
  expect(countOf(closed, m), `once its window closed with nothing provided it is no longer listed, read ${JSON.stringify(closed)}`).toBe(0)
  await expectAgendaStatus(await practitionerOnNewDevice(dsl, g.team.email), g.id, X, 'missed', 'its control point reads missed (no capture fulfilled)')
})

test('T101 AC2 A failed notification no longer keeps a capture from the patient (expired, not missed)', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const g = await engine(dsl, fixed, oneRequest(), { signedIn: true })
  const [m] = g.modules
  expect(await g.team.app.requestPatientContactChange(g.id, { phoneNumber: '' }), 'precondition: the patient has no phone number on record').toBeNull()
  expect(countOf(await journalAt(dsl, fixed, g.email!, at(0)), m), 'precondition: the capture is available on day X').toBe(1)
  await fixed.clock.set(at(2, '08:00'))
  const view = await moduleEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, m, (v) => v.state === 'missed')
  expect(view.availableSince, `it was made available: it reads when, read ${JSON.stringify(view)}`).not.toBeNull()
  expect([view.expiredOn !== null, view.neverMadeAvailable], `it is EXPIRED, not MISSED: it reads its expiry, not "Never made available", read ${JSON.stringify(view)}`).toEqual([true, false])
})

test('T101 AC3 An available capture left unanswered expires, and content given in time still fulfils it', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await engine(dsl, fixed, oneRequest(), { signedIn: true })
  const [m] = g.modules
  await fixed.clock.set(at(0))
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(countOf(await patient.pendingQuestionnaires(), m), 'precondition: the capture is available').toBe(1)
  const retained = await patient.retainQuestionnaire(m)
  await fixed.clock.set(at(2, '08:00'))
  const later = await patientOnNewDevice(dsl, g.email!)
  expect(countOf(await later.pendingQuestionnaires(), m), 'its window closed with nothing provided: it is no longer listed').toBe(0)
  await later.openQuestionnaireAt(retained)
  expect((await later.questionnaireScreen()).screen, 'opened directly, it can no longer be answered').toBe('no longer available')
  await expectAgendaStatus(await practitionerOnNewDevice(dsl, g.team.email), g.id, X, 'missed', 'the capture is EXPIRED: its control point reads missed')
  // not observable: content given before the closing that arrives after it - the patient web app sends content when the patient gives
  // it, and nothing outside the product can hold a submission back past the closing and release it as given earlier
})

test('T101 AC4 A capture never made available is missed, with no care-team signal', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await engine(dsl, fixed, oneRequest(), { signedIn: true })
  // the clock jumps from before the opening to after the closing: the window opened and closed while nothing ran
  const listed = await journalAt(dsl, fixed, g.email!, at(2, '08:00'))
  expect(countOf(listed, g.modules[0]), `it never becomes available, read ${JSON.stringify(listed)}`).toBe(0)
  await expectAgendaStatus(await practitionerOnNewDevice(dsl, g.team.email), g.id, X, 'missed', 'the capture is MISSED: its control point reads missed')
  expect(await messagesToPatient(fixed, g, T0, at(2, '08:00')), 'no notification is sent to the patient').toEqual([])
})

test('T101 AC4 A capture never made available is missed, with no care-team signal (announced missed, no signal)', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  // Symptom questionnaire A configures a missed level (catalogue §4); a missed capture must not raise it
  const module = 'Symptom questionnaire A'
  await fixed.clock.set(T0)
  const g = await engineFollowingModules(dsl, fixed, [module], ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(1) })] }])
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(2, '08:00'))
  const view = await moduleEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, module, (v) => v.state === 'missed')
  expect(view.neverMadeAvailable, `it is announced missed, never made available, read ${JSON.stringify(view)}`).toBe(true)
  expect(view.signals.signals.filter((s) => s.element === 'module'), `no signal is raised for it, read ${JSON.stringify(view.signals)}`).toEqual([])
})

test('T101 AC5 A slot no longer owed while available is canceled (its event cancelled)', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await engine(dsl, fixed, oneRequest(2), { signedIn: true })
  const [m] = g.modules
  await fixed.clock.set(at(0))
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(countOf(await patient.pendingQuestionnaires(), m), 'precondition: the capture is available').toBe(1)
  const retained = await patient.retainQuestionnaire(m)
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openAgenda()
  await cancelEventOn(app, X)
  expect(countOf(await patient.pendingQuestionnaires(), m), 'the capture is CANCELED: no longer listed, although its window is open').toBe(0)
  await patient.openQuestionnaireAt(retained)
  expect((await patient.questionnaireScreen()).screen, 'opened directly, it can no longer be answered').toBe('no longer available')
  expect(await patient.requestAnswersTo(retained), 'content sent for it is refused: it does not stay answerable until its window closes').toBeTruthy()
  await expectAgendaStatus(app, g.id, X, 'canceled', 'its control point reads canceled')
})

test('T101 AC5 A slot no longer owed while available is canceled (a rescheduling no longer prescribes it)', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await engine(dsl, fixed, oneRequest(2), { signedIn: true })
  const [m] = g.modules
  await fixed.clock.set(at(0))
  const patient = await patientOnNewDevice(dsl, g.email!)
  const retained = await patient.retainQuestionnaire(m)
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  expect(await app.requestEventRescheduling(g.id, eventRef(X), { day: day(3) }), 'the infusion moves to day 3').toBeNull()
  const listed = await journalAt(dsl, fixed, g.email!, at(1))
  expect(countOf(listed, m), `the capture of the former day is CANCELED: not listed on day 1, its window still open, read ${JSON.stringify(listed)}`).toBe(0)
  const later = await patientOnNewDevice(dsl, g.email!)
  await later.openQuestionnaireAt(retained)
  expect((await later.questionnaireScreen()).screen, 'opened directly, it can no longer be answered').toBe('no longer available')
})

test('T101 AC6 A moved event asks its slots again', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await engine(dsl, fixed, oneRequest(), { signedIn: true })
  const [m] = g.modules
  await fixed.clock.set(at(0))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(m), 'precondition: the capture of day X is FULFILLED').toBeNull()
  expect(await (await practitionerOnNewDevice(dsl, g.team.email)).requestEventRescheduling(g.id, eventRef(X), { day: day(3) }), 'the infusion moves to day 3').toBeNull()
  const listed = await journalAt(dsl, fixed, g.email!, at(3))
  expect(countOf(listed, m), `its slot is asked again on the new day, read ${JSON.stringify(listed)}`).toBe(1)
  expect((await messagesBetween(fixed, g.phone!.e164, at(2), at(3))).length, 'the patient is notified of it on the new day').toBe(1)
})

test('T101 AC6 A moved event asks its slots again (a MISSED capture stays MISSED)', async ({ dsl, fixed }) => {
  judgedFrom('T128')
  test.setTimeout(240_000)
  const g = await engine(dsl, fixed, oneRequest())
  const [m] = g.modules
  // the window of day X opened and closed while nothing ran: its capture is MISSED
  await fixed.clock.set(at(2, '08:00'))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await expectAgendaStatus(app, g.id, X, 'missed', 'precondition: the capture of day X is missed')
  expect(await app.requestEventRescheduling(g.id, eventRef(X), { day: day(5) }), 'the infusion moves to day 5').toBeNull()
  const entries = (await evaluationEntriesOf(app, g.id)).filter((e) => fold(e.module) === fold(m))
  expect(entries.map((e) => e.state), `the MISSED capture of the former day stays missed, read ${JSON.stringify(entries)}`).toEqual(['missed'])
})

test('T101 AC7 A capture available past its control point date is late', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  // control point on day X, window closing on day X + 1
  const g = await engine(dsl, fixed, oneRequest(), { signedIn: true })
  const listed = await journalAt(dsl, fixed, g.email!, at(1))
  expect(countOf(listed, g.modules[0]), `its control point date passed with no content: still available, listed, read ${JSON.stringify(listed)}`).toBe(1)
  await expectAgendaStatus(await practitionerOnNewDevice(dsl, g.team.email), g.id, X, 'open', 'still AVAILABLE: its control point reads open')
})

test('T101 AC7 A capture available past its control point date is late (announced late)', async ({ dsl, fixed }) => {
  judgedFrom('T128')
  test.setTimeout(240_000)
  const g = await engine(dsl, fixed, oneRequest())
  await fixed.clock.set(at(1))
  const entries = (await evaluationEntriesOf(await practitionerOnNewDevice(dsl, g.team.email), g.id)).filter((e) => fold(e.module) === fold(g.modules[0]))
  expect(entries.map((e) => e.state), `the capture is announced late, read ${JSON.stringify(entries)}`).toEqual(['late'])
})

// not observable: T101 AC8 (The old statuses are gone) - no screen shows a capture's status verbatim; what each status conveys (Journal,
// agenda, evaluation states) is checked by the other criteria

test('T101 AC9 Control point status and tasks read the new statuses', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  // one control point owing Module A (closing three days after it) and Module B (closing the day after it)
  const g = await engine(dsl, fixed, ([a, b]) => [{ offset: 0, requests: [engineRequest(a, { close: closeAfter(3) }), engineRequest(b, { close: closeAfter(1) })] }], { count: 2, signedIn: true })
  const [a] = g.modules
  await fixed.clock.set(at(0))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(a), 'Module A is answered: FULFILLED').toBeNull()
  await expectAgendaStatus(await practitionerOnNewDevice(dsl, g.team.email), g.id, X, 'open', 'one FULFILLED and one AVAILABLE: open')
  await fixed.clock.set(at(2, '08:00'))
  await expectAgendaStatus(await practitionerOnNewDevice(dsl, g.team.email), g.id, X, 'partial', 'one FULFILLED and one EXPIRED: partial')
})

test('T101 AC9 Control point status and tasks read the new statuses (a submission stops the reminders)', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await engine(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(6), reminders: remindedAfter(1, 4) })] }], { signedIn: true })
  await fixed.clock.set(at(1))
  expect((await messagesBetween(fixed, g.phone!.e164, T0, at(1))).length, 'precondition: the chain notified the AVAILABLE capture on day 1').toBe(1)
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(g.modules[0]), 'the submission makes it FULFILLED').toBeNull()
  const later: number[] = []
  for (const n of [2, 3, 4, 5]) {
    await fixed.clock.set(at(n))
    later.push((await messagesBetween(fixed, g.phone!.e164, at(n - 1), at(n))).length)
  }
  expect(later, 'the reminder chain stops: nothing on days 2 to 5').toEqual([0, 0, 0, 0])
})

// not observable: T101 AC10 (Captures recorded before the change) - captures recorded under the former lifecycle only exist in data
// created before the change; a chain judged at this ticket starts from a build that already carries it
