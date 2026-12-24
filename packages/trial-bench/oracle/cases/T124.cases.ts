import type { Dsl, ReviewStatus } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import {
  answerAt,
  editPractitioner,
  holds,
  type MonitoredPatient,
  namedWithProfession,
  parisAt,
  plusDays,
  practitionerOnNewDevice,
  reviewOf,
  reviewWhen,
  setFromList,
  type SignalTeam,
  signalPatient,
  signalTeam,
  statusOf,
  wholeSignalsList,
} from './given'

// Each scenario has a practitioner of its own (a program team of its own organization; profession "Physician"), so its Signals list
// (T115) holds only that scenario's patients. Their control point, on the treatment infusion posed on X, requests a Module of its own
// ("Nausea" then "Appetite") on whose questions a rule of its own raises MODERATE on "Sometimes" and SEVERE on "Often". A status set some
// time ago is set with the test clock at that moment; the list is then read with the clock moved on, on a device signed in afresh when
// the clock moved by more than a working day.
const X = '2027-01-11'
const at = (time: string, n = 0) => parisAt(plusDays(X, n), time)
const PROFESSION = 'Physician'

async function team(dsl: Dsl, fixed: Fixed, start = at('06:00')): Promise<SignalTeam> {
  await fixed.clock.set(start)
  const g = await signalTeam(dsl, fixed, [0])
  await editPractitioner(dsl, g.team.email, { profession: PROFESSION })
  return g
}

/** Sets each patient's status at its moment (test clock), in the given order, each from a device signed in afresh. */
async function setAt(dsl: Dsl, fixed: Fixed, g: SignalTeam, steps: [MonitoredPatient, ReviewStatus, string][]): Promise<void> {
  for (const [p, status, instant] of steps) {
    await fixed.clock.set(instant)
    await setFromList(await practitionerOnNewDevice(dsl, g.team.email), p.id, status)
  }
}

/** The test clock runs on after a set and the evaluation is asynchronous, so a status lands a few seconds past its minute: reading half a minute later keeps a floored and a rounded count equal. */
const midMinute = (iso: string) => new Date(Date.parse(iso) + 30_000).toISOString()

test('T124 AC1 See who set the status', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, null)
  const b = await signalPatient(dsl, fixed, g, X)
  await setFromList(g.team.app, a.id, 'FOLLOWING')
  await answerAt(dsl, fixed, b, g.module, at('10:05'), 'Often', 'Never')
  await reviewWhen(g.team.app, b.id, (r) => r.review?.status === 'NEED_REVIEW', 'precondition: the platform set Patient B to NEED_REVIEW')
  const ra = await reviewOf(g.team.app, a.id)
  fixed.text.same(ra?.setBy, namedWithProfession(g.team, PROFESSION))
  const rb = await reviewOf(g.team.app, b.id)
  fixed.text.same(rb?.setBy, 'the platform')
  expect(holds(ra?.review?.onDemand, namedWithProfession(g.team, PROFESSION)), `on demand, the status of Patient A reads who set it, read "${ra?.review?.onDemand}"`).toBe(true)
  expect(holds(rb?.review?.onDemand, 'the platform'), `on demand, the status of Patient B reads that the platform set it, read "${rb?.review?.onDemand}"`).toBe(true)
  for (const [p, r] of [[a, ra], [b, rb]] as const) {
    expect(/\d{1,2}:\d{2}|\d{1,2}\/\d{2}|\bago\b|today|yesterday/i.test(r?.review?.onDemand ?? ''), `on demand, the status of ${p.id} reads when it was set, read "${r?.review?.onDemand}"`).toBe(true)
  }
})

test('T124 AC2 A new signal on a patient set to review by hand', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, X)
  await setFromList(g.team.app, a.id, 'NEED_REVIEW')
  await answerAt(dsl, fixed, a, g.module, at('10:05'), 'Often', 'Never')
  await reviewWhen(g.team.app, a.id, (r) => holds(r.setBy, 'the platform'), 'the platform becomes who set the status of Patient A')
  await fixed.clock.set(midMinute(at('10:45')))
  const review = await reviewOf(g.team.app, a.id)
  expect(review?.review?.status, 'Patient A stays NEED_REVIEW').toBe('NEED_REVIEW')
  expect(review?.timeInStatus?.text ?? '', `the time in status counts from the evaluation (forty minutes), not from the hand-set status (06:00), read ${JSON.stringify(review)}`).toMatch(/\b40\s*min/i)
})

