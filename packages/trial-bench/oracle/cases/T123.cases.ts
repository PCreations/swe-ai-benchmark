import type { Dsl, SignalsListReview } from '../dsl'
import { test, expect, retiredBy, judgedFrom, type Fixed } from '../fixed'
import {
  afterSignals,
  answerAt,
  answerSignals,
  answerWith,
  closeAfter,
  engineRequest,
  engineTemplate,
  holds,
  listTeam,
  monitoredPatient,
  ownModule,
  parisAt,
  pause,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  reviewOf,
  reviewWhen,
  setFromList,
  type SignalTeam,
  signalPatient,
  signalsRowWhen,
  signalTeam,
  statusOf,
  midMinute,
  wholeSignalsList,
} from './given'

// Each scenario has a practitioner of its own (a program team of its own organization, default browser), so its Signals list (T115) holds
// only that scenario's patients. Their control point, on the treatment infusion posed on X, requests two Modules of their own composing one
// Sensor of its own ("Nausea" then "Appetite"), on whose questions a rule of its own raises MODERATE on "Sometimes" and SEVERE on "Often".
// The set-up runs on X from 06:00 (Europe/Paris); the windows open at 10:00 and the patient answers later that day, so the practitioner's
// session stays alive. The platform follows the signals shortly after, with no gesture: the status is read on the list reopened until it
// reads as expected; a status that must stay is read after a pause.
// Not observable throughout: the status-change event itself (moment, patient, before, after, evaluation and signals) - no screen or
// developer operation of T123 to T140 reads the recorded events. Who set the status and the time in status are read from T124 on.
const X = '2027-01-11'
const at = (time: string) => parisAt(X, time)
const NEW_SIGNAL = 'New signal detected'

async function team(dsl: Dsl, fixed: Fixed): Promise<SignalTeam> {
  await fixed.clock.set(at('06:00'))
  return signalTeam(dsl, fixed, [0], { count: 2 })
}

const byPlatform = (r: SignalsListReview) => r.review?.status === 'NEED_REVIEW' && holds(r.review.onDemand, NEW_SIGNAL)

test('T123 AC1 A new signal sets an up-to-date patient to review', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, X)
  expect(statusOf(await reviewOf(g.team.app, a.id)), 'precondition: Patient A is UP_TO_DATE').toBe('UP_TO_DATE')
  await answerAt(dsl, fixed, a, g.modules[0], at('10:05'), 'Often', 'Never')
  await reviewWhen(g.team.app, a.id, byPlatform, 'Patient A is NEED_REVIEW, set by the platform on a new signal')
})

test('T123 AC1 A new signal sets an up-to-date patient to review (set by the platform, timed from the evaluation)', async ({ dsl, fixed }) => {
  judgedFrom('T124')
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, X)
  await answerAt(dsl, fixed, a, g.modules[0], at('10:05'), 'Often', 'Never')
  await reviewWhen(g.team.app, a.id, byPlatform, 'precondition: Patient A is NEED_REVIEW, set by the platform')
  await fixed.clock.set(midMinute(at('10:45')))
  const review = await reviewWhen(g.team.app, a.id, (r) => r.timeInStatus !== null, 'the time in status is shown')
  fixed.text.same(review.setBy, 'the platform')
  expect(review.timeInStatus!.text, `its time in status counts from the evaluation: forty minutes, read ${JSON.stringify(review.timeInStatus)}`).toMatch(/\b40\s*min/i)
})

test('T123 AC2 A new signal sets a followed patient to review', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const b = await signalPatient(dsl, fixed, g, X)
  await setFromList(g.team.app, b.id, 'FOLLOWING')
  await fixed.clock.set(at('10:00'))
  await answerAt(dsl, fixed, b, g.modules[0], at('10:05'), 'Often', 'Never')
  await reviewWhen(g.team.app, b.id, byPlatform, 'Patient B is NEED_REVIEW, set by the platform')
})

test('T123 AC3 A new signal on a patient already to review by the platform', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, X)
  await answerAt(dsl, fixed, a, g.modules[0], at('10:05'), 'Often', 'Never')
  await reviewWhen(g.team.app, a.id, byPlatform, 'precondition: the platform set Patient A to NEED_REVIEW')
  await answerAt(dsl, fixed, a, g.modules[1], at('11:05'), 'Often', 'Never')
  await signalsRowWhen(g.team.app, a.id, (r) => answerSignals(r).length === 2, 'precondition: the new signal is emitted')
  await pause(5)
  const review = await reviewOf(g.team.app, a.id)
  expect(review !== null && byPlatform(review), `Patient A stays NEED_REVIEW, set by the platform, read ${JSON.stringify(review)}`).toBe(true)
})

