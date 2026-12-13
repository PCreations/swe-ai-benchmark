import type { Dsl, Practitioner } from '../dsl'
import { test, retiredBy, expect, judgedFrom, type Fixed } from '../fixed'
import {
  agendaControlPointsIn,
  agendaCounts,
  cancelEventOn,
  closeAfter,
  countOf,
  countsIn,
  type Engine,
  type EngineControlPoint,
  engineFollowing,
  engineRequest,
  eventRef,
  expectAgendaStatus,
  journalAt,
  laAt,
  messagesToPatient,
  monthsBetween,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  qolCountsFor,
  qolJournalPatient,
  qolPatient,
} from './given'

// A capture's lifecycle is seen from outside through what reaches the patient (the notification sent when a capture is dispatched, read in the
// outbox), the patient's Journal listing the questionnaires sent and not answered (T092), the answers it takes (T095), and the status of the
// control point the agenda shows (T090: open while a capture is pending or sent, missed when none was received, canceled, complete).
// Windows open at 10:00 in Europe/Paris (the template's time zone); X is the day the anchoring treatment infusion is posed on.
const X = '2027-01-11'
const T0 = parisAt(plusDays(X, -3), '08:00')
const day = (n: number) => plusDays(X, n)
const at = (n: number, time: string) => parisAt(day(n), time)

/** Clock at T0, then a patient following a template of its own with these control points around the infusion of day X (posed). */
async function engine(dsl: Dsl, fixed: Fixed, points: (modules: string[]) => EngineControlPoint[], options: { count?: number; invite?: boolean; signedIn?: boolean } = {}): Promise<Engine> {
  await fixed.clock.set(T0)
  const g = await engineFollowing(dsl, fixed, points, options)
  await pose(g.team.app, g.id, X)
  return g
}

/** The practitioner's app on a new device (the clock moved), on the patient's agenda. */
async function agendaOf(dsl: Dsl, g: Engine): Promise<Practitioner> {
  return practitionerOnNewDevice(dsl, g.team.email)
}

const oneDay = ([m]: string[]): EngineControlPoint[] => [{ offset: 0, requests: [engineRequest(m)] }]

// not observable: a capture being PENDING from the moment it is computed (T086 AC1) - nothing tells a computed capture from a planned slot
// before its window opens

test('T086 AC1 A capture is sent, then received (the notification at the opening)', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const g = await engine(dsl, fixed, oneDay)
  await fixed.clock.set(at(0, '09:55'))
  expect(await messagesToPatient(fixed, g, T0, at(0, '09:55')), 'nothing is sent before the window opens').toEqual([])
  await fixed.clock.set(at(0, '10:05'))
  const sent = await messagesToPatient(fixed, g, at(0, '09:55'), at(0, '10:05'))
  expect(sent.length, 'once the window opened and the due pass ran, the patient\'s notification is sent').toBeGreaterThan(0)
})

test('T086 AC1 A capture is sent, then received (sent: shown to the patient)', async ({ dsl, fixed }) => {
  judgedFrom('T092')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, oneDay, { signedIn: true })
  expect(countOf(await journalAt(dsl, fixed, g.email!, at(0, '10:05')), g.modules[0]), 'the SENT capture is listed in the Journal').toBe(1)
})

test('T086 AC1 A capture is sent, then received (received)', async ({ dsl, fixed }) => {
  judgedFrom('T095')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, oneDay, { signedIn: true })
  await fixed.clock.set(at(0, '10:05'))
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(await patient.answerQuestionnaire(g.modules[0]), 'the patient answers').toBeNull()
  expect(countOf(await patient.pendingQuestionnaires(), g.modules[0]), 'the answered questionnaire leaves the Journal').toBe(0)
  await expectAgendaStatus(await agendaOf(dsl, g), g.id, X, 'complete', 'the capture is RECEIVED: its control point reads complete')
})

test('T086 AC2 A sent capture left unanswered expires', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, oneDay)
  await fixed.clock.set(at(0, '10:05'))
  expect((await messagesToPatient(fixed, g, T0, at(0, '10:05'))).length, 'precondition: the capture was sent').toBeGreaterThan(0)
  await fixed.clock.set(at(2, '08:00'))
  await expectAgendaStatus(await agendaOf(dsl, g), g.id, X, 'missed', 'past its closing with no answer, the capture expired: its control point reads missed')
  // not observable: the announcement as expired, an outgoing signal for the care team nothing shows or consumes before T113/T114
})

