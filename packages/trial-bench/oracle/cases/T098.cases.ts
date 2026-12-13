import type { Dsl, Practitioner } from '../dsl'
import { test, retiredBy, expect, type Fixed } from '../fixed'
import {
  closeAfter,
  countOf,
  type Engine,
  engineFollowing,
  engineRequest,
  expectAgendaStatus,
  journalAt,
  messagesToPatient,
  openEventOn,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
} from './given'

// What is open to the patient is read in the Journal (T092) and in the messages the patient receives. Windows open at 10:00 (Europe/Paris)
// on the control point day; X is the day of the anchoring treatment infusion. Module A is requested on day X (closing three days after),
// Module B two days after it.
const X = '2027-01-11'
const day = (n: number) => plusDays(X, n)
const at = (n: number, time = '10:05') => parisAt(day(n), time)
const T0 = parisAt(day(-3), '08:00')

async function withdrawable(dsl: Dsl, fixed: Fixed): Promise<Engine> {
  await fixed.clock.set(T0)
  const g = await engineFollowing(
    dsl,
    fixed,
    ([a, b]) => [
      { offset: 0, requests: [engineRequest(a, { close: closeAfter(3) })] },
      { offset: 2, requests: [engineRequest(b)] },
    ],
    { count: 2, signedIn: true },
  )
  await pose(g.team.app, g.id, X)
  return g
}

/** The practitioner, on a new device, deletes the infusion of day X from the patient's agenda; expects it deleted. */
async function deleteCure(dsl: Dsl, g: Engine): Promise<Practitioner> {
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openAgenda()
  await openEventOn(app, X)
  await app.startDeletingEvent()
  expect(await app.confirmEventDeletion(), 'the cure is deleted').toBeNull()
  return app
}

test('T098 AC1 Deleting an event withdraws its open questionnaires', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const g = await withdrawable(dsl, fixed)
  const [a] = g.modules
  expect(countOf(await journalAt(dsl, fixed, g.email!, at(0)), a), 'precondition: the questionnaire of day X is open to her').toBe(1)
  await deleteCure(dsl, g)
  const listed = await journalAt(dsl, fixed, g.email!, at(1))
  expect(countOf(listed, a), `it is no longer open to her, although its window is still open, read ${JSON.stringify(listed)}`).toBe(0)
})

test('T098 AC2 A questionnaire of a deleted event never opens', async ({ dsl, fixed }) => {
  test.setTimeout(180_000)
  const g = await withdrawable(dsl, fixed)
  const [, b] = g.modules
  await fixed.clock.set(at(0))
  await deleteCure(dsl, g)
  const listed = await journalAt(dsl, fixed, g.email!, at(2))
  expect(countOf(listed, b), `the questionnaire of day X + 2 never opens to her, read ${JSON.stringify(listed)}`).toBe(0)
  expect(await messagesToPatient(fixed, g, at(0), at(2)), 'and nothing is sent to her for it').toEqual([])
})

test('T098 AC3 An answered event is not deleted, so no answer is withdrawn', async ({ dsl, fixed }) => {
  retiredBy('T102')
  test.setTimeout(180_000)
  // Module A and Module B both requested on day X: she answers A, B stays open to her
  await fixed.clock.set(T0)
  const g = await engineFollowing(dsl, fixed, ([a, b]) => [{ offset: 0, requests: [engineRequest(a, { close: closeAfter(3) }), engineRequest(b, { close: closeAfter(3) })] }], { count: 2, signedIn: true })
  const [a, b] = g.modules
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(a), 'precondition: she answers the questionnaire of Module A').toBeNull()
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openAgenda()
  await openEventOn(app, X)
  await app.startDeletingEvent()
  if (await app.eventDeletion()) await app.confirmEventDeletion()
  expect((await app.deletionRefusal())?.message, 'the deletion is refused').toBeTruthy()
  const listed = await journalAt(dsl, fixed, g.email!, at(1))
  expect([countOf(listed, a), countOf(listed, b)], `her other questionnaire of that cure stays open, the answered one stays answered, read ${JSON.stringify(listed)}`).toEqual([0, 1])
  await expectAgendaStatus(await practitionerOnNewDevice(dsl, g.team.email), g.id, X, 'open', 'the control point keeps its answer and its open questionnaire: it still reads open')
  // not observable: the collected answer itself staying unchanged - first shown by the evaluations (T128-T132)
})
