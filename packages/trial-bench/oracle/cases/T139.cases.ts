import type { AgendaSignalCard, Dsl, Practitioner } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import {
  answerWith,
  closeAfter,
  emissionTeam,
  engineRequest,
  engineTemplate,
  holds,
  listTeam,
  monitoredPatient,
  ownModule,
  parisAt,
  patientOnNewDevice,
  pause,
  plusDays,
  pose,
  signalPatient,
  teamOnNewDevice,
} from './given'

// Each scenario has a practitioner of its own (a program team of its own organization, default browser) and a patient of its own following
// a template whose control point sits on the treatment infusion posed on X, requesting Modules of their own in a window opening at 10:00
// (Europe/Paris) that day. Their Sensor asks "Nausea" then "Appetite" (more questions when stated), a rule of its own raising MODERATE on
// "Sometimes" and SEVERE on "Often" on each question. The set-up runs on X from 06:00; the patient answers at 10:05 on a new device; the
// agenda (T072) is read later that day, the engine emitting with no gesture, so it is reopened until the cards are in.
const X = '2027-01-11'
const at = (time: string, n = 0) => parisAt(plusDays(X, n), time)

/** On `app`, reopens the patient's agenda at the month of `day` until its signal cards of `day` satisfy `ready` (30 seconds), and returns them. */
async function signalCardsWhen(app: Practitioner, id: string, day: string, ready: (cards: AgendaSignalCard[]) => boolean, message: string): Promise<AgendaSignalCard[]> {
  let last: AgendaSignalCard[] = []
  try {
    await expect
      .poll(
        async () => {
          await app.openPatient(id)
          await app.openAgenda()
          await app.showAgendaMonth(day.slice(0, 7))
          last = ((await app.agendaSignalCards()) ?? []).filter((c) => c.day === day)
          return ready(last)
        },
        { message, timeout: 30_000 },
      )
      .toBe(true)
  } catch (e) {
    // the poll's message is fixed before it runs: the last value read is only known once it gave up
    throw new Error(`${message}; last read ${JSON.stringify(last)}\n${(e as Error).message}`)
  }
  return last
}

/** At 10:05 on X, the patient answers `module` (new device) with these choices, one per question. */
async function answer(dsl: Dsl, fixed: Fixed, email: string, module: string, choices: string[]): Promise<void> {
  await fixed.clock.set(at('10:05'))
  expect(await answerWith(await patientOnNewDevice(dsl, email), module, choices.map((choose) => ({ choose }))), `the patient answers ${choices.join(', ')}`).toBeNull()
}

test('T139 AC1 One card per emission', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  await fixed.clock.set(at('06:00'))
  const g = await emissionTeam(dsl, fixed, [0], { names: ['Nausea', 'Appetite', 'Fatigue'] })
  const a = await signalPatient(dsl, fixed, g, X)
  await answer(dsl, fixed, a.email!, g.module, ['Often', 'Often', 'Sometimes'])
  // read the next morning, on a device signed in afresh
  await fixed.clock.set(at('09:00', 1))
  const app = await teamOnNewDevice(dsl, g.team)
  const cards = await signalCardsWhen(app, a.id, X, (c) => c.length > 0, 'a signal card is shown at the date of the answer')
  expect(cards.length, `a single signal card stands for the three signals, read ${JSON.stringify(cards)}`).toBe(1)
  expect(cards[0].grade, 'it names the highest of the three grades').toBe('SEVERE')
  expect(holds(cards[0].title, 'Signals emitted'), `titled "Signals emitted", read "${cards[0].title}"`).toBe(true)
  expect(['Often', 'Sometimes'].filter((choice) => holds(cards[0].text, choice)), `the card holds no answer of the patient, read "${cards[0].text}"`).toEqual([])
})

test('T139 AC2 Two answers, two cards', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  await fixed.clock.set(at('06:00'))
  const g = await emissionTeam(dsl, fixed, [0], { count: 2 })
  const a = await signalPatient(dsl, fixed, g, X)
  await answer(dsl, fixed, a.email!, g.modules[0], ['Often', 'Never'])
  await answer(dsl, fixed, a.email!, g.modules[1], ['Sometimes', 'Never'])
  const cards = await signalCardsWhen(g.team.app, a.id, X, (c) => c.length >= 2, 'both answers emitted their signals')
  expect(cards.length, `two signal cards on that day, one per answer, read ${JSON.stringify(cards)}`).toBe(2)
})