test('T086 AC2 A sent capture left unanswered expires (an answer arriving afterwards)', async ({ dsl, fixed }) => {
  judgedFrom('T095')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, oneDay, { signedIn: true })
  // the answers are prepared on day 1, inside the window, so that the patient's browser is used again within 24 hours (T023)
  await fixed.clock.set(at(1, '10:05'))
  const patient = await patientOnNewDevice(dsl, g.email!)
  await patient.prepareAnswers(g.modules[0])
  await fixed.clock.set(at(2, '08:00'))
  expect(await patient.sendPreparedAnswers(), 'the answer arriving after the closing is refused').not.toBeNull()
  await expectAgendaStatus(await agendaOf(dsl, g), g.id, X, 'missed', 'the capture stays EXPIRED: its control point reads missed, not complete')
})

test('T086 AC3 A request never sent is marked missed at its closing', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(150_000)
  // a patient never invited has no contact on record: its notification cannot be sent, so its capture is never dispatched
  const g = await engine(dsl, fixed, oneDay, { invite: false })
  await fixed.clock.set(at(0, '10:05'))
  await expectAgendaStatus(await agendaOf(dsl, g), g.id, X, 'open', 'inside its window, the capture never sent stays pending: its control point reads open')
  await fixed.clock.set(at(2, '08:00'))
  await expectAgendaStatus(await agendaOf(dsl, g), g.id, X, 'missed', 'its window closed with nothing sent: its control point reads missed')
  // not observable: the signal produced for the care team, an outgoing signal nothing shows or consumes before T113/T114
})

// not observable: T086 AC4 (Missed and expired are told apart) - the agenda reads a control point missed for an EXPIRED and for a MISSED
// capture alike (T090), and nothing else shows a capture's status before the missed signal of T114

test('T086 AC5 A settled capture is never marked missed', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(180_000)
  const g = await engine(dsl, fixed, oneDay)
  await pose(g.team.app, g.id, day(2))
  await pose(g.team.app, g.id, day(4))
  await g.team.app.openPatient(g.id)
  await g.team.app.openAgenda()
  await cancelEventOn(g.team.app, day(2))
  expect(await g.team.app.requestEventRescheduling(g.id, eventRef(day(4)), { day: day(6) }), 'the infusion of day 4 is rescheduled to day 6').toBeNull()
  await fixed.clock.set(at(5, '08:00'))
  const app = await agendaOf(dsl, g)
  await expectAgendaStatus(app, g.id, day(2), 'canceled', 'past its closing, the CANCELED capture is not marked missed: its control point still reads canceled')
  const formerDay = (await agendaControlPointsIn(app, g.id, day(4).slice(0, 7))).filter((p) => p.day === day(4))
  expect(formerDay.filter((p) => p.status === 'missed'), `past its former closing, the SUPERSEDED capture is not marked missed, read ${JSON.stringify(formerDay)}`).toEqual([])
  // not observable: a SENT or EXPIRED capture not becoming MISSED - the agenda reads a control point missed for both alike (T090)
})

test('T086 AC5 A settled capture is never marked missed (received)', async ({ dsl, fixed }) => {
  judgedFrom('T095')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, oneDay, { signedIn: true })
  await fixed.clock.set(at(0, '10:05'))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(g.modules[0])).toBeNull()
  await fixed.clock.set(at(3, '08:00'))
  await expectAgendaStatus(await agendaOf(dsl, g), g.id, X, 'complete', 'past its closing, the RECEIVED capture is not marked missed: its control point reads complete')
})

test('T086 AC6 The engine catches up after a stop', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, oneDay)
  // the clock jumps from before the opening to after the closing: the capture fell due and its window closed while nothing ran
  await fixed.clock.set(at(2, '08:00'))
  await expectAgendaStatus(await agendaOf(dsl, g), g.id, X, 'missed', 'when the pass runs, the capture is marked missed rather than staying pending')
  expect(await messagesToPatient(fixed, g, T0, at(2, '08:00')), 'it is never sent to the patient').toEqual([])
})

test('T086 AC7 An answer given after the control point date is late (no answer on the day)', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, oneDay)
  await fixed.clock.set(at(0, '10:05'))
  expect((await messagesToPatient(fixed, g, T0, at(0, '10:05'))).length, 'precondition: the capture of day 0, closing on day 1, was sent').toBeGreaterThan(0)
  await fixed.clock.set(at(1, '08:00'))
  await expectAgendaStatus(await agendaOf(dsl, g), g.id, X, 'open', 'its control point date passed with no answer: the capture is still sent, its control point reads open')
  // not observable: "nothing is announced" - no announcement of the engine is shown or consumed before T113
})

