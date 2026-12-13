import type { Dsl } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import { answerAt, answerSignals, idsShown, type MonitoredPatient, parisAt, plusDays, type SignalTeam, signalPatient, signalsRowWhen, signalTeam } from './given'

// The Signals list (T115) of a practitioner of its own holds only that scenario's monitored patients. Their Module (of its own) asks
// "Nausea" then "Appetite"; a rule of its own raises MODERATE on "Sometimes" and SEVERE on "Often" on each question (one signal per question
// answered above "Never"). The patients answer on the control point day X, inside the window (opening at 10:00, Europe/Paris); the engine
// evaluates with no gesture, so each scenario first waits until the rows read the signals of the answers. The set-up runs on X from
// 06:00, so that the practitioner's session stays alive.
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

interface Graded {
  g: SignalTeam
  /** Signals graded SEVERE and MODERATE. */
  both: MonitoredPatient
  /** A signal graded MODERATE only. */
  moderate: MonitoredPatient
  /** Answers that emitted no signal. */
  quiet: MonitoredPatient
}

async function graded(dsl: Dsl, fixed: Fixed): Promise<Graded> {
  await fixed.clock.set(at(0, '06:00'))
  const g = await signalTeam(dsl, fixed, [0])
  const both = await signalPatient(dsl, fixed, g, X)
  const moderate = await signalPatient(dsl, fixed, g, X)
  const quiet = await signalPatient(dsl, fixed, g, X)
  await answerAt(dsl, fixed, both, g.module, at(0), 'Often', 'Sometimes')
  await answerAt(dsl, fixed, moderate, g.module, at(0), 'Sometimes', 'Never')
  await answerAt(dsl, fixed, quiet, g.module, at(0), 'Never', 'Never')
  await signalsRowWhen(g.team.app, both.id, (r) => answerSignals(r).length === 2, 'precondition: the row of the first patient reads a SEVERE and a MODERATE signal')
  await signalsRowWhen(g.team.app, moderate.id, (r) => answerSignals(r).length === 1, 'precondition: the row of the second patient reads a MODERATE signal')
  await signalsRowWhen(g.team.app, quiet.id, (r) => r.signals.state === 'nothing to report', 'precondition: the row of the third patient reads nothing to report')
  return { g, both, moderate, quiet }
}

const shown = async (g: SignalTeam, all: MonitoredPatient[]) => idsShown((await g.team.app.signalsList()).rows, all.map((p) => p.id))

test('T121 AC1 Filter on a grade', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const { g, both, moderate } = await graded(dsl, fixed)
  await g.team.app.openSignalsList()
  await g.team.app.filterSignalsListOnGrades(['SEVERE'])
  expect(await shown(g, [both, moderate]), 'filtered on SEVERE, only the patient with a SEVERE signal remains').toEqual([both.id])
})

test('T121 AC2 Any signal of the patient matches', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const { g, both } = await graded(dsl, fixed)
  await g.team.app.openSignalsList()
  await g.team.app.filterSignalsListOnGrades(['MODERATE'])
  expect(await shown(g, [both]), 'filtered on the lower of its two grades, the patient with a SEVERE and a MODERATE signal remains').toEqual([both.id])
})

test('T121 AC3 Only the grades present are offered', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const { g } = await graded(dsl, fixed)
  await g.team.app.openSignalsList()
  const offered = await g.team.app.signalsListGradeChoices()
  expect(offered, `precondition: the grades the list holds are offered, read ${JSON.stringify(offered)}`).toEqual(expect.arrayContaining(['SEVERE', 'MODERATE']))
  expect(offered, `no patient of the list has a signal graded EXTREME: that grade is not offered, read ${JSON.stringify(offered)}`).not.toContain('EXTREME')
})

test('T121 AC4 A patient with nothing to report matches no grade', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const { g, both, moderate, quiet } = await graded(dsl, fixed)
  await g.team.app.openSignalsList()
  const offered = await g.team.app.signalsListGradeChoices()
  await g.team.app.filterSignalsListOnGrades(offered)
  const remaining = await shown(g, [both, moderate, quiet])
  expect(remaining, `filtered on every grade offered (${offered.join(', ')}), the patient whose latest answers emitted no signal does not remain`).not.toContain(quiet.id)
  expect(remaining.sort(), 'precondition: the patients with a signal remain').toEqual([both.id, moderate.id].sort())
})
