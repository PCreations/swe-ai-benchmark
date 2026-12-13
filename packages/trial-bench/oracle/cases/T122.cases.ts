import type { Dsl } from '../dsl'
import { test, expect, retiredBy, judgedFrom, aliasEmail, type Fixed } from '../fixed'
import {
  aliasPhone,
  answerAt,
  answerSignals,
  editPractitioner,
  holds,
  monitoredPatient,
  namedWithProfession,
  parisAt,
  pause,
  plusDays,
  practitionerOnNewDevice,
  reviewOf,
  setFromList,
  type SignalTeam,
  signalPatient,
  signalsRowWhen,
  signalTeam,
  statusOf,
  trialColleague,
  wholeSignalsList,
} from './given'

// Each scenario has a practitioner of its own (a program team of its own organization, default browser; profession "Physician"), so its
// Signals list (T115) holds only that scenario's patients. Their Module (of its own) asks "Nausea" then "Appetite"; a rule of its own
// raises MODERATE on "Sometimes" and SEVERE on "Often" on each question. The set-up runs on the control point day X from 06:00
// (Europe/Paris), the window opening at 10:00; answers come at 10:05 and later that day, so the practitioner's session stays alive.
// A status is read on the list or the record reopened, unless the criterion is about the view the gesture was made from.
// Not observable throughout: the status-change event itself (who, when, which patient, before, after, signals covered) - no screen or
// developer operation of T122 to T140 reads the recorded events; who set the current status and since when is read from T124 on, and
// whether a gesture covered a signal shows from T123 on (an uncovered signal brings the patient back to NEED_REVIEW right after it).
const X = '2027-01-11'
const at = (time: string, n = 0) => parisAt(plusDays(X, n), time)
const PROFESSION = 'Physician'

async function team(dsl: Dsl, fixed: Fixed, offsets = [0]): Promise<SignalTeam> {
  await fixed.clock.set(at('06:00'))
  const g = await signalTeam(dsl, fixed, offsets)
  await editPractitioner(dsl, g.team.email, { profession: PROFESSION })
  return g
}

/** Patients of the team following its program, with no capture ever (nothing posed), not invited unless `signedIn`. */
async function quietPatients(dsl: Dsl, fixed: Fixed, g: SignalTeam, count: number, signedIn = false) {
  const out = []
  for (let i = 0; i < count; i += 1) out.push(await signalPatient(dsl, fixed, g, null, { signedIn }))
  return out
}

/**
 * Waits until the row of `id` reads `count` signals of its latest answers, lets the platform's follow-up happen (T123), then moves the
 * test clock 5 minutes on, so that a view loaded next is loaded strictly after the signals were emitted.
 */
async function signalled(fixed: Fixed, g: SignalTeam, id: string, count: number): Promise<void> {
  await signalsRowWhen(g.team.app, id, (r) => answerSignals(r).length === count, `precondition: the row of ${id} reads ${count} signals`)
  await pause(5)
  await fixed.clock.advance(5)
}

test("T122 AC1 See the review status in the Signals list", async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const g = await team(dsl, fixed)
  const [a, b, c] = await quietPatients(dsl, fixed, g, 3)
  await setFromList(g.team.app, a.id, 'NEED_REVIEW')
  await setFromList(g.team.app, b.id, 'FOLLOWING')
  for (const [p, status, label] of [[a, 'NEED_REVIEW', 'To review'], [b, 'FOLLOWING', 'Following'], [c, 'UP_TO_DATE', 'Up to date']] as const) {
    const review = await reviewOf(g.team.app, p.id)
    expect(review?.review?.status, `the row of ${p.id} reads ${status}, read ${JSON.stringify(review)}`).toBe(status)
    fixed.text.same(review!.review!.label, label)
  }
})

test("T122 AC2 See the review status in the patient record", async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const g = await team(dsl, fixed)
  const [a] = await quietPatients(dsl, fixed, g, 1, true)
  await setFromList(g.team.app, a.id, 'FOLLOWING')
  await g.team.app.openPatient(a.id)
  const highlight = await g.team.app.recordBannerHighlight()
  expect(highlight.kind, `the banner shows the review status where the account status stood, read ${JSON.stringify(highlight)}`).toBe('review status')
  expect((await g.team.app.recordReviewStatus())?.status, 'it reads FOLLOWING').toBe('FOLLOWING')
})

