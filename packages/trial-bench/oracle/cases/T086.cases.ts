import type { Dsl, EngineCapture, ProgramTemplateInput } from '../dsl'
import { test, expect, judgedFrom, type Fixed } from '../fixed'
import { QOL_FOLLOWUP } from './catalogue'
import {
  cancelEventOn,
  capturesOn,
  closeAfter,
  type EngineControlPoint,
  engineRequest,
  engineTemplate,
  engineTrial,
  eventRef,
  fold,
  type FollowingPatient,
  followingPatient,
  messagesBetween,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  programModule,
  qolPatient,
  statusOn,
} from './given'

// Windows open at 10:00 in Europe/Paris (the template's time zone); X is the day the anchoring treatment infusion is posed on.
const X = '2027-01-11'
const T0 = parisAt(plusDays(X, -3), '08:00')
const day = (n: number) => plusDays(X, n)
const at = (n: number, time: string) => parisAt(day(n), time)

interface Engine extends FollowingPatient {
  id: string
  modules: string[]
  template: ProgramTemplateInput
}

/** Clock at T0; `count` Modules of their own; a template of its own with these control points around the infusion; a patient following it. */
async function engine(
  dsl: Dsl,
  fixed: Fixed,
  points: (modules: string[]) => EngineControlPoint[],
  options: { count?: number; invite?: boolean; signedIn?: boolean } = {},
): Promise<Engine> {
  await fixed.clock.set(T0)
  const modules: string[] = []
  for (const label of ['Morning check', 'Evening check'].slice(0, options.count ?? 1)) modules.push(await programModule(dsl, label))
  const template = engineTemplate('Engine follow-up', points(modules))
  const trial = await engineTrial(dsl, [template])
  const p = await followingPatient(dsl, fixed, trial, template.name, { invite: options.invite, signedIn: options.signedIn })
  return { ...p, id: p.patient.trialIdentifier, modules, template }
}

/** The id the template gives its control point number `index` (explicit step, declared order). */
function pointId(template: ProgramTemplateInput, index: number): string {
  const step = template.scenarios[0].steps[0]
  return step.kind === 'explicit' ? step.controlPoints[index].id : ''
}

/** The captures of the control point `id`. */
async function capturesOf(dsl: Dsl, trialIdentifier: string, id: string): Promise<EngineCapture[]> {
  return (await dsl.developer.patientCaptures(trialIdentifier)).filter((c) => c.controlPoint === id)
}

/** Every message sent to the patient (e-mail address and phone number) after `from` and up to `to`. */
async function toPatient(fixed: Fixed, g: Engine, from: string, to: string) {
  return [...(g.email ? await messagesBetween(fixed, g.email, from, to) : []), ...(g.phone ? await messagesBetween(fixed, g.phone.e164, from, to) : [])]
}

const oneDay = ([m]: string[]): EngineControlPoint[] => [{ offset: 0, requests: [engineRequest(m)] }]

test('T086 AC1 A capture is sent, then received (sent)', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const g = await engine(dsl, fixed, oneDay)
  await pose(g.team.app, g.id, X)
  expect(await statusOn(dsl, g.id, X), 'computed, the capture is PENDING').toBe('PENDING')
  await fixed.clock.set(at(0, '10:05'))
  expect(await statusOn(dsl, g.id, X), 'once its window opened and the due pass ran, the capture is SENT').toBe('SENT')
  const sent = await toPatient(fixed, g, at(0, '00:00'), at(0, '10:05'))
  expect(sent.length, 'the patient\'s notification is sent').toBeGreaterThan(0)
})

test('T086 AC1 A capture is sent, then received (received)', async ({ dsl, fixed }) => {
  judgedFrom('T095')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, oneDay, { signedIn: true })
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0, '10:05'))
  expect(await statusOn(dsl, g.id, X), 'precondition: the capture is SENT').toBe('SENT')
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(await patient.answerQuestionnaire(g.modules[0]), 'the patient answers').toBeNull()
  expect(await statusOn(dsl, g.id, X), 'the capture is RECEIVED').toBe('RECEIVED')
})

test('T086 AC2 A sent capture left unanswered expires', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const g = await engine(dsl, fixed, oneDay)
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0, '10:05'))
  expect(await statusOn(dsl, g.id, X), 'precondition: a SENT capture with no answer').toBe('SENT')
  await fixed.clock.set(at(2, '08:00'))
  expect(await statusOn(dsl, g.id, X), 'its window closed and the expiry pass ran: the capture is EXPIRED').toBe('EXPIRED')
  // not observable: the announcement as expired is an outgoing signal for the care team that nothing shows or consumes before T113/T114
})