test('T123 AC3 A new signal on a patient already to review by the platform (timed from the earlier change)', async ({ dsl, fixed }) => {
  judgedFrom('T124')
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, X)
  await answerAt(dsl, fixed, a, g.modules[0], at('10:05'), 'Often', 'Never')
  await reviewWhen(g.team.app, a.id, byPlatform, 'precondition: the platform set Patient A to NEED_REVIEW')
  await answerAt(dsl, fixed, a, g.modules[1], at('11:05'), 'Often', 'Never')
  await signalsRowWhen(g.team.app, a.id, (r) => answerSignals(r).length === 2, 'precondition: the new signal is emitted')
  await pause(5)
  await fixed.clock.set(at('11:45'))
  const review = await reviewOf(g.team.app, a.id)
  expect(review?.timeInStatus?.text ?? '', `the time in status still counts from 10:05 (one hour forty), not from the new signal (forty minutes), read ${JSON.stringify(review)}`).toMatch(/\b1\s*h/i)
})

test('T123 AC4 A new signal on a patient set to review by hand', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, X)
  await setFromList(g.team.app, a.id, 'NEED_REVIEW')
  const before = await reviewOf(g.team.app, a.id)
  expect(before !== null && !byPlatform(before), `precondition: Patient A is NEED_REVIEW, set by hand, read ${JSON.stringify(before)}`).toBe(true)
  await answerAt(dsl, fixed, a, g.modules[0], at('10:05'), 'Often', 'Never')
  await reviewWhen(g.team.app, a.id, byPlatform, 'Patient A stays NEED_REVIEW, now set by the platform')
})

test('T123 AC4 A new signal on a patient set to review by hand (now set by the platform, timed from the evaluation)', async ({ dsl, fixed }) => {
  judgedFrom('T124')
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, X)
  await setFromList(g.team.app, a.id, 'NEED_REVIEW')
  await answerAt(dsl, fixed, a, g.modules[0], at('10:05'), 'Often', 'Never')
  await reviewWhen(g.team.app, a.id, byPlatform, 'precondition: Patient A is set by the platform')
  await fixed.clock.set(midMinute(at('10:45')))
  const review = await reviewOf(g.team.app, a.id)
  fixed.text.same(review?.setBy, 'the platform')
  expect(review?.timeInStatus?.text ?? '', `the time in status counts from the evaluation: forty minutes, read ${JSON.stringify(review)}`).toMatch(/\b40\s*min/i)
})

test('T123 AC5 An evaluation with no signal changes nothing', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, X)
  await answerAt(dsl, fixed, a, g.modules[0], at('10:05'), 'Never', 'Never')
  await signalsRowWhen(g.team.app, a.id, (r) => r.signals.state === 'nothing to report', 'precondition: the evaluation of the answer emitted no signal')
  await pause(5)
  expect(statusOf(await reviewOf(g.team.app, a.id)), 'Patient A stays UP_TO_DATE').toBe('UP_TO_DATE')
})

test('T123 AC6 Any signal brings the patient back, whatever its grade', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // the seeded "Other symptoms · 24 hours" carries free-text-reported (T112): a filled answer raises an INFO signal
  await fixed.clock.set(at('06:00'))
  const module = await ownModule(dsl, [{ kind: 'question', sensor: 'Other symptoms · 24 hours', required: true }], { label: 'Report check' })
  const template = engineTemplate('Review follow-up', [{ offset: 0, requests: [engineRequest(module, { close: closeAfter(1) })] }])
  const g = await listTeam(dsl, fixed, [template])
  const b = await monitoredPatient(dsl, fixed, g, template.name, { signedIn: true })
  await pose(g.team.app, b.id, X)
  expect(statusOf(await reviewOf(g.team.app, b.id)), 'precondition: Patient B is UP_TO_DATE').toBe('UP_TO_DATE')
  await fixed.clock.set(at('10:05'))
  expect(await answerWith(await patientOnNewDevice(dsl, b.email!), module, [{ text: 'Dizzy after lunch' }]), 'Patient B writes a free-text message').toBeNull()
  await reviewWhen(g.team.app, b.id, byPlatform, 'the free-text message brings Patient B to NEED_REVIEW, set by the platform')
})

test('T123 AC7 A covered signal does not bring the patient back', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, X)
  await answerAt(dsl, fixed, a, g.modules[0], at('10:05'), 'Often', 'Never')
  await afterSignals(fixed, g.team.app, a.id, 1)
  await setFromList(g.team.app, a.id, 'UP_TO_DATE')
  await pause(5)
  expect(statusOf(await reviewOf(g.team.app, a.id)), 'with no new signal, Patient A stays UP_TO_DATE').toBe('UP_TO_DATE')
})