test("T122 AC3 The banner shows the account status until the account is active", async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const g = await team(dsl, fixed)
  const [notInvited, pending] = await quietPatients(dsl, fixed, g, 2)
  expect(await g.team.app.invitePatient(pending.id, { email: aliasEmail('pending.patient'), phoneNumber: aliasPhone().national }, ['e-mail']), 'precondition: one patient is invited, the invitation pending').toBeNull()
  for (const [p, state] of [[notInvited, 'not invited'], [pending, 'invitation pending']] as const) {
    await g.team.app.openPatient(p.id)
    const highlight = await g.team.app.recordBannerHighlight()
    expect(highlight.kind, `${state}: the banner shows the account status, read ${JSON.stringify(highlight)}`).toBe('account status')
    expect(await g.team.app.recordReviewStatus(), `${state}: the record shows no review status`).toBeNull()
  }
})

test("T122 AC4 No review status without an active program", async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const g = await team(dsl, fixed)
  const d = await monitoredPatient(dsl, fixed, g, null, { signedIn: true })
  await g.team.app.openPatient(d.id)
  expect(await g.team.app.recordReviewStatus(), 'the record of a patient with no active program shows no review status').toBeNull()
  const highlight = await g.team.app.recordBannerHighlight()
  expect(highlight.kind, `the banner shows nothing where the account status stood, read ${JSON.stringify(highlight)}`).toBe('nothing')
})

test("T122 AC5 A patient never set by anyone is up to date", async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await team(dsl, fixed)
  const [c] = await quietPatients(dsl, fixed, g, 1)
  expect(statusOf(await reviewOf(g.team.app, c.id)), 'a patient nobody set and with no signal is UP_TO_DATE').toBe('UP_TO_DATE')
})

/** A patient (signed in) whose latest answer emitted two SEVERE signals, then set to NEED_REVIEW from the list (already so from T123 on). */
async function twoSignals(dsl: Dsl, fixed: Fixed) {
  const g = await team(dsl, fixed)
  const a = await signalPatient(dsl, fixed, g, X)
  await answerAt(dsl, fixed, a, g.module, at('10:05'), 'Often', 'Often')
  await signalled(fixed, g, a.id, 2)
  await setFromList(g.team.app, a.id, 'NEED_REVIEW')
  expect(statusOf(await reviewOf(g.team.app, a.id)), 'precondition: the patient is NEED_REVIEW').toBe('NEED_REVIEW')
  return { g, a }
}

test("T122 AC6 Set the status from the Signals list", async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const { g, a } = await twoSignals(dsl, fixed)
  await wholeSignalsList(g.team.app)
  const gesture = await g.team.app.setReviewStatusFromSignalsList(a.id, 'FOLLOWING')
  expect(gesture.refusal, 'the gesture applies').toBeNull()
  expect((await g.team.app.signalsListReview(a.id))?.review?.status, 'the row reads FOLLOWING straight away, with no reload').toBe('FOLLOWING')
  expect(statusOf(await reviewOf(g.team.app, a.id)), 'the list reopened reads FOLLOWING').toBe('FOLLOWING')
})

test("T122 AC6 Set the status from the Signals list (named with my profession, the two signals covered)", async ({ dsl, fixed }) => {
  judgedFrom('T124')
  test.setTimeout(420_000)
  const { g, a } = await twoSignals(dsl, fixed)
  await setFromList(g.team.app, a.id, 'FOLLOWING')
  await pause(5)
  const review = await reviewOf(g.team.app, a.id)
  expect(review?.review?.status, `the gesture covered the two signals: no new signal brings the patient back, read ${JSON.stringify(review)}`).toBe('FOLLOWING')
  fixed.text.same(review!.setBy, namedWithProfession(g.team, PROFESSION))
})

test("T122 AC7 Set the status from the patient record", async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const g = await team(dsl, fixed)
  const [a] = await quietPatients(dsl, fixed, g, 1, true)
  await setFromList(g.team.app, a.id, 'FOLLOWING')
  await g.team.app.openPatient(a.id)
  const gesture = await g.team.app.setReviewStatusFromRecord('UP_TO_DATE')
  expect(gesture.refusal, 'the gesture applies').toBeNull()
  expect((await g.team.app.recordReviewStatus())?.status, 'the record reads UP_TO_DATE').toBe('UP_TO_DATE')
  expect(statusOf(await reviewOf(g.team.app, a.id)), 'the Signals list reads UP_TO_DATE').toBe('UP_TO_DATE')
})

test("T122 AC8 Nothing to write, nothing to confirm", async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await team(dsl, fixed)
  const [b] = await quietPatients(dsl, fixed, g, 1)
  await wholeSignalsList(g.team.app)
  const gesture = await g.team.app.setReviewStatusFromSignalsList(b.id, 'FOLLOWING')
  expect([gesture.refusal, gesture.asked], `the status applies without asking to confirm or to write anything, read ${JSON.stringify(gesture)}`).toEqual([null, false])
  expect(statusOf(await reviewOf(g.team.app, b.id)), 'the status applied').toBe('FOLLOWING')
})