test('T086 AC2 A sent capture left unanswered expires (an answer arriving afterwards)', async ({ dsl, fixed }) => {
  judgedFrom('T095')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, oneDay, { signedIn: true })
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0, '10:05'))
  const patient = await patientOnNewDevice(dsl, g.email!)
  await patient.prepareAnswers(g.modules[0])
  await fixed.clock.set(at(2, '08:00'))
  expect(await statusOn(dsl, g.id, X), 'precondition: the capture is EXPIRED').toBe('EXPIRED')
  expect(await patient.sendPreparedAnswers(), 'the answer arriving afterwards is refused').not.toBeNull()
  expect(await statusOn(dsl, g.id, X), 'the capture stays EXPIRED').toBe('EXPIRED')
})

test('T086 AC3 A request never sent is marked missed at its closing', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  // a patient never invited has no contact on record: its notification cannot be sent, so its capture is never dispatched
  const g = await engine(dsl, fixed, oneDay, { invite: false })
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0, '10:05'))
  expect(await statusOn(dsl, g.id, X), 'precondition: nothing could be sent, the capture stays PENDING inside its window').toBe('PENDING')
  await fixed.clock.set(at(2, '08:00'))
  expect(await statusOn(dsl, g.id, X), 'its window closed with nothing sent: the capture is MISSED').toBe('MISSED')
  // not observable: the signal produced for the care team, an outgoing signal nothing shows or consumes before T113/T114
})

test('T086 AC4 Missed and expired are told apart', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const g = await engine(dsl, fixed, ([m]) => [
    { offset: 0, requests: [engineRequest(m)] },
    { offset: 3, requests: [engineRequest(m)] },
  ])
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0, '10:05'))
  expect(await statusOn(dsl, g.id, X), 'precondition: the first capture is sent').toBe('SENT')
  // the clock jumps over the whole window of the second capture: it opens and closes with nothing sent
  await fixed.clock.set(at(5, '08:00'))
  const sentUnanswered = await statusOn(dsl, g.id, X)
  const neverSent = await statusOn(dsl, g.id, day(3))
  expect([neverSent, sentUnanswered], 'the capture never sent is MISSED, the one sent but unanswered is EXPIRED').toEqual(['MISSED', 'EXPIRED'])
})

test('T086 AC5 A settled capture is never marked missed', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, oneDay)
  for (const n of [0, 2, 4]) await pose(g.team.app, g.id, day(n))
  await g.team.app.openPatient(g.id)
  await g.team.app.openAgenda()
  await cancelEventOn(g.team.app, day(2))
  expect(await g.team.app.requestEventRescheduling(g.id, eventRef(day(4)), { day: day(6) }), 'the infusion of day 4 is rescheduled to day 6').toBeNull()
  expect(await statusOn(dsl, g.id, day(2)), 'precondition: the capture of the cancelled infusion is CANCELED').toBe('CANCELED')
  expect(await statusOn(dsl, g.id, day(4)), 'precondition: the capture of the rescheduled infusion is SUPERSEDED').toBe('SUPERSEDED')
  await fixed.clock.set(at(0, '10:05'))
  expect(await statusOn(dsl, g.id, X), 'precondition: the capture of day 0 is SENT').toBe('SENT')
  await fixed.clock.set(at(5, '08:00'))
  const read = [await statusOn(dsl, g.id, X), await statusOn(dsl, g.id, day(2)), await statusOn(dsl, g.id, day(4))]
  expect(read, 'past their closing, the SENT capture expired, the CANCELED and SUPERSEDED ones stayed as they were, none became MISSED').toEqual(['EXPIRED', 'CANCELED', 'SUPERSEDED'])
})

test('T086 AC5 A settled capture is never marked missed (received)', async ({ dsl, fixed }) => {
  judgedFrom('T095')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, oneDay, { signedIn: true })
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0, '10:05'))
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(await patient.answerQuestionnaire(g.modules[0])).toBeNull()
  expect(await statusOn(dsl, g.id, X), 'precondition: the capture is RECEIVED').toBe('RECEIVED')
  await fixed.clock.set(at(3, '08:00'))
  expect(await statusOn(dsl, g.id, X), 'past its closing, the RECEIVED capture does not become MISSED').toBe('RECEIVED')
})

