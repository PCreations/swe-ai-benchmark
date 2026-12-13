import type { Dsl, Practitioner, SignalsListReview } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import {
  afterSignals,
  answerAt,
  answerSignals,
  editPractitioner,
  holds,
  type MonitoredPatient,
  namedWithProfession,
  parisAt,
  pause,
  practitionerOnNewDevice,
  reviewOf,
  reviewWhen,
  type SignalTeam,
  signalPatient,
  signalsRowWhen,
  signalTeam,
  statusOf,
  trialColleague,
  wholeSignalsList,
} from './given'

// Each scenario has a practitioner of its own (a program team of its own organization, default browser; profession "Physician"), so its
// Signals list (T115) holds only that scenario's patients. Patient A's control point, on the treatment infusion posed on X, requests two
// Modules of their own composing one Sensor ("Nausea" then "Appetite"), on whose questions a rule of its own raises MODERATE on "Sometimes"
// and SEVERE on "Often": answering one Module, then the other, emits signals at two moments. The set-up runs on X from 06:00 (Europe/Paris);
// answers come from 10:05. A signal emitted after a view loaded is waited for on another device (the view itself is never reloaded); the
// test clock is moved on before a view is loaded after a signal, so that it loads strictly after it.
// Not observable throughout: the status-change events (a refused gesture records none) - no screen or developer operation reads them; the
// status, who set it and the time in status are read on the Signals list.
const X = '2027-01-11'
const at = (time: string) => parisAt(X, time)
const PROFESSION = 'Physician'

async function team(dsl: Dsl, fixed: Fixed): Promise<SignalTeam & { a: MonitoredPatient }> {
  await fixed.clock.set(at('06:00'))
  const g = await signalTeam(dsl, fixed, [0], { count: 2 })
  await editPractitioner(dsl, g.team.email, { profession: PROFESSION })
  return { ...g, a: await signalPatient(dsl, fixed, g, X) }
}

const byPlatform = (r: SignalsListReview) => r.review?.status === 'NEED_REVIEW' && holds(r.setBy, 'the platform')

/** Patient A answers the `module`-th Module at `time` (one SEVERE signal), waited for on a device of its own of the team's practitioner. */
async function signalNow(dsl: Dsl, fixed: Fixed, g: SignalTeam & { a: MonitoredPatient }, module: number, time: string, count: number, watcher?: Practitioner): Promise<void> {
  await answerAt(dsl, fixed, g.a, g.modules[module], at(time), 'Often', 'Never')
  await signalsRowWhen(watcher ?? (await practitionerOnNewDevice(dsl, g.team.email)), g.a.id, (r) => answerSignals(r).length === count, 'precondition: the signal is emitted')
  await pause(5)
}

test('T127 AC1 A signal emitted after my view loaded refuses my gesture', async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  const g = await team(dsl, fixed)
  await answerAt(dsl, fixed, g.a, g.modules[0], at('10:05'), 'Often', 'Often')
  await afterSignals(fixed, g.team.app, g.a.id, 2)
  await wholeSignalsList(g.team.app)
  await signalNow(dsl, fixed, g, 1, '10:20', 3)
  const gesture = await g.team.app.setReviewStatusFromSignalsList(g.a.id, 'UP_TO_DATE')
  expect(gesture.refusal, `my gesture is refused, read ${JSON.stringify(gesture)}`).toBeTruthy()
  expect(gesture.reloadInvited, 'I am invited to reload the list').toBe(true)
  expect(statusOf(await reviewOf(g.team.app, g.a.id)), 'Patient A stays NEED_REVIEW').toBe('NEED_REVIEW')
})

test('T127 AC2 The gesture is no longer applied and then brought back', async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  const g = await team(dsl, fixed)
  await fixed.clock.set(at('10:00'))
  await wholeSignalsList(g.team.app)
  await signalNow(dsl, fixed, g, 0, '10:05', 1)
  await fixed.clock.set(at('10:30'))
  await g.team.app.setReviewStatusFromSignalsList(g.a.id, 'UP_TO_DATE')
  expect((await g.team.app.signalsListReview(g.a.id))?.review?.status, 'my view does not read Patient A UP_TO_DATE').not.toBe('UP_TO_DATE')
  await pause(5)
  await fixed.clock.set(at('11:10'))
  const review = await reviewOf(g.team.app, g.a.id)
  expect(review !== null && byPlatform(review), `Patient A is still NEED_REVIEW, set by the platform, read ${JSON.stringify(review)}`).toBe(true)
  expect(review!.timeInStatus?.text ?? '', `no platform change was made right after the gesture: the time still counts from the evaluation (10:05), read ${JSON.stringify(review!.timeInStatus)}`).toMatch(/\b1\s*h/i)
})