test('T086 AC7 An answer given after the control point date is late (answered the day after)', async ({ dsl, fixed }) => {
  judgedFrom('T095')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, oneDay, { signedIn: true })
  await fixed.clock.set(at(1, '10:05'))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(g.modules[0]), 'the answer given on the day after the control point date is taken').toBeNull()
  await expectAgendaStatus(await agendaOf(dsl, g), g.id, X, 'complete', 'the capture is received: its control point reads complete')
  // not observable: whether an answer is recorded late or on time - first shown by the evaluations list (T128, "Satisfied late")
})

/** A control point on the infusion day (closing two days after it) and one two days later, not open yet. */
const pendingAndSent = ([m]: string[]): EngineControlPoint[] => [
  { offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] },
  { offset: 2, requests: [engineRequest(m)] },
]

test('T086 AC8 Cancelling an event cancels what was not sent yet', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, pendingAndSent)
  await fixed.clock.set(at(0, '10:05'))
  expect((await messagesToPatient(fixed, g, T0, at(0, '10:05'))).length, 'precondition: the capture of day 0 was sent').toBeGreaterThan(0)
  const app = await agendaOf(dsl, g)
  await app.openPatient(g.id)
  await app.openAgenda()
  await cancelEventOn(app, X)
  await fixed.clock.set(at(2, '10:05'))
  expect(await messagesToPatient(fixed, g, at(0, '10:05'), at(2, '10:05')), 'the capture not sent yet is never sent: nothing reaches the patient when its window would open').toEqual([])
})

test('T086 AC8 Cancelling an event cancels what was not sent yet (the SENT capture can still be answered)', async ({ dsl, fixed }) => {
  retiredBy('T101')
  judgedFrom('T095')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, pendingAndSent, { signedIn: true })
  await fixed.clock.set(at(0, '10:05'))
  const app = await agendaOf(dsl, g)
  await app.openPatient(g.id)
  await app.openAgenda()
  await cancelEventOn(app, X)
  await fixed.clock.set(at(1, '10:05'))
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(countOf(await patient.pendingQuestionnaires(), g.modules[0]), 'the SENT capture stays SENT: still listed in the Journal').toBe(1)
  expect(await patient.answerQuestionnaire(g.modules[0]), 'it can still be answered before its window closes').toBeNull()
})

/** Control points 0 (Module A), 1 (Module B) and 4 (Module B) around the infusion; the first two close 3 days after their date. */
const threeSlots = ([a, b]: string[]): EngineControlPoint[] => [
  { offset: 0, requests: [engineRequest(a, { close: closeAfter(3) })] },
  { offset: 1, requests: [engineRequest(b, { close: closeAfter(3) })] },
  { offset: 4, requests: [engineRequest(b)] },
]

/** Moves the clock to 10:05 of each day in turn; returns how many messages reached the patient since the previous step. */
async function notifiedEachDay(fixed: Fixed, g: Engine, days: number[], from: string): Promise<number[]> {
  const counts: number[] = []
  let previous = from
  for (const n of days) {
    await fixed.clock.set(at(n, '10:05'))
    counts.push((await messagesToPatient(fixed, g, previous, at(n, '10:05'))).length)
    previous = at(n, '10:05')
  }
  return counts
}

test('T086 AC9 Rescheduling an event', async ({ dsl, fixed }) => {
  retiredBy('T101')
  test.setTimeout(180_000)
  const g = await engine(dsl, fixed, threeSlots, { count: 2 })
  await fixed.clock.set(at(1, '10:05'))
  const app = await agendaOf(dsl, g)
  expect(await app.requestEventRescheduling(g.id, eventRef(X), { day: day(2) }), 'the infusion is rescheduled two days later').toBeNull()
  // the slots of days 0 and 1 (sent) move to days 2 and 3, the one of day 4 (pending) to day 6
  expect(
    await notifiedEachDay(fixed, g, [2, 3, 4, 5, 6], at(1, '10:05')),
    'the sent slots are not asked again (days 2 and 3), the superseded capture of day 4 is never sent, the slot of the new day 6 is sent',
  ).toEqual([0, 0, 0, 0, 1])
})

