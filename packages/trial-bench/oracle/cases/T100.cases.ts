import type { Dsl, Practitioner } from '../dsl'
import { test, retiredBy, expect, alias, type Fixed } from '../fixed'
import {
  agendaWith,
  type Engine,
  type EngineControlPoint,
  engineFollowing,
  engineRequest,
  eventRef,
  fold,
  messagesToPatient,
  openEventOn,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  programTeam,
  TREATMENT_INFUSION,
  trialConducting,
} from './given'

// Windows open at 10:00 (Europe/Paris) on the control point day; X is the day of the anchoring treatment infusion.
const X = '2027-01-11'
const day = (n: number) => plusDays(X, n)
const at = (n: number, time = '10:05') => parisAt(day(n), time)
const T0 = parisAt(day(-3), '08:00')

/** Clock at `now`; a patient following a template of its own with these control points; infusion posed on X; the agenda open on the event. */
async function onCure(dsl: Dsl, fixed: Fixed, now: string, points: (modules: string[]) => EngineControlPoint[], options: { count?: number; signedIn?: boolean } = {}): Promise<Engine> {
  await fixed.clock.set(now)
  const g = await engineFollowing(dsl, fixed, points, options)
  await pose(g.team.app, g.id, X)
  await g.team.app.openPatient(g.id)
  await g.team.app.openAgenda()
  await openEventOn(g.team.app, X)
  return g
}

/** The number of questionnaires a follow-up group stands for: the count it states, else the questionnaires it names. */
const countIn = (group: { count: number | null; questionnaires: string[] }) => group.count ?? group.questionnaires.length

test('T100 AC1 List the follow-up the deletion stops', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  // two pending questionnaires on the control point two days after the cure, one more on the control point four days after it
  const g = await onCure(
    dsl,
    fixed,
    T0,
    ([a, b]) => [
      { offset: 2, requests: [engineRequest(a), engineRequest(b)] },
      { offset: 4, requests: [engineRequest(a)] },
    ],
    { count: 2 },
  )
  await g.team.app.startDeletingEvent()
  const confirmation = await g.team.app.eventDeletion()
  expect(confirmation, 'the delete confirmation opens').not.toBeNull()
  const groups = confirmation!.followUp
  expect(groups.map(countIn).sort(), `it lists the questionnaires grouped by control point, with a count, read ${JSON.stringify(groups)}`).toEqual([1, 2])
  expect(await g.team.app.confirmEventDeletion(), 'confirming deletes the cure').toBeNull()
  await g.team.app.showAgendaMonth(X.slice(0, 7))
  expect((await g.team.app.agenda()).cards.filter((c) => c.day === X), 'the cure is archived: it left the agenda').toEqual([])
})

test('T100 AC2 An event with no pending follow-up', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const { by } = await agendaWith(dsl, fixed, [{ day: '2026-10-14', type: TREATMENT_INFUSION }])
  await openEventOn(by.app, '2026-10-14')
  await by.app.startDeletingEvent()
  const confirmation = await by.app.eventDeletion()
  expect(confirmation, 'the delete confirmation opens').not.toBeNull()
  expect(confirmation!.followUp, 'it lists no questionnaire').toEqual([])
  expect(confirmation!.text.trim().length, 'it says that no upcoming questionnaire will be stopped').toBeGreaterThan(0)
  // not observable as a rule: "worded without promising the list is exhaustive" - the ticket gives no wording to compare
})

test('T100 AC3 The list is read when the confirmation opens', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await onCure(dsl, fixed, at(0, '09:55'), ([m]) => [{ offset: 0, requests: [engineRequest(m)] }])
  await g.team.app.startDeletingEvent()
  const confirmation = await g.team.app.eventDeletion()
  expect(confirmation?.followUp.map(countIn), 'precondition: the confirmation lists the questionnaire of the cure, not sent yet').toEqual([1])
  await fixed.clock.set(at(0, '10:05'))
  expect((await messagesToPatient(fixed, g, at(0, '09:55'), at(0, '10:05'))).length, 'precondition: the questionnaire was sent to the patient meanwhile').toBeGreaterThan(0)
  expect(await g.team.app.confirmEventDeletion(), 'confirming still deletes the cure').toBeNull()
  await g.team.app.showAgendaMonth(X.slice(0, 7))
  expect((await g.team.app.agenda()).cards.filter((c) => c.day === X), 'it left the agenda').toEqual([])
})

test('T100 AC4 A patient outside my reach', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await onCure(dsl, fixed, T0, ([m]) => [{ offset: 2, requests: [engineRequest(m)] }])
  await g.team.app.openPatient(g.id)
  const address = await g.team.app.retainPatientRecordAddress()
  const own = await g.team.app.requestEventFollowUp(address, eventRef(X))
  expect(own.error, 'precondition: within reach, the follow-up of the cure is read').toBeNull()
  const outsider: Practitioner = (await programTeam(dsl, fixed, (await trialConducting(dsl, ['Other follow-up'], 'BOREAL-1')).trial, { on: dsl.device(alias('outsider')).practitioner })).app
  const unknown = await outsider.requestPatientControlPoints(await outsider.unknownPatientRecordAddress())
  expect(unknown.error, "precondition: an unknown patient's gestures are refused").toBeTruthy()
  const read = await outsider.requestEventFollowUp(address, eventRef(X))
  expect(read.followUp, 'the follow-up is not returned').toBeNull()
  expect(fold(read.error ?? ''), `it is answered as not found, like every other gesture on that event ("${unknown.error}"), read "${read.error}"`).toBe(fold(unknown.error ?? ''))
})

test('T100 AC5 An answered event offers no delete confirmation', async ({ dsl, fixed }) => {
  retiredBy('T102')
  test.setTimeout(180_000)
  await fixed.clock.set(T0)
  const g = await engineFollowing(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m)] }], { signedIn: true })
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(g.modules[0]), 'precondition: the patient answered the questionnaire of the cure').toBeNull()
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openAgenda()
  await openEventOn(app, X)
  await app.startDeletingEvent()
  expect(await app.eventDeletion(), 'no delete confirmation opens').toBeNull()
  const refusal = await app.deletionRefusal()
  expect(refusal?.message, 'the deletion is refused').toBeTruthy()
  expect(refusal?.cancelInsteadOffered, 'I am offered to cancel the cure instead').toBe(true)
})