test('T086 AC6 The engine catches up after a stop', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const g = await engine(dsl, fixed, oneDay)
  await pose(g.team.app, g.id, X)
  expect(await statusOn(dsl, g.id, X), 'precondition: the capture is PENDING').toBe('PENDING')
  // the clock jumps from before the opening to after the closing: the capture fell due and its window closed while nothing ran
  await fixed.clock.set(at(2, '08:00'))
  expect(await statusOn(dsl, g.id, X), 'when the pass runs, it is marked MISSED rather than staying pending').toBe('MISSED')
})

test('T086 AC7 An answer given after the control point date is late (no answer on the day)', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const g = await engine(dsl, fixed, oneDay)
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0, '10:05'))
  expect(await statusOn(dsl, g.id, X), 'precondition: a SENT capture whose control point date is day 0, closing on day 1').toBe('SENT')
  await fixed.clock.set(at(1, '08:00'))
  expect(await statusOn(dsl, g.id, X), 'its control point date passed with no answer: the capture is still SENT').toBe('SENT')
  // not observable: "nothing is announced" - no announcement of the engine is shown or consumed before T113
})

test('T086 AC7 An answer given after the control point date is late (late and on time)', async ({ dsl, fixed }) => {
  judgedFrom('T095')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, oneDay, { signedIn: true })
  await pose(g.team.app, g.id, X)
  await pose(g.team.app, g.id, day(1))
  await fixed.clock.set(at(1, '10:05'))
  expect([await statusOn(dsl, g.id, X), await statusOn(dsl, g.id, day(1))], 'precondition: both captures are SENT').toEqual(['SENT', 'SENT'])
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(await patient.answerQuestionnaire(g.modules[0])).toBeNull()
  expect(await patient.answerQuestionnaire(g.modules[0])).toBeNull()
  const [late] = await capturesOn(dsl, g.id, X)
  const onTime = (await capturesOn(dsl, g.id, day(1)))[0]
  expect([late.status.toUpperCase(), onTime.status.toUpperCase()], 'both captures are RECEIVED').toEqual(['RECEIVED', 'RECEIVED'])
  expect(late.answer, 'the answer given the day after its control point date is recorded as late').toBe('late')
  expect(onTime.answer, 'the answer given on its control point date is recorded as on time').toBe('on time')
})

const pendingAndSent = ([m]: string[]): EngineControlPoint[] => [
  { offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] },
  { offset: 2, requests: [engineRequest(m)] },
]

test('T086 AC8 Cancelling an event cancels what was not sent yet', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, pendingAndSent)
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0, '10:05'))
  expect([await statusOn(dsl, g.id, X), await statusOn(dsl, g.id, day(2))], 'precondition: one SENT capture and one PENDING').toEqual(['SENT', 'PENDING'])
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openAgenda()
  await cancelEventOn(app, X)
  expect(await statusOn(dsl, g.id, day(2)), 'the PENDING capture is CANCELED').toBe('CANCELED')
  expect(await statusOn(dsl, g.id, X), 'the SENT capture stays SENT').toBe('SENT')
  await fixed.clock.set(at(2, '10:05'))
  expect(await statusOn(dsl, g.id, day(2)), 'the CANCELED capture stays CANCELED once its window opened').toBe('CANCELED')
  const sent = await toPatient(fixed, g, at(0, '10:05'), at(2, '10:05'))
  expect(sent.length, `it is never sent: nothing reaches the patient, read ${JSON.stringify(sent)}`).toBe(0)
})

test('T086 AC8 Cancelling an event cancels what was not sent yet (the SENT capture can still be answered)', async ({ dsl, fixed }) => {
  judgedFrom('T095')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, pendingAndSent, { signedIn: true })
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0, '10:05'))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openAgenda()
  await cancelEventOn(app, X)
  expect(await statusOn(dsl, g.id, X), 'precondition: the SENT capture stays SENT').toBe('SENT')
  await fixed.clock.set(at(1, '10:05'))
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(await patient.answerQuestionnaire(g.modules[0]), 'it can still be answered before its window closes').toBeNull()
  expect(await statusOn(dsl, g.id, X), 'the capture is RECEIVED').toBe('RECEIVED')
})

/** Control points 0 (Module A), 1 (Module B) and 4 (Module B) around the infusion; the first two close 3 days after their date. */
const threeSlots = ([a, b]: string[]): EngineControlPoint[] => [
  { offset: 0, requests: [engineRequest(a, { close: closeAfter(3) })] },
  { offset: 1, requests: [engineRequest(b, { close: closeAfter(3) })] },
  { offset: 4, requests: [engineRequest(b)] },
]

