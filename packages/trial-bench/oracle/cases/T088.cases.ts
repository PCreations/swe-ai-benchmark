import type { Duration, Dsl, Reminders } from '../dsl'
import { test, retiredBy, expect, judgedFrom, type Fixed, type SentMessage } from '../fixed'
import {
  closeAfter,
  type EngineControlPoint,
  engineRequest,
  engineTemplate,
  engineTrial,
  eventRef,
  fold,
  type FollowingPatient,
  followingPatient,
  holds,
  messagesBetween,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  programModule,
  countOf,
  journalAt,
  withoutLinks,
} from './given'

const X = '2027-01-11'
const T0 = parisAt(plusDays(X, -8), '08:00')
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

const days = (value: number): Duration => ({ value, unit: 'days' })
const hours = (value: number): Duration => ({ value, unit: 'hours' })
const chain = (firstDelay: Duration, interval: Duration | null, count: number | null): Reminders => ({ firstDelay, interval, count })

interface Chased extends FollowingPatient {
  id: string
  modules: string[]
  program: string
}

/** Clock at T0; Modules of their own; a template of its own with these control points around the infusion; a patient following it, the infusion posed on X. */
async function chased(dsl: Dsl, fixed: Fixed, points: (modules: string[]) => EngineControlPoint[], options: { count?: number; signedIn?: boolean } = {}): Promise<Chased> {
  await fixed.clock.set(T0)
  const modules: string[] = []
  for (const label of ['Morning check', 'Evening check'].slice(0, options.count ?? 1)) modules.push(await programModule(dsl, label))
  const template = engineTemplate('Chased follow-up', points(modules))
  const trial = await engineTrial(dsl, [template])
  const p = await followingPatient(dsl, fixed, trial, template.name, { signedIn: options.signedIn })
  await pose(p.team.app, p.patient.trialIdentifier, X)
  return { ...p, id: p.patient.trialIdentifier, modules, program: template.name }
}

/** Moves the clock to each instant in turn and returns, for each, the SMS the patient received since the previous one. */
async function smsAt(fixed: Fixed, g: Chased, instants: string[], from = T0): Promise<SentMessage[][]> {
  const received: SentMessage[][] = []
  let previous = from
  for (const instant of instants) {
    await fixed.clock.set(instant)
    received.push(await messagesBetween(fixed, g.phone!.e164, previous, instant))
    previous = instant
  }
  return received
}

const counts = (received: SentMessage[][]) => received.map((r) => r.length)

const chainOf3And5 = ([m]: string[]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(10), reminders: chain(days(3), days(2), 2) })] }]

test('T088 AC1 A reminder chain fires from the opening', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await chased(dsl, fixed, chainOf3And5)
  const read = await smsAt(fixed, g, [0, 1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => at(n)))
  expect(counts(read), 'none at the opening, one three days after it, another five days after it, no third one (days 0 to 9)').toEqual([0, 0, 0, 1, 0, 1, 0, 0, 0, 0])
})

test('T088 AC1 A reminder chain fires from the opening (not listed before the first notification)', async ({ dsl, fixed }) => {
  retiredBy('T101')
  judgedFrom('T092')
  test.setTimeout(180_000)
  const g = await chased(dsl, fixed, chainOf3And5, { signedIn: true })
  for (const n of [0, 2]) {
    const listed = await journalAt(dsl, fixed, g.email!, at(n))
    expect(countOf(listed, g.modules[0]), `day ${n}: the capture stays PENDING, not listed in the Journal, read ${JSON.stringify(listed)}`).toBe(0)
  }
  const listed = await journalAt(dsl, fixed, g.email!, at(3))
  expect(countOf(listed, g.modules[0]), `the notification of three days after the opening made it SENT: listed, read ${JSON.stringify(listed)}`).toBe(1)
})

test('T088 AC2 An answer stops the chain', async ({ dsl, fixed }) => {
  judgedFrom('T095')
  test.setTimeout(180_000)
  const g = await chased(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(6), reminders: chain(days(1), days(1), 4) })] }], { signedIn: true })
  expect(counts(await smsAt(fixed, g, [at(1)])), 'precondition: the first notification left').toEqual([1])
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(await patient.answerQuestionnaire(g.modules[0]), 'the patient answers: the capture is RECEIVED').toBeNull()
  expect(counts(await smsAt(fixed, g, [at(2), at(3), at(4), at(5)], at(1))), 'no further reminder leaves').toEqual([0, 0, 0, 0])
})

