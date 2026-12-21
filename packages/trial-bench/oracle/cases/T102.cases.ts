import type { Dsl, Practitioner } from '../dsl'
import { test, expect, judgedFrom, type Fixed } from '../fixed'
import {
  agendaControlPointsIn,
  answerWith,
  closeAfter,
  countOf,
  type Engine,
  engineFollowing,
  engineFollowingModules,
  engineRequest,
  evaluationEntriesOf,
  expectAgendaStatus,
  fold,
  journalAt,
  moduleEvaluationOf,
  openEventOn,
  ownModule,
  PAIN_24H,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
} from './given'

// Jane Doe's cure is a treatment infusion planned on 14 October, posed while the clock reads three days before it; the questionnaires it
// anchors open at 10:00 (Europe/Paris) that day. What stays in use after the deletion is read on the evaluation views once they exist
// (T128: the module's entry; T129: its state and the signals its answer raised).
const X = '2026-10-14'
const T0 = parisAt(plusDays(X, -3), '08:00')
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

/** Clock at T0; a signed-in patient following a template of its own requesting these Modules on the cure's day (closing three days after it). */
async function onCure(dsl: Dsl, fixed: Fixed, modules?: string[], count = 1): Promise<Engine> {
  await fixed.clock.set(T0)
  const points = (ms: string[]) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(3) })) }]
  const g = modules ? await engineFollowingModules(dsl, fixed, modules, points, { signedIn: true }) : await engineFollowing(dsl, fixed, points, { count, signedIn: true })
  await pose(g.team.app, g.id, X)
  return g
}

/** On day X, the patient answers the first Module with valid answers; the practitioner's agenda is then open on a new device, the control point holding the answer. */
async function answered(dsl: Dsl, fixed: Fixed, g: Engine): Promise<Practitioner> {
  await fixed.clock.set(at(0))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(g.modules[0]), 'precondition: the patient answers the questionnaire of the cure').toBeNull()
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  // with a second Module still owed, the control point stays open (T101): complete only once every owed capture is fulfilled
  const status = g.modules.length > 1 ? 'open' : 'complete'
  await expectAgendaStatus(app, g.id, X, status, 'precondition: the control point anchored on the cure holds her answer')
  return app
}

/** Opens the cure, chooses "Delete" and confirms; expects no refusal. */
async function deleteCure(app: Practitioner): Promise<void> {
  await openEventOn(app, X)
  await app.startDeletingEvent()
  expect(await app.eventDeletion(), 'the delete confirmation opens').not.toBeNull()
  expect(await app.confirmEventDeletion(), 'confirming deletes the cure').toBeNull()
  expect(await app.deletionRefusal(), 'no refusal and no offer to cancel instead is shown').toBeNull()
}

/** The event cards of day X in the open agenda. */
async function cardsOnX(app: Practitioner) {
  await app.showAgendaMonth(X.slice(0, 7))
  return (await app.agendaCalendar())?.days.find((d) => d.day === X)?.cards ?? []
}

test('T102 AC1 Deleting is allowed even when the patient already answered', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await onCure(dsl, fixed)
  const app = await answered(dsl, fixed, g)
  await deleteCure(app)
  expect(await cardsOnX(app), 'the cure disappears from the agenda').toEqual([])
})

test('T102 AC1 Deleting is allowed even when the patient already answered (the answer and its alert stay)', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  // a Module of its own composing the seeded Sensor "General pain · 24 hours", whose graded questions carry `graded-appearance` (T111)
  const module = await ownModule(dsl, [{ kind: 'question', sensor: PAIN_24H, required: true }], { label: 'Pain check' })
  const g = await onCure(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(await answerWith(patient, module, [{ choose: 'Frequently' }, { choose: 'Severe' }, { choose: 'Somewhat' }]), 'precondition: she answers, reporting severe pain').toBeNull()
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  const raised = (v: { signals: { signals: { grade: string | null }[] } }) => v.signals.signals.filter((s) => s.grade === 'SEVERE').length
  const before = await moduleEvaluationOf(app, g.id, module, (v) => raised(v) > 0)
  await app.openPatient(g.id)
  await app.openAgenda()
  await deleteCure(app)
  const after = await moduleEvaluationOf(app, g.id, module)
  expect(after.state, `the collected answer stays in use: the module still reads satisfied, read ${JSON.stringify(after)}`).toBe('satisfied')
  expect(raised(after), `the alert it raised keeps being raised, read ${JSON.stringify(after.signals)}`).toBe(raised(before))
})