test('T086 AC9 Rescheduling an event', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, threeSlots, { count: 2 })
  const [cp0, cp1, cp4] = [0, 1, 2].map((i) => pointId(g.template, i))
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(1, '10:05'))
  expect([await statusOn(dsl, g.id, X), await statusOn(dsl, g.id, day(1)), await statusOn(dsl, g.id, day(4))], 'precondition: two SENT captures and one PENDING').toEqual([
    'SENT',
    'SENT',
    'PENDING',
  ])
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  expect(await app.requestEventRescheduling(g.id, eventRef(X), { day: day(2) }), 'the infusion is rescheduled two days later').toBeNull()

  const slot4 = (await capturesOf(dsl, g.id, cp4)).map((c) => [c.controlPointDate, c.status.toUpperCase()]).sort()
  expect(slot4, 'the PENDING capture is SUPERSEDED and the slot of the new day is a new PENDING capture').toEqual([
    [day(4), 'SUPERSEDED'],
    [day(6), 'PENDING'],
  ])
  for (const [id, date, closes] of [
    [cp0, X, day(5)],
    [cp1, day(1), day(6)],
  ]) {
    const captures = await capturesOf(dsl, g.id, id)
    expect(captures.length, `the SENT slot of ${date} is not asked again, read ${JSON.stringify(captures)}`).toBe(1)
    expect([captures[0].status.toUpperCase(), captures[0].controlPointDate], `the SENT capture of ${date} stays SENT and keeps its control point date`).toEqual(['SENT', date])
    expect(captures[0].closesOn, `it closes on the closing the rescheduled event now gives, ${closes}`).toBe(closes)
  }
})

test('T086 AC9 Rescheduling an event (a RECEIVED capture)', async ({ dsl, fixed }) => {
  judgedFrom('T095')
  test.setTimeout(150_000)
  const g = await engine(dsl, fixed, threeSlots, { count: 2, signedIn: true })
  const cp0 = pointId(g.template, 0)
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(1, '10:05'))
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(await patient.answerQuestionnaire(g.modules[0])).toBeNull()
  const before = await capturesOf(dsl, g.id, cp0)
  expect(before.map((c) => c.status.toUpperCase()), 'precondition: the capture of day 0 is RECEIVED').toEqual(['RECEIVED'])
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  expect(await app.requestEventRescheduling(g.id, eventRef(X), { day: day(2) })).toBeNull()
  expect(await capturesOf(dsl, g.id, cp0), 'the RECEIVED capture is unchanged and its slot is not asked again').toEqual(before)
})

test('T086 AC10 The reference program produces its dates', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  await fixed.clock.set('2026-12-01T12:00:00Z')
  const { by, patient } = await qolPatient(dsl, fixed)
  await pose(by.app, patient.trialIdentifier, X)
  const expected: string[] = []
  for (const scenario of QOL_FOLLOWUP.scenarios.filter((s) => s.anchor.subType === 'treatment-infusion')) {
    let origin = X
    for (const step of scenario.steps) {
      if (step.kind === 'explicit') {
        for (const p of step.controlPoints) expected.push(`${fold(scenario.name)} | ${fold(p.occurrenceName ?? '')} | ${plusDays(origin, p.offset)}`)
        origin = plusDays(origin, step.controlPoints[step.controlPoints.length - 1].offset)
      } else {
        for (let k = 0; k * step.every < step.lasts; k += 1) expected.push(`${fold(scenario.name)} | ${fold(step.occurrenceName)} | ${plusDays(origin, k * step.every)}`)
        origin = plusDays(origin, step.lasts)
      }
    }
  }
  const placed = await dsl.developer.patientControlPoints(patient.trialIdentifier)
  const read = placed.map((p) => `${fold(p.scenario)} | ${fold(p.occurrenceName ?? '')} | ${p.date}`)
  expect(read.sort(), 'the control point dates are the ones reference/catalogue.md §8.2 states').toEqual(expected.sort())
  const vitals = placed.filter((p) => fold(p.occurrenceName ?? '') === fold('Weekly vital signs')).map((p) => p.date).sort()
  expect(vitals, '"Weekly vital signs" on days 0, 7, 14, 21, 28 and 35').toEqual([0, 7, 14, 21, 28, 35].map(day))
  const month12 = placed.find((p) => fold(p.occurrenceName ?? '') === fold('Month 12'))
  expect(month12?.requests.map((r) => r.closesOn), 'the last window, of "Month 12", closes on day 367').toEqual(month12?.requests.map(() => day(367)))
  expect(month12?.requests.length ?? 0, 'precondition: "Month 12" carries its requests').toBeGreaterThan(0)
})
