import { test, expect } from '../fixed'
import { agendaCounts, agendaControlPointsIn, cancelEventOn, engineFollowing, engineRequest, expectAgendaStatus, parisAt, plusDays, pose } from './given'

// The control points are read in the agenda (T090). Windows open at 10:00 in Europe/Paris; X is the day of the anchoring treatment
// infusion, posed while the clock reads three days before it, so every control point is still to come when the cure is cancelled.
const X = '2027-01-11'
const day = (n: number) => plusDays(X, n)

test('T091 AC1 Canceling an event cancels its control points', async ({ dsl, fixed }) => {
  test.setTimeout(150_000)
  await fixed.clock.set(parisAt(day(-3), '08:00'))
  const g = await engineFollowing(dsl, fixed, ([m]) => [
    { offset: 0, requests: [engineRequest(m)] },
    { offset: 3, requests: [engineRequest(m)] },
  ])
  await pose(g.team.app, g.id, X)
  const before = await agendaCounts(g.team.app, g.id, [X.slice(0, 7)], day(3))
  expect(before, 'precondition: the cure anchors one control point on its day and one three days later').toEqual({ [X]: 1, [day(3)]: 1 })
  await cancelEventOn(g.team.app, X)
  expect((await g.team.app.eventDetail())?.cancelled, 'the cure stays identified as cancelled').toBe(true)
  for (const date of [X, day(3)]) await expectAgendaStatus(g.team.app, g.id, date, 'canceled', `the control point of ${date} is marked canceled`)
  const after = await agendaControlPointsIn(g.team.app, g.id, X.slice(0, 7))
  expect(
    after.map((p) => p.day),
    `its control points stay on their days, read ${JSON.stringify(after)}`,
  ).toEqual([X, day(3)])
})

// not observable here: the control points of a deleted event leaving the agenda and an answered control point taking the canceled status -
// deletion arrives with T097 and answers with T095; T097 AC8 and AC9 check them