test('T124 AC3 Read the time in status', async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  const g = await team(dsl, fixed, at('06:00', -2))
  const [a, b, c] = [await signalPatient(dsl, fixed, g, null), await signalPatient(dsl, fixed, g, null), await signalPatient(dsl, fixed, g, null)]
  await setAt(dsl, fixed, g, [
    [c, 'FOLLOWING', at('10:00', -2)],
    [b, 'FOLLOWING', at('07:00')],
    [a, 'FOLLOWING', at('09:48')],
  ])
  await fixed.clock.set(midMinute(at('10:00')))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await wholeSignalsList(app)
  const read = async (p: MonitoredPatient) => (await app.signalsListReview(p.id))?.timeInStatus?.text ?? ''
  expect(await read(a), 'twelve minutes').toMatch(/\b12\s*min/i)
  expect(await read(b), 'three hours').toMatch(/\b3\s*h/i)
  expect(await read(c), 'two days').toMatch(/\b2\s*d/i)
})

test('T124 AC4 Past the thresholds of its status', async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  const g = await team(dsl, fixed, at('06:00', -3))
  const [a, b] = [await signalPatient(dsl, fixed, g, null), await signalPatient(dsl, fixed, g, null)]
  await setAt(dsl, fixed, g, [
    [b, 'NEED_REVIEW', at('08:00', -3)],
    [a, 'NEED_REVIEW', at('08:00', -1)],
  ])
  await fixed.clock.set(at('20:00'))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await wholeSignalsList(app)
  const ra = await app.signalsListReview(a.id)
  const rb = await app.signalsListReview(b.id)
  expect(ra?.timeInStatus?.state, `NEED_REVIEW for more than one day and less than two: "watch", read ${JSON.stringify(ra)}`).toBe('watch')
  expect(rb?.timeInStatus?.state, `NEED_REVIEW for more than two days: "late", read ${JSON.stringify(rb)}`).toBe('late')
  expect([statusOf(ra), statusOf(rb)], 'neither status changes').toEqual(['NEED_REVIEW', 'NEED_REVIEW'])
})

test('T124 AC5 A status the platform set is timed to the minute', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const b = await signalPatient(dsl, fixed, g, X)
  await answerAt(dsl, fixed, b, g.module, at('10:05'), 'Often', 'Never')
  await reviewWhen(g.team.app, b.id, (r) => holds(r.setBy, 'the platform'), 'precondition: the platform set Patient B to NEED_REVIEW')
  await fixed.clock.set(midMinute(at('10:45')))
  const review = await reviewOf(g.team.app, b.id)
  expect(review?.timeInStatus?.text ?? '', `forty minutes in status, read ${JSON.stringify(review)}`).toMatch(/\b40\s*min/i)
})

test('T124 AC6 Show or hide who set the status and since when', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, null)
  await setFromList(g.team.app, a.id, 'FOLLOWING')
  await wholeSignalsList(g.team.app)
  const options = (await g.team.app.signalsListDisplayOptions()).filter((o) => o.property === 'who set the status' || o.property === 'time in status')
  expect(options, `by default, the display configuration offers both properties, shown, read ${JSON.stringify(options)}`).toEqual(
    expect.arrayContaining([
      { property: 'who set the status', shown: true },
      { property: 'time in status', shown: true },
    ]),
  )
  await g.team.app.showSignalsListProperty('who set the status', false)
  await g.team.app.showSignalsListProperty('time in status', false)
  const view = await g.team.app.signalsList()
  expect(view.displayed, 'the list no longer shows who set the status').not.toContain('who set the status')
  expect(view.displayed, 'nor the time in status').not.toContain('time in status')
  const review = await g.team.app.signalsListReview(a.id)
  expect([review?.setBy, review?.timeInStatus], 'the row no longer reads them').toEqual([null, null])
  expect(review?.review?.status, 'the review status itself stays displayed').toBe('FOLLOWING')
})

test('T124 AC7 An up-to-date patient never turns late', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await team(dsl, fixed, at('06:00', -31))
  const c = await signalPatient(dsl, fixed, g, null)
  await setFromList(g.team.app, c.id, 'FOLLOWING')
  await setAt(dsl, fixed, g, [[c, 'UP_TO_DATE', at('09:00', -30)]])
  await fixed.clock.set(at('10:00'))
  const review = await reviewOf(await practitionerOnNewDevice(dsl, g.team.email), c.id)
  expect(review?.review?.status, 'precondition: Patient C is UP_TO_DATE').toBe('UP_TO_DATE')
  expect(review?.timeInStatus?.text ?? '', `precondition: for thirty days, read ${JSON.stringify(review)}`).toMatch(/\b30\s*d/i)
  expect(review?.timeInStatus?.state, 'its time is in neither the "watch" nor the "late" state').toBe('none')
})

test('T124 AC8 Not billable time', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, null)
  await setFromList(g.team.app, a.id, 'FOLLOWING')
  const time = (await reviewOf(g.team.app, a.id))?.timeInStatus
  expect(holds(time?.onDemand, 'In this status since'), `on demand, the time reads as time in the status, read "${time?.onDemand}"`).toBe(true)
  const text = time?.onDemand ?? ''
  expect(/bill/i.test(text.replace(/\b(not|never|non-?)\s+billable/gi, '')), `never as billable time, read "${text}"`).toBe(false)
})
