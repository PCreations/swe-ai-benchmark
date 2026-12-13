import type { Dsl, EvaluationSignal, Grade, ModuleEvaluationView } from '../dsl'
import { test, expect, judgedFrom, type Fixed } from '../fixed'
import { SEEDED_MODULE_NAMES } from './catalogue'
import {
  closeAfter,
  type Engine,
  type EngineControlPoint,
  engineFollowingModules,
  engineRequest,
  fold,
  moduleEvaluationOf,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  programModule,
} from './given'

// A Module's missed (and late) level is configured through the Module operation of the library (developer operation, T064). The missed
// signal is first shown by a module's evaluation (T129: its "Signals raised", a signal reading the module as what raised it, with its
// grade): the behaviour is judged from it. Windows open at 10:00 (Europe/Paris) on the control point day and close one day after it: a
// capture left unanswered has expired two days later.
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

/** A Module of its own (one numeric question) configuring these levels. */
async function leveledModule(dsl: Dsl, label: string, levels: { late?: Grade; missed?: Grade }): Promise<string> {
  const module = await programModule(dsl, label)
  if (levels.late || levels.missed) expect(await dsl.developer.setModuleSignalLevels(module, levels), `${label} configures ${JSON.stringify(levels)}`).toBeNull()
  return module
}

/** A patient (not invited unless `signedIn`) following a template of its own requesting these Modules at these control points, around the infusion posed on X. */
async function following(dsl: Dsl, fixed: Fixed, modules: string[], points: (modules: string[]) => EngineControlPoint[], signedIn = false): Promise<Engine> {
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowingModules(dsl, fixed, modules, points, { signedIn })
  await pose(g.team.app, g.id, X)
  return g
}

/** One control point on X requesting these Modules, each window closing one day after it. */
const together = (ms: string[]): EngineControlPoint[] => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(1) })) }]

const moduleSignals = (view: ModuleEvaluationView, module: string): EvaluationSignal[] =>
  view.signals.signals.filter((s) => s.element === 'module' && fold(s.raisedBy).includes(fold(module)))

async function evaluationOf(dsl: Dsl, g: Engine, module: string, ready: (v: ModuleEvaluationView) => boolean, index = 0): Promise<ModuleEvaluationView> {
  return moduleEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, module, ready, index)
}

test('T114 AC1 An expired capture raises a missed signal on its Module', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const m = await leveledModule(dsl, 'Missed check', { missed: 'SEVERE' })
  const g = await following(dsl, fixed, [m], together)
  await fixed.clock.set(at(2, '08:00'))
  const view = await evaluationOf(dsl, g, m, (v) => moduleSignals(v, m).length > 0)
  expect([view.state, view.expiredOn !== null], `the capture's window closed with no answer: it expired, read ${JSON.stringify(view)}`).toEqual(['missed', true])
  expect(moduleSignals(view, m).map((s) => s.grade), `the evaluation of that capture holds one missed signal on the Module, at the level it configures, read ${JSON.stringify(view.signals)}`).toEqual(['SEVERE'])
  // not observable: the trigger "expired" of the evaluation - no screen shows the trigger; the capture as evidence is read from the signal
  // sitting in the evaluation of that capture
})

test('T114 AC2 A Module with no missed level raises nothing', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  // both Modules are requested at the same control point; the one configuring a missed level shows the expiry was evaluated
  const plain = await leveledModule(dsl, 'Plain check', {})
  const control = await leveledModule(dsl, 'Missed check', { missed: 'SEVERE' })
  const g = await following(dsl, fixed, [plain, control], together)
  await fixed.clock.set(at(2, '08:00'))
  await evaluationOf(dsl, g, control, (v) => moduleSignals(v, control).length > 0)
  const view = await evaluationOf(dsl, g, plain, (v) => v.state === 'missed')
  expect(moduleSignals(view, plain), `the expired capture of the Module with no missed level raises no signal, read ${JSON.stringify(view.signals)}`).toEqual([])
})

test('T114 AC2 A Module with no missed level raises nothing (the seeded Modules)', async ({ dsl }) => {
  for (const name of SEEDED_MODULE_NAMES) {
    const levels = await dsl.developer.moduleSignalLevels(name)
    expect(levels, `the seeded Module ${name} is read back`).not.toBeNull()
    const expected = name === 'Symptom questionnaire A' || name === 'Symptom questionnaire B' ? 'SEVERE' : null
    expect(levels!.missed, `${name} carries ${expected ? 'a missed level of SEVERE' : 'no missed level'}`).toBe(expected)
  }
})

test('T114 AC3 Late then expired raises two signals', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const m = await leveledModule(dsl, 'Overdue check', { late: 'MODERATE', missed: 'SEVERE' })
  const g = await following(dsl, fixed, [m], ([a]) => [{ offset: 0, requests: [engineRequest(a, { close: closeAfter(2) })] }])
  await fixed.clock.set(at(1))
  await evaluationOf(dsl, g, m, (v) => moduleSignals(v, m).length > 0)
  await fixed.clock.set(at(3, '08:00'))
  const view = await evaluationOf(dsl, g, m, (v) => moduleSignals(v, m).length > 1)
  expect(moduleSignals(view, m).map((s) => s.grade).sort(), `two signals are raised, the late one and the missed one, read ${JSON.stringify(view.signals)}`).toEqual(['MODERATE', 'SEVERE'])
})

test('T114 AC4 A capture answered in time raises no missed signal', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const answered = await leveledModule(dsl, 'Missed check', { missed: 'SEVERE' })
  const control = await leveledModule(dsl, 'Forgotten check', { missed: 'SEVERE' })
  const g = await following(dsl, fixed, [answered, control], together, true)
  await fixed.clock.set(at(0))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(answered), 'the patient answers one of the two before it expires').toBeNull()
  await fixed.clock.set(at(2, '08:00'))
  await evaluationOf(dsl, g, control, (v) => moduleSignals(v, control).length > 0)
  const view = await evaluationOf(dsl, g, answered, (v) => v.state === 'satisfied')
  expect(moduleSignals(view, answered), `the capture answered in time raises no missed signal, read ${JSON.stringify(view.signals)}`).toEqual([])
})

test('T114 AC5 Each expired occurrence raises its own signal, once', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  const m = await leveledModule(dsl, 'Missed check', { missed: 'SEVERE' })
  const g = await following(dsl, fixed, [m], ([a]) => [0, 3].map((offset) => ({ offset, requests: [engineRequest(a, { close: closeAfter(1) })] })))
  await fixed.clock.set(at(5, '08:00'))
  const second = await evaluationOf(dsl, g, m, (v) => moduleSignals(v, m).length > 0)
  const first = await evaluationOf(dsl, g, m, (v) => moduleSignals(v, m).length > 0, 1)
  expect(
    [moduleSignals(second, m).map((s) => s.grade), moduleSignals(first, m).map((s) => s.grade)],
    `two signals are raised, one in the evaluation of each occurrence, read ${JSON.stringify([second.signals, first.signals])}`,
  ).toEqual([['SEVERE'], ['SEVERE']])
  // not observable: a second delivery of the same announcement - delivering an announcement again has no gesture or operation from outside
})

// not observable: T114 AC6 (The published evaluation carries the missed signal) - the published evaluation, the signal's identifier and
// its key are internal to the platform; its level and its Module target are judged in AC1
