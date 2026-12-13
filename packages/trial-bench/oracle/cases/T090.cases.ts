import type { AgendaControlPoint, Dsl, Practitioner } from '../dsl'
import { test, expect, alias, judgedFrom, type Fixed } from '../fixed'
import {
  cancelEventOn,
  closeAfter,
  type EngineControlPoint,
  engineRequest,
  engineTemplate,
  engineTrial,
  eventTypeLabels,
  fold,
  type FollowingPatient,
  followingPatient,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  programModule,
  programTeam,
  statusOn,
  TREATMENT_INFUSION,
  trialConducting,
} from './given'

const X = '2027-01-11'
const T0 = parisAt(plusDays(X, -3), '08:00')
const day = (n: number) => plusDays(X, n)
const at = (n: number, time: string) => parisAt(day(n), time)

interface Monitored extends FollowingPatient {
  id: string
  modules: string[]
}

/** Clock at T0; Modules of their own; a template of its own with these control points around the treatment infusion; a patient following it. */
async function monitored(dsl: Dsl, fixed: Fixed, points: (modules: string[]) => EngineControlPoint[], options: { count?: number; signedIn?: boolean } = {}): Promise<Monitored> {
  await fixed.clock.set(T0)
  const modules: string[] = []
  for (const label of ['Morning check', 'Evening check'].slice(0, options.count ?? 1)) modules.push(await programModule(dsl, label))
  const template = engineTemplate('Monitored follow-up', points(modules))
  const trial = await engineTrial(dsl, [template])
  const p = await followingPatient(dsl, fixed, trial, template.name, { signedIn: options.signedIn })
  return { ...p, id: p.patient.trialIdentifier, modules }
}

/** The control points the open agenda shows on `date`, browsed to its month. */
async function controlPointsOn(app: Practitioner, date: string): Promise<AgendaControlPoint[]> {
  await app.showAgendaMonth(date.slice(0, 7))
  const shown = await app.agendaControlPoints()
  expect(shown, 'a calendar is in view').not.toBeNull()
  return shown!.filter((p) => p.day === date)
}

/** The status the agenda shows for the one control point of `date`, read on a new device signed in as the practitioner (after clock moves). */
async function agendaStatus(dsl: Dsl, g: Monitored, date: string): Promise<string | null> {
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openAgenda()
  const points = await controlPointsOn(app, date)
  expect(points.length, `one control point on ${date}, read ${JSON.stringify(points)}`).toBe(1)
  return points[0].status
}

test('T090 AC1 Control points of a followed program', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  // the control point of the infusion day owes two captures (two Modules), the one of day 3 a single one
  const g = await monitored(
    dsl,
    fixed,
    ([a, b]) => [
      { offset: 0, requests: [engineRequest(a), engineRequest(b)] },
      { offset: 3, requests: [engineRequest(a)] },
    ],
    { count: 2 },
  )
  await pose(g.team.app, g.id, X)
  expect((await dsl.developer.patientControlPoints(g.id)).length, 'precondition: its control points are computed').toBe(2)
  await g.team.app.openPatient(g.id)
  await g.team.app.openAgenda()
  for (const date of [X, day(3)]) {
    const points = await controlPointsOn(g.team.app, date)
    expect(points.length, `the control point of ${date} reads once on its due day, read ${JSON.stringify(points)}`).toBe(1)
    expect(points[0].status, `with its status, read ${JSON.stringify(points[0])}`).toBe('open')
  }
})

test('T090 AC2 Adding the anchoring event', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const g = await monitored(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m)] }])
  await g.team.app.openPatient(g.id)
  await g.team.app.openAgenda()
  const watch = await g.team.app.addEventWatchingMonitoring({ day: X, type: TREATMENT_INFUSION }, 35)
  expect(watch.refusal, 'the treatment infusion is added').toBeNull()
  expect(watch.computingNoticeShown, 'the agenda tells me the monitoring is being computed').toBe(true)
  expect(watch.controlPointsAppeared, 'its control points appear without a manual refresh once computed').toBe(true)
  expect((await controlPointsOn(g.team.app, X)).length, 'the control point of the infusion day is shown').toBe(1)
})

test('T090 AC3 Adding an event that anchors nothing', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const g = await monitored(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m)] }])
  const { surgery } = await eventTypeLabels(dsl)
  await g.team.app.openPatient(g.id)
  await g.team.app.openAgenda()
  const watch = await g.team.app.addEventWatchingMonitoring({ day: X, type: surgery }, 10)
  expect(watch.refusal, 'the surgery is added').toBeNull()
  expect(watch.computingNoticeShown, 'the agenda never tells me a monitoring is being computed').toBe(false)
  const cards = (await g.team.app.agenda()).cards.filter((c) => c.day === X)
  expect(cards.map((c) => fold(c.label)), 'the agenda shows the surgery').toEqual([fold(surgery)])
})