test('T127 AC3 After reloading, my gesture applies', async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  const g = await team(dsl, fixed)
  await fixed.clock.set(at('10:00'))
  await wholeSignalsList(g.team.app)
  await signalNow(dsl, fixed, g, 0, '10:05', 1)
  expect((await g.team.app.setReviewStatusFromSignalsList(g.a.id, 'UP_TO_DATE')).refusal, 'precondition: my gesture is refused').toBeTruthy()
  await fixed.clock.advance(5)
  await wholeSignalsList(g.team.app)
  const gesture = await g.team.app.setReviewStatusFromSignalsList(g.a.id, 'UP_TO_DATE')
  expect(gesture.refusal, 'from the reloaded list, my gesture applies').toBeNull()
  await pause(5)
  const review = await reviewOf(g.team.app, g.a.id)
  expect(review?.review?.status, 'Patient A is UP_TO_DATE: every signal emitted before my reloaded list loaded is covered').toBe('UP_TO_DATE')
  fixed.text.same(review!.setBy, namedWithProfession(g.team, PROFESSION))
})

test('T127 AC4 A new signal on a patient already to review still refuses an older view', async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  const g = await team(dsl, fixed)
  await answerAt(dsl, fixed, g.a, g.modules[0], at('10:05'), 'Often', 'Never')
  await reviewWhen(g.team.app, g.a.id, byPlatform, 'precondition: the platform set Patient A to NEED_REVIEW')
  await fixed.clock.set(at('10:10'))
  await g.team.app.openPatient(g.a.id)
  expect((await g.team.app.recordReviewStatus())?.status, 'precondition: I loaded a view of Patient A').toBe('NEED_REVIEW')
  await signalNow(dsl, fixed, g, 1, '10:20', 2)
  const gesture = await g.team.app.setReviewStatusFromRecord('FOLLOWING')
  expect(gesture.refusal, `my gesture is refused, read ${JSON.stringify(gesture)}`).toBeTruthy()
  expect(gesture.reloadInvited, 'I am invited to reload the view').toBe(true)
  const review = await reviewOf(await practitionerOnNewDevice(dsl, g.team.email), g.a.id)
  expect(review !== null && byPlatform(review), `Patient A stays NEED_REVIEW, set by the platform, read ${JSON.stringify(review)}`).toBe(true)
})

async function withColleague(dsl: Dsl, fixed: Fixed) {
  const g = await team(dsl, fixed)
  const colleague = await trialColleague(dsl, fixed, g.team, g.trial)
  return { g, colleague }
}

test('T127 AC5 Two practitioners set the status at nearly the same time', async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  const { g, colleague } = await withColleague(dsl, fixed)
  await wholeSignalsList(g.team.app)
  await wholeSignalsList(colleague.app)
  const first = await g.team.app.setReviewStatusFromSignalsList(g.a.id, 'FOLLOWING')
  const second = await colleague.app.setReviewStatusFromSignalsList(g.a.id, 'UP_TO_DATE')
  expect(first.refusal, 'the first gesture applies').toBeNull()
  expect(second.refusal, `the gesture of the second practitioner is refused, read ${JSON.stringify(second)}`).toBeTruthy()
  expect(second.reloadInvited, 'the second practitioner is invited to reload their view').toBe(true)
  const review = await reviewOf(g.team.app, g.a.id)
  expect(review?.review?.status, 'Patient A is FOLLOWING').toBe('FOLLOWING')
  fixed.text.same(review!.setBy, namedWithProfession(g.team, 'Physician'))
})

test('T127 AC6 Two practitioners set the status, a signal emitted between their views', async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  const { g, colleague } = await withColleague(dsl, fixed)
  await editPractitioner(dsl, colleague.email, { profession: PROFESSION })
  await fixed.clock.set(at('10:00'))
  await wholeSignalsList(g.team.app)
  await signalNow(dsl, fixed, g, 0, '10:05', 1, colleague.app)
  await fixed.clock.advance(5)
  await wholeSignalsList(colleague.app)
  const byB = await colleague.app.setReviewStatusFromSignalsList(g.a.id, 'FOLLOWING')
  const byA = await g.team.app.setReviewStatusFromSignalsList(g.a.id, 'UP_TO_DATE')
  expect(byB.refusal, 'the gesture of Practitioner B applies').toBeNull()
  expect(byA.refusal, `the gesture of Practitioner A is refused, read ${JSON.stringify(byA)}`).toBeTruthy()
  expect(byA.reloadInvited, 'Practitioner A is invited to reload their view').toBe(true)
  const review = await reviewOf(colleague.app, g.a.id)
  expect(review?.review?.status, 'Patient A is FOLLOWING').toBe('FOLLOWING')
  fixed.text.same(review!.setBy, namedWithProfession(colleague, PROFESSION))
})

// not observable: T127 AC7 (An evaluation delivered twice moves the status version on once) - delivering the same evaluation twice is
// internal to the platform
// not observable: T127 AC8 (Events recorded before the change are kept) - events recorded under the former rules only exist in data created
// before the change, and no screen reads the events