test('T088 AC3 A reminder never crosses the closing', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  // a control point 5 days before the infusion, whose window closes on the infusion itself, chased every day from the day after its opening
  const g = await chased(dsl, fixed, ([m]) => [{ offset: -5, requests: [engineRequest(m, { close: { kind: 'anchor event' }, reminders: chain(days(1), days(1), null) })] }])
  expect(counts(await smsAt(fixed, g, [at(-5), at(-4)])), 'precondition: the first notification leaves the day after the opening').toEqual([0, 1])
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  expect(await app.requestEventRescheduling(g.id, eventRef(X), { day: plusDays(X, -2) }), 'the infusion moves nearer, to day -2').toBeNull()
  const read = await smsAt(fixed, g, [at(-3), at(-2), at(-1), at(0), at(1)], at(-4))
  expect(counts(read).slice(2), 'past the new closing (day -2), the remaining reminders are truncated: none leaves on days -1, 0 and 1').toEqual([0, 0, 0])
})

test('T088 AC4 An impossible chain is refused at provisioning', async ({ dsl }) => {
  const module = await programModule(dsl)
  const refused: [string, Reminders][] = [
    ['a chain that does not fit between its opening and its closing', chain(days(3), null, 1)],
    ['a count above one without an interval', chain(days(1), null, 2)],
    ['no count and no interval', chain(days(1), null, null)],
  ]
  for (const [what, reminders] of refused) {
    const template = engineTemplate('Impossible chain', [{ offset: 0, requests: [engineRequest(module, { close: closeAfter(2), reminders })] }])
    const refusal = await dsl.developer.provisionProgramTemplate(template)
    expect(refusal, `${what} is refused`).toBeTruthy()
    const step = template.scenarios[0].steps[0]
    const controlPoint = step.kind === 'explicit' ? step.controlPoints[0].id : ''
    // the Module may be named by its name or by its technical identifier, written in any case and joined in any way
    const named = (text: string | null, name: string) => !!name && fold(text ?? '').replace(/[^\p{L}\p{N}]/gu, '').includes(fold(name).replace(/[^\p{L}\p{N}]/gu, ''))
    const technicalIdentifier = (await dsl.developer.module(module))?.technicalIdentifier ?? ''
    // its key was given apart from its name and identifier (same label, another suffix): the label without the run's suffix names it too
    const label = module.split(' ').slice(0, -1).join(' ')
    expect(named(refusal, module) || named(refusal, technicalIdentifier) || named(refusal, label) || named(refusal, controlPoint), `${what}: the error names the request (its Module or its control point), read "${refusal}"`).toBe(true)
    expect(await dsl.developer.programTemplate(template.name), `${what}: no Program Template is added`).toBeNull()
  }
  const fits = engineTemplate('Possible chain', [{ offset: 0, requests: [engineRequest(module, { close: closeAfter(2), reminders: chain(days(1), null, 1) })] }])
  expect(await dsl.developer.provisionProgramTemplate(fits), 'a single reminder that fits in the window, with no interval, is accepted').toBeNull()
})

test('T088 AC5 Reminders are per request, not per control point', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const g = await chased(
    dsl,
    fixed,
    ([a, b]) => [
      {
        offset: 0,
        requests: [
          engineRequest(a, { close: closeAfter(7), reminders: chain(days(1), days(2), 2) }),
          engineRequest(b, { close: closeAfter(7), reminders: chain(days(2), days(2), 2) }),
        ],
      },
    ],
    { count: 2 },
  )
  const read = await smsAt(fixed, g, [0, 1, 2, 3, 4, 5].map((n) => at(n)))
  expect(counts(read), 'each request is chased on its own schedule: days 1 and 3 for one, days 2 and 4 for the other').toEqual([0, 1, 1, 1, 1, 0])
})

test('T088 AC6 Without a count, the chain runs until the closing', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const g = await chased(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(7), reminders: chain(days(2), days(2), null) })] }])
  const read = await smsAt(fixed, g, [0, 1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => at(n)))
  expect(counts(read), 'a notification leaves two, four and six days after the opening, none at or after the closing (days 0 to 9)').toEqual([0, 0, 1, 0, 1, 0, 1, 0, 0, 0])
})