test("T122 AC9 Set a patient to review by hand", async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const g = await team(dsl, fixed)
  const [b] = await quietPatients(dsl, fixed, g, 1)
  await setFromList(g.team.app, b.id, 'NEED_REVIEW')
  expect(statusOf(await reviewOf(g.team.app, b.id)), 'Patient B is NEED_REVIEW').toBe('NEED_REVIEW')
  await fixed.clock.set(at('10:00', 3))
  expect(statusOf(await reviewOf(await practitionerOnNewDevice(dsl, g.team.email), b.id)), 'three days later, nobody having set another status, Patient B is still NEED_REVIEW').toBe('NEED_REVIEW')
})

test("T122 AC9 Set a patient to review by hand (set by me, not by the platform)", async ({ dsl, fixed }) => {
  judgedFrom('T124')
  test.setTimeout(360_000)
  const g = await team(dsl, fixed)
  const [b] = await quietPatients(dsl, fixed, g, 1)
  await setFromList(g.team.app, b.id, 'NEED_REVIEW')
  const review = await reviewOf(g.team.app, b.id)
  fixed.text.same(review?.setBy, namedWithProfession(g.team, PROFESSION))
  expect(holds(review?.review?.onDemand, 'New signal detected'), `the status does not read as set by the platform on a new signal, read "${review?.review?.onDemand}"`).toBe(false)
})

test("T122 AC10 Choosing the current status changes nothing", async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await team(dsl, fixed)
  const [b] = await quietPatients(dsl, fixed, g, 1)
  await setFromList(g.team.app, b.id, 'FOLLOWING')
  await wholeSignalsList(g.team.app)
  const gesture = await g.team.app.setReviewStatusFromSignalsList(b.id, 'FOLLOWING')
  expect(gesture.refusal, 'choosing the status already set is not refused').toBeNull()
  expect(statusOf(await reviewOf(g.team.app, b.id)), 'Patient B is still FOLLOWING').toBe('FOLLOWING')
})

test("T122 AC10 Choosing the current status changes nothing (the time in status is not reset)", async ({ dsl, fixed }) => {
  judgedFrom('T124')
  test.setTimeout(360_000)
  const g = await team(dsl, fixed)
  const [b] = await quietPatients(dsl, fixed, g, 1)
  await setFromList(g.team.app, b.id, 'FOLLOWING')
  await fixed.clock.set(at('09:00'))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await setFromList(app, b.id, 'FOLLOWING')
  await fixed.clock.set(at('09:40'))
  const review = await reviewOf(app, b.id)
  expect(review?.timeInStatus?.text ?? '', `the status still counts from 06:00, not from the second choice: about three hours, read ${JSON.stringify(review)}`).toMatch(/\b3\s*h/i)
})

test("T122 AC11 A signal emitted after my view loaded is not covered by my gesture", async ({ dsl, fixed }) => {
  retiredBy('T127')
  test.setTimeout(480_000)
  await fixed.clock.set(at('06:00'))
  const g = await signalTeam(dsl, fixed, [0], { count: 2 })
  await editPractitioner(dsl, g.team.email, { profession: PROFESSION })
  const [first, second] = g.modules
  const a = await signalPatient(dsl, fixed, g, X)
  await answerAt(dsl, fixed, a, first, at('10:05'), 'Often', 'Often')
  await signalled(fixed, g, a.id, 2)
  await wholeSignalsList(g.team.app)
  expect((await g.team.app.signalsListReview(a.id))?.review, 'precondition: my list is loaded, showing Patient A').not.toBeNull()
  await answerAt(dsl, fixed, a, second, at('10:20'), 'Often', 'Never')
  await signalsRowWhen(await practitionerOnNewDevice(dsl, g.team.email), a.id, (r) => answerSignals(r).length === 3, 'precondition: the third signal is emitted (read on another device)')
  const gesture = await g.team.app.setReviewStatusFromSignalsList(a.id, 'UP_TO_DATE')
  expect(gesture.refusal, `my gesture is not refused, read ${JSON.stringify(gesture)}`).toBeNull()
  expect((await g.team.app.signalsListReview(a.id))?.review?.status, 'it applies: the row of my list reads UP_TO_DATE').toBe('UP_TO_DATE')
  // covering the two signals and not the third: the platform bringing Patient A back right after the gesture is T123 AC13
})