// not observable: T090 AC4 (Monitoring not computed in time) - nothing outside the product can hold the monitoring computation back for 30
// seconds after an addition

test('T090 AC5 Status computed from the owed captures (missed and canceled)', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  // one control point owing two captures: one opening on its day and closing the day after, one opening and closing two days after it
  const g = await monitored(dsl, fixed, ([a, b]) => [{ offset: 0, requests: [engineRequest(a), engineRequest(b, { open: 2, close: closeAfter(2) })] }], { count: 2 })
  await pose(g.team.app, g.id, X)
  await pose(g.team.app, g.id, day(7))
  await g.team.app.openPatient(g.id)
  await g.team.app.openAgenda()
  await cancelEventOn(g.team.app, day(7))
  await fixed.clock.set(at(0, '10:05'))
  // the clock then jumps over the whole window of the second capture: it opens and closes with nothing sent
  await fixed.clock.set(at(3, '08:00'))
  const statuses = (await dsl.developer.patientCaptures(g.id)).filter((c) => c.controlPointDate === X).map((c) => c.status.toUpperCase()).sort()
  expect(statuses, 'precondition: one capture EXPIRED and one MISSED').toEqual(['EXPIRED', 'MISSED'])
  expect(await agendaStatus(dsl, g, X), 'a control point owing one EXPIRED and one MISSED capture reads missed').toBe('missed')
  expect(await agendaStatus(dsl, g, day(7)), 'a control point whose anchoring event is cancelled reads canceled').toBe('canceled')
})

test('T090 AC5 Status computed from the owed captures (open, partial and complete)', async ({ dsl, fixed }) => {
  judgedFrom('T095')
  test.setTimeout(240_000)
  // each control point owes Module A (opening on its day, closing 3 days after) and Module B (opening and closing the day after it)
  const g = await monitored(
    dsl,
    fixed,
    ([a, b]) => [{ offset: 0, requests: [engineRequest(a, { close: closeAfter(3) }), engineRequest(b, { open: 1, close: closeAfter(1) })] }],
    { count: 2, signedIn: true },
  )
  const [a, b] = g.modules
  await pose(g.team.app, g.id, X)
  await pose(g.team.app, g.id, day(1))

  await fixed.clock.set(at(0, '10:05'))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(a)).toBeNull()
  expect([await statusOn(dsl, g.id, X, a), await statusOn(dsl, g.id, X, b)], 'precondition: one RECEIVED, one PENDING').toEqual(['RECEIVED', 'PENDING'])
  expect(await agendaStatus(dsl, g, X), 'one RECEIVED and one PENDING: open').toBe('open')

  await fixed.clock.set(at(1, '10:05'))
  expect([await statusOn(dsl, g.id, X, a), await statusOn(dsl, g.id, X, b)], 'precondition: one RECEIVED, one SENT').toEqual(['RECEIVED', 'SENT'])
  expect(await agendaStatus(dsl, g, X), 'one RECEIVED and one SENT: open').toBe('open')
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(a), 'Module A of the second control point is answered').toBeNull()

  await fixed.clock.set(at(2, '10:05'))
  expect(await statusOn(dsl, g.id, X, b), 'precondition: the second capture became EXPIRED').toBe('EXPIRED')
  expect(await agendaStatus(dsl, g, X), 'one RECEIVED and one EXPIRED: partial').toBe('partial')
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(b), 'Module B of the second control point is answered').toBeNull()
  expect([await statusOn(dsl, g.id, day(1), a), await statusOn(dsl, g.id, day(1), b)], 'precondition: both RECEIVED').toEqual(['RECEIVED', 'RECEIVED'])
  expect(await agendaStatus(dsl, g, day(1)), 'both RECEIVED: complete').toBe('complete')
})

test('T090 AC6 Patient outside my reach', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const g = await monitored(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m)] }])
  await pose(g.team.app, g.id, X)
  await g.team.app.openPatient(g.id)
  const address = await g.team.app.retainPatientRecordAddress()
  const outsider = (await programTeam(dsl, fixed, (await trialConducting(dsl, ['Other follow-up'], 'BOREAL-1')).trial, { on: dsl.device(alias('outsider')).practitioner })).app
  const unknown = await outsider.requestPatientControlPoints(await outsider.unknownPatientRecordAddress())
  expect(unknown.error, 'precondition: an unknown patient\'s control points are refused').toBeTruthy()
  const read = await outsider.requestPatientControlPoints(address)
  expect(read.controlPoints, 'the control points of the patient are not returned').toBeNull()
  expect(fold(read.error ?? ''), `an error is returned, the same as for an unknown patient ("${unknown.error}"), read "${read.error}"`).toBe(fold(unknown.error ?? ''))
})