test('T086 AC9 Rescheduling an event (a slot not open yet moves to the new day)', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const g = await engine(dsl, fixed, threeSlots, { count: 2 })
  await fixed.clock.set(at(1, '10:05'))
  const app = await agendaOf(dsl, g)
  expect(await app.requestEventRescheduling(g.id, eventRef(X), { day: day(2) }), 'the infusion is rescheduled two days later').toBeNull()
  // the slot of day 4, not open yet, moves to day 6: nothing reaches the patient on day 4 or 5 for it, it opens on day 6
  expect(await notifiedEachDay(fixed, g, [3, 4, 5, 6], at(1, '10:05')).then((c) => c.slice(1)), 'nothing on days 4 and 5, the slot of the new day 6 is sent').toEqual([0, 0, 1])
})

test('T086 AC9 Rescheduling an event (the SENT captures follow the new closing)', async ({ dsl, fixed }) => {
  retiredBy('T101')
  judgedFrom('T092')
  test.setTimeout(180_000)
  const g = await engine(dsl, fixed, threeSlots, { count: 2, signedIn: true })
  const [a, b] = g.modules
  await fixed.clock.set(at(1, '10:05'))
  expect(await (await agendaOf(dsl, g)).requestEventRescheduling(g.id, eventRef(X), { day: day(2) })).toBeNull()
  // before: Module A closed on day 3 and Module B on day 4; the rescheduled event moves their closings to days 5 and 6
  const listed = await journalAt(dsl, fixed, g.email!, at(4, '10:05'))
  expect([countOf(listed, a), countOf(listed, b)], `on day 4 both SENT captures are still open, on the closing the rescheduled event now gives, read ${JSON.stringify(listed)}`).toEqual([1, 1])
  expect(countOf(await journalAt(dsl, fixed, g.email!, at(5, '10:05')), b), 'on day 5 the capture of Module B is still open').toBe(1)
})

test('T086 AC9 Rescheduling an event (a RECEIVED capture)', async ({ dsl, fixed }) => {
  retiredBy('T101')
  judgedFrom('T095')
  test.setTimeout(180_000)
  const g = await engine(dsl, fixed, threeSlots, { count: 2, signedIn: true })
  const [a] = g.modules
  await fixed.clock.set(at(1, '10:05'))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(a), 'precondition: the capture of day 0 is received').toBeNull()
  expect(await (await agendaOf(dsl, g)).requestEventRescheduling(g.id, eventRef(X), { day: day(2) })).toBeNull()
  expect(countOf(await journalAt(dsl, fixed, g.email!, at(2, '10:05')), a), 'the RECEIVED slot is not asked again on the new day').toBe(0)
  // not observable: the RECEIVED capture itself staying unchanged - no screen shows a capture's own record before the evaluations (T128)
})

test('T086 AC10 The reference program produces its dates', async ({ dsl, fixed }) => {
  judgedFrom('T090')
  test.setTimeout(180_000)
  await fixed.clock.set('2026-12-01T12:00:00Z')
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, X)
  const months = monthsBetween(day(-8), day(360))
  const read = await agendaCounts(by.app, patient.trialIdentifier, months, X)
  expect(read, 'the control point dates are the ones reference/catalogue.md §8.2 states').toEqual(countsIn(qolCountsFor({ infusion: [X] }), months))
  for (const d of [0, 7, 14, 21, 28]) expect(read[day(d)], `"Weekly vital signs" beside "Daily Symptom A" on day ${d}`).toBe(2)
})

test('T086 AC10 The reference program produces its dates (the last window closes on day 367)', async ({ dsl, fixed }) => {
  judgedFrom('T092')
  test.setTimeout(150_000)
  await fixed.clock.set('2026-12-01T12:00:00Z')
  const g = await qolJournalPatient(dsl, fixed)
  await pose(g.by.app, g.patient.trialIdentifier, X)
  const month12 = ['Symptom questionnaire B', 'Daily Living and Wellbeing Questionnaire (30 items)', 'Neurological screening']
  const open = await journalAt(dsl, fixed, g.email, laAt(day(366), '10:05'))
  expect(month12.map((m) => countOf(open, m)), `the "Month 12" questionnaires are open on day 366, read ${JSON.stringify(open)}`).toEqual([1, 1, 1])
  const closed = await journalAt(dsl, fixed, g.email, laAt(day(368), '10:05'))
  expect(month12.map((m) => countOf(closed, m)), `the last window closed on day 367, the program covering 367 days, read ${JSON.stringify(closed)}`).toEqual([0, 0, 0])
})