test("T122 AC12 A gesture from the record covers the earlier signals too", async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  const g = await team(dsl, fixed, [0, 1])
  const a = await signalPatient(dsl, fixed, g, X)
  await answerAt(dsl, fixed, a, g.module, at('10:05'), 'Often', 'Often')
  await signalled(fixed, g, a.id, 2)
  await answerAt(dsl, fixed, a, g.module, at('10:05', 1), 'Never', 'Never')
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await signalsRowWhen(app, a.id, (r) => r.signals.state === 'nothing to report', 'precondition: the earlier signals are no longer shown in the Signals list')
  await pause(5)
  await fixed.clock.advance(5)
  await app.openPatient(a.id)
  const gesture = await app.setReviewStatusFromRecord('FOLLOWING')
  expect(gesture.refusal, 'the gesture from the record applies').toBeNull()
  await pause(5)
  expect(statusOf(await reviewOf(app, a.id)), 'Patient A stays FOLLOWING: the earlier, uncovered signals were covered by the gesture').toBe('FOLLOWING')
})

/** A team (default browser) and a colleague of the same structure and trial deployment (a browser of its own), Patient A signed in. */
async function twoPractitioners(dsl: Dsl, fixed: Fixed) {
  await fixed.clock.set(at('06:00'))
  const g = await signalTeam(dsl, fixed, [0], { count: 2 })
  const colleague = await trialColleague(dsl, fixed, g.team, g.trial)
  for (const email of [g.team.email, colleague.email]) await editPractitioner(dsl, email, { profession: PROFESSION })
  const a = await signalPatient(dsl, fixed, g, X)
  return { g, colleague, a }
}

test("T122 AC13 Two practitioners set the status at nearly the same time", async ({ dsl, fixed }) => {
  retiredBy('T127')
  test.setTimeout(480_000)
  const { g, colleague, a } = await twoPractitioners(dsl, fixed)
  await wholeSignalsList(g.team.app)
  await wholeSignalsList(colleague.app)
  const first = await g.team.app.setReviewStatusFromSignalsList(a.id, 'FOLLOWING')
  const second = await colleague.app.setReviewStatusFromSignalsList(a.id, 'UP_TO_DATE')
  expect([first.refusal, second.refusal], 'neither gesture is refused').toEqual([null, null])
  expect(statusOf(await reviewOf(g.team.app, a.id)), 'the last change applies: Patient A is UP_TO_DATE').toBe('UP_TO_DATE')
})

test("T122 AC13 Two practitioners set the status at nearly the same time (set by the second practitioner)", async ({ dsl, fixed }) => {
  retiredBy('T127')
  judgedFrom('T124')
  test.setTimeout(480_000)
  const { g, colleague, a } = await twoPractitioners(dsl, fixed)
  await wholeSignalsList(g.team.app)
  await wholeSignalsList(colleague.app)
  expect((await g.team.app.setReviewStatusFromSignalsList(a.id, 'FOLLOWING')).refusal).toBeNull()
  expect((await colleague.app.setReviewStatusFromSignalsList(a.id, 'UP_TO_DATE')).refusal).toBeNull()
  fixed.text.same((await reviewOf(g.team.app, a.id))?.setBy, namedWithProfession(colleague, PROFESSION))
})

test("T122 AC14 Two practitioners set the status, a signal emitted between their views", async ({ dsl, fixed }) => {
  retiredBy('T127')
  test.setTimeout(480_000)
  const { g, colleague, a } = await twoPractitioners(dsl, fixed)
  await answerAt(dsl, fixed, a, g.modules[0], at('10:05'), 'Often', 'Never')
  await signalled(fixed, g, a.id, 1)
  await wholeSignalsList(g.team.app)
  await answerAt(dsl, fixed, a, g.modules[1], at('10:20'), 'Often', 'Never')
  await signalsRowWhen(colleague.app, a.id, (r) => answerSignals(r).length === 2, 'precondition: the signal between the two views is emitted, and Practitioner B loads a view after it')
  await pause(5)
  await fixed.clock.advance(5)
  await wholeSignalsList(colleague.app)
  const byB = await colleague.app.setReviewStatusFromSignalsList(a.id, 'FOLLOWING')
  const byA = await g.team.app.setReviewStatusFromSignalsList(a.id, 'UP_TO_DATE')
  expect([byB.refusal, byA.refusal], 'neither gesture is refused').toEqual([null, null])
  expect((await g.team.app.signalsListReview(a.id))?.review?.status, "the last change applies: Practitioner A's view reads UP_TO_DATE").toBe('UP_TO_DATE')
  // what follows Practitioner A's gesture, made from a view the signal outdated (the platform bringing Patient A back), is T123 AC13
})