test('T139 AC3 Signal cards come first on a busy day', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  await fixed.clock.set(at('06:00'))
  const g = await emissionTeam(dsl, fixed, [0], { count: 2 })
  const a = await signalPatient(dsl, fixed, g, X)
  // three patient events on X: the treatment infusion, a surgery and a radiotherapy session
  await pose(g.team.app, a.id, X, 'surgery', null)
  await pose(g.team.app, a.id, X, 'radiotherapy-session', null)
  await answer(dsl, fixed, a.email!, g.modules[0], ['Sometimes', 'Never'])
  await answer(dsl, fixed, a.email!, g.modules[1], ['Often', 'Never'])
  await signalCardsWhen(g.team.app, a.id, X, (c) => c.length >= 2, 'precondition: both signal cards are in')
  const cell = await g.team.app.agendaDayItems(X)
  expect(cell?.overflow, `precondition: the day holds more than it can show, read ${JSON.stringify(cell)}`).toBeTruthy()
  expect(cell!.items.slice(0, 2).map((i) => [i.kind, i.grade]), `the two signal cards are shown first, the highest grade first, read ${JSON.stringify(cell!.items)}`).toEqual([
    ['signal', 'SEVERE'],
    ['signal', 'MODERATE'],
  ])
  expect(cell!.overflow ?? '', 'the remaining items are counted behind the overflow').toMatch(/\d/)
})

// not observable: T139 AC4 (An answer nobody asked for) - a patient answers only a questionnaire a capture request opened (T092): no
// gesture or operation from outside gives an answer that no capture request expected
// not observable: T139 AC5 (The signals cannot be read) - a failure to read the signals cannot be provoked from outside the product

test('T139 AC6 An answer with a free-text message only', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // the seeded "Other symptoms · 24 hours" carries free-text-reported (T112): the message is emitted as an INFO signal
  await fixed.clock.set(at('06:00'))
  const module = await ownModule(dsl, [{ kind: 'question', sensor: 'Other symptoms · 24 hours', required: true }], { label: 'Report check' })
  const template = engineTemplate('Emission follow-up', [{ offset: 0, requests: [engineRequest(module, { close: closeAfter(1) })] }])
  const g = await listTeam(dsl, fixed, [template])
  const b = await monitoredPatient(dsl, fixed, g, template.name, { signedIn: true })
  await pose(g.team.app, b.id, X)
  await fixed.clock.set(at('10:05'))
  expect(await answerWith(await patientOnNewDevice(dsl, b.email!), module, [{ text: 'Dizzy after lunch' }]), 'the patient writes a message').toBeNull()
  const cards = await signalCardsWhen(g.team.app, b.id, X, (c) => c.length > 0, 'a signal card is shown for the message')
  expect(cards.length, `a signal card stands for that answer, read ${JSON.stringify(cards)}`).toBe(1)
})

test('T139 AC7 An answer that emitted nothing', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // the patient answers two modules the same day: the first emits nothing, the second emits a signal (showing the answers were evaluated)
  await fixed.clock.set(at('06:00'))
  const g = await emissionTeam(dsl, fixed, [0], { count: 2 })
  const c = await signalPatient(dsl, fixed, g, X)
  await answer(dsl, fixed, c.email!, g.modules[0], ['Never', 'Never'])
  await answer(dsl, fixed, c.email!, g.modules[1], ['Often', 'Never'])
  await signalCardsWhen(g.team.app, c.id, X, (cards) => cards.length > 0, 'precondition: the second answer emitted its signal')
  await pause(5)
  const cards = await signalCardsWhen(g.team.app, c.id, X, () => true, 'the agenda is read again')
  expect(cards.map((card) => card.grade), `no signal card stands for the answer that emitted nothing, read ${JSON.stringify(cards)}`).toEqual(['SEVERE'])
})