// not observable: T123 AC8 (A stored signal always ends up setting its patient to review) - a failure to set the status cannot be provoked
// from outside the product
// not observable: T123 AC9 (An evaluation delivered twice counts once) - delivering the same evaluation twice is internal to the platform
// not observable: T123 AC10 (A late evaluation does not move the time in status back) - delivering an earlier evaluation after a later one
// is internal to the platform

test('T123 AC11 A status the platform set says so', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, X)
  const byHand = await signalPatient(dsl, fixed, g, null)
  await setFromList(g.team.app, byHand.id, 'NEED_REVIEW')
  await answerAt(dsl, fixed, a, g.modules[0], at('10:05'), 'Often', 'Never')
  const platform = await reviewWhen(g.team.app, a.id, (r) => r.review?.status === 'NEED_REVIEW', 'precondition: the platform set Patient A to NEED_REVIEW')
  expect(holds(platform.review!.onDemand, NEW_SIGNAL), `on demand, I am told a new signal was detected, read "${platform.review!.onDemand}"`).toBe(true)
  const hand = await reviewOf(g.team.app, byHand.id)
  expect(hand?.review?.status, 'precondition: the other patient is NEED_REVIEW, set by a practitioner').toBe('NEED_REVIEW')
  expect(holds(hand!.review!.onDemand, NEW_SIGNAL), `a status a practitioner set does not read so: the two are told apart, read "${hand!.review!.onDemand}"`).toBe(false)
})

test("T123 AC12 A signal emitted after a practitioner's gesture brings the patient back", async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, X)
  await answerAt(dsl, fixed, a, g.modules[0], at('10:05'), 'Often', 'Never')
  await afterSignals(fixed, g.team.app, a.id, 1)
  await setFromList(g.team.app, a.id, 'UP_TO_DATE')
  expect(statusOf(await reviewOf(g.team.app, a.id)), 'precondition: a practitioner set Patient A to UP_TO_DATE, covering their signal').toBe('UP_TO_DATE')
  await answerAt(dsl, fixed, a, g.modules[1], at('11:05'), 'Often', 'Never')
  await reviewWhen(g.team.app, a.id, byPlatform, 'Patient A is NEED_REVIEW again, set by the platform')
})

/** The team's practitioner loads its Signals list at 10:00; Patient A then answers, a signal waited for on another device; the clock then reads 10:30. */
async function signalAfterLoad(dsl: Dsl, fixed: Fixed) {
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, X)
  await fixed.clock.set(at('10:00'))
  await wholeSignalsList(g.team.app)
  expect((await g.team.app.signalsListReview(a.id))?.review, 'precondition: the list is loaded, showing Patient A').not.toBeNull()
  await answerAt(dsl, fixed, a, g.modules[0], at('10:05'), 'Often', 'Never')
  await signalsRowWhen(await practitionerOnNewDevice(dsl, g.team.email), a.id, (r) => answerSignals(r).length === 1, 'precondition: the signal is emitted (read on another device)')
  await pause(5)
  await fixed.clock.set(at('10:30'))
  return { g, a }
}

test("T123 AC13 A signal emitted after a practitioner's view loaded brings the patient back right after the gesture", async ({ dsl, fixed }) => {
  retiredBy('T127')
  test.setTimeout(420_000)
  const { g, a } = await signalAfterLoad(dsl, fixed)
  const gesture = await g.team.app.setReviewStatusFromSignalsList(a.id, 'UP_TO_DATE')
  expect(gesture.refusal, 'the gesture applies').toBeNull()
  await reviewWhen(g.team.app, a.id, byPlatform, 'right after the gesture, Patient A is NEED_REVIEW again, set by the platform')
})

test("T123 AC13 A signal emitted after a practitioner's view loaded brings the patient back right after the gesture (timed from that change)", async ({ dsl, fixed }) => {
  retiredBy('T127')
  judgedFrom('T124')
  test.setTimeout(420_000)
  const { g, a } = await signalAfterLoad(dsl, fixed)
  expect((await g.team.app.setReviewStatusFromSignalsList(a.id, 'UP_TO_DATE')).refusal, 'the gesture applies').toBeNull()
  await reviewWhen(g.team.app, a.id, byPlatform, 'precondition: Patient A is NEED_REVIEW again, set by the platform')
  await fixed.clock.set(midMinute(at('11:10')))
  const review = await reviewOf(g.team.app, a.id)
  expect(review?.timeInStatus?.text ?? '', `the time in status counts from the change right after the gesture (forty minutes), not from the evaluation, read ${JSON.stringify(review)}`).toMatch(/\b40\s*min/i)
})