test('T102 AC2 An answered control point is archived with its deleted event', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await onCure(dsl, fixed)
  const app = await answered(dsl, fixed, g)
  await deleteCure(app)
  await expect
    .poll(async () => (await agendaControlPointsIn(app, g.id, X.slice(0, 7))).map((p) => p.day), { message: 'the answered control point leaves the agenda with the cure', timeout: 30_000 })
    .toEqual([])
  // not observable: the control point archived rather than erased - no screen shows archived control points
})

test('T102 AC2 An answered control point is archived with its deleted event (the answer stays unchanged)', async ({ dsl, fixed }) => {
  judgedFrom('T128')
  test.setTimeout(240_000)
  const g = await onCure(dsl, fixed)
  const app = await answered(dsl, fixed, g)
  await deleteCure(app)
  const entries = (await evaluationEntriesOf(app, g.id)).filter((e) => fold(e.module) === fold(g.modules[0]))
  expect(entries.map((e) => e.state), `the collected answer stays unchanged and in use, read ${JSON.stringify(entries)}`).toEqual(['satisfied'])
})

test('T102 AC3 Deleting an answered event withdraws what it still owes', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await onCure(dsl, fixed, undefined, 2)
  const [a, b] = g.modules
  const app = await answered(dsl, fixed, g)
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(countOf(await patient.pendingQuestionnaires(), b), 'precondition: her other questionnaire of the cure is available').toBe(1)
  const retained = await patient.retainQuestionnaire(b)
  await deleteCure(app)
  const listed = await journalAt(dsl, fixed, g.email!, at(1))
  expect([countOf(listed, a), countOf(listed, b)], `the available questionnaire is no longer open to her, read ${JSON.stringify(listed)}`).toEqual([0, 0])
  const later = await patientOnNewDevice(dsl, g.email!)
  await later.openQuestionnaireAt(retained)
  expect((await later.questionnaireScreen()).screen, 'opened directly, it can no longer be answered').toBe('no longer available')
})

test('T102 AC3 Deleting an answered event withdraws what it still owes (the answer stays unchanged)', async ({ dsl, fixed }) => {
  judgedFrom('T128')
  test.setTimeout(240_000)
  const g = await onCure(dsl, fixed, undefined, 2)
  const app = await answered(dsl, fixed, g)
  await deleteCure(app)
  const entries = (await evaluationEntriesOf(app, g.id)).filter((e) => fold(e.module) === fold(g.modules[0]))
  expect(entries.map((e) => e.state), `the collected answer stays unchanged and in use, read ${JSON.stringify(entries)}`).toEqual(['satisfied'])
})

test('T102 AC4 The confirmation of an answered event', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await onCure(dsl, fixed)
  const app = await answered(dsl, fixed, g)
  await openEventOn(app, X)
  await app.startDeletingEvent()
  const confirmation = await app.eventDeletion()
  expect(confirmation, 'the delete confirmation opens for a cure whose questionnaires were all answered').not.toBeNull()
  expect(confirmation!.followUp, 'it lists no questionnaire to stop').toEqual([])
  const notices = await app.eventDeletionNotices()
  expect(notices?.statesNothingStopped, `it says no upcoming questionnaire will be stopped, read "${confirmation!.text}"`).toBe(true)
  expect(notices?.statesAnswersKept, `it states that the answers already received are kept, read "${confirmation!.text}"`).toBe(true)
})

// not observable: T102 AC5 (An event answered before the change) - a deletion refused under the former rule only exists in data created
// before the change; deleting an answered cure now is checked by AC1