test('T088 AC7 Durations accept hours, days, weeks and months', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await chased(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(1), reminders: chain(hours(4), hours(4), 2) })] }])
  const read = await smsAt(fixed, g, [at(0, '10:05'), at(0, '14:05'), at(0, '18:05'), at(1, '10:05'), at(2, '10:05')])
  expect(counts(read), 'a notification leaves at 14:00 and another at 18:00, and no other').toEqual([0, 1, 1, 0, 0])

  for (const [what, reminders, close] of [
    ['weeks', chain({ value: 1, unit: 'weeks' }, { value: 1, unit: 'weeks' }, 2), 30],
    ['months', chain({ value: 1, unit: 'months' }, { value: 1, unit: 'months' }, 2), 90],
  ] as const) {
    const template = engineTemplate(`Chain in ${what}`, [{ offset: 0, requests: [engineRequest(g.modules[0], { close: closeAfter(close), reminders })] }])
    expect(await dsl.developer.provisionProgramTemplate(template), `a declaration in ${what} is accepted`).toBeNull()
  }
})

test('T088 AC8 The first notification announces the questionnaire, the following ones remind', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await chased(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(5), reminders: chain(days(1), days(1), 3) })] }])
  const [first, second, third] = (await smsAt(fixed, g, [at(1), at(2), at(3)])).map((r) => {
    expect(r.length, `one notification at each step, read ${JSON.stringify(r)}`).toBe(1)
    return r[0]
  })
  expect(withoutLinks(first.body) !== withoutLinks(second.body), `the first (new questionnaire) and the following (reminder) messages differ, read "${first.body}" / "${second.body}"`).toBe(true)
  expect(withoutLinks(third.body), 'every following notification carries the reminder message').toBe(withoutLinks(second.body))
  for (const message of [second, third]) expect(fixed.outbox.linkIn(message), `the reminder carries the link to the Journal, read "${message.body}"`).toBeTruthy()
  for (const message of [first, second]) {
    const named = [g.modules[0], g.program, g.trial, g.team.organizations[0], 'infusion'].filter((word) => fold(message.body).includes(fold(word)))
    expect(named, `the message names no questionnaire, condition, treatment, program or care team, read "${message.body}"`).toEqual([])
  }
})

test('T088 AC9 Reminders falling at the same instant are sent once', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const g = await chased(
    dsl,
    fixed,
    ([a, b]) => [
      {
        offset: 0,
        requests: [
          engineRequest(a, { close: closeAfter(7), reminders: chain(days(1), days(2), 3) }),
          engineRequest(b, { close: closeAfter(7), reminders: chain(days(2), days(1), 4) }),
        ],
      },
    ],
    { count: 2 },
  )
  // one: days 1, 3, 5; the other: days 2, 3, 4, 5 - their reminders fall together on days 3 and 5
  const read = await smsAt(fixed, g, [1, 2, 3, 4, 5, 6].map((n) => at(n)))
  expect(counts(read), 'a single notification on days 3 and 5, and each chain carries on (day 4)').toEqual([1, 1, 1, 1, 1, 0])
})

test('T088 AC10 A new questionnaire takes precedence over a reminder', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const g = await chased(
    dsl,
    fixed,
    ([a, b]) => [
      { offset: 0, requests: [engineRequest(a, { close: closeAfter(6), reminders: chain(days(1), days(1), 3) })] },
      { offset: 2, requests: [engineRequest(b)] },
    ],
    { count: 2 },
  )
  // the first chain: day 1 (new questionnaire), day 2 (reminder, when the second request opens), day 3 (reminder)
  const [day1, day2, day3, day4] = await smsAt(fixed, g, [1, 2, 3, 4].map((n) => at(n)))
  expect([day1.length, day2.length], 'one notification on day 1, and only one on day 2').toEqual([1, 1])
  expect(withoutLinks(day2[0].body), 'on day 2 the patient receives the new-questionnaire notification only').toBe(withoutLinks(day1[0].body))
  expect(day3.length, 'the reminder chain carries on at its next step (day 3)').toBe(1)
  expect(withoutLinks(day3[0].body) !== withoutLinks(day1[0].body), `day 3 carries the reminder message, read "${day3[0].body}"`).toBe(true)
  expect(day4.length, 'the reminder of day 2 counted as fired: none on day 4').toBe(0)
})

test('T088 AC11 A window without reminder is notified once, at opening', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  const g = await chased(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(3) })] }])
  const read = await smsAt(fixed, g, [0, 1, 2, 3, 4].map((n) => at(n)))
  expect(counts(read), 'the new-questionnaire notification at the opening, and no reminder ever').toEqual([1, 0, 0, 0, 0])
})
