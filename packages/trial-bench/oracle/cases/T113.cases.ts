import type { Dsl, EvaluationSignal, Grade, ModuleEvaluationView } from '../dsl'
import { test, expect, judgedFrom, type Fixed } from '../fixed'
import { SEEDED_MODULE_NAMES } from './catalogue'
import {
  answerScoreIs,
  answerWith,
  closeAfter,
  type Engine,
  type EngineControlPoint,
  engineFollowingModules,
  engineRequest,
  fold,
  moduleEvaluationOf,
  namedChoice,
  ownModule,
  ownSignalRule,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  programModule,
  ruleOn,
  scoredSensor,
} from './given'

// A Module's late level is configured through the Module operation of the library (developer operation, T064). The late signal is first
// shown by a module's evaluation (T129: its "Signals raised", a signal reading the module as what raised it, with its grade): the
// behaviour is judged from it. Windows open at 10:00 (Europe/Paris) on the control point day and close two days after it, so that a capture
// left unanswered is late from the day after its control point while its window is still open.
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

/** The module signals of an evaluation (those reading the module as what raised it). */
const moduleSignals = (view: ModuleEvaluationView, module: string): EvaluationSignal[] =>
  view.signals.signals.filter((s) => s.element === 'module' && fold(s.raisedBy).includes(fold(module)))

async function evaluationOf(dsl: Dsl, g: Engine, module: string, ready: (v: ModuleEvaluationView) => boolean, index = 0): Promise<ModuleEvaluationView> {
  return moduleEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, module, ready, index)
}

test('T113 AC1 A late capture raises a late signal on its Module', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const m = await leveledModule(dsl, 'Late check', { late: 'MODERATE' })
  const g = await following(dsl, fixed, [m], ([a]) => [{ offset: 0, requests: [engineRequest(a, { close: closeAfter(2) })] }])
  await fixed.clock.set(at(1))
  const view = await evaluationOf(dsl, g, m, (v) => moduleSignals(v, m).length > 0)
  expect(view.state, `the capture is still available past its control point: late, read ${JSON.stringify(view)}`).toBe('late')
  expect(moduleSignals(view, m).map((s) => s.grade), `the evaluation of that capture holds one late signal on the Module, at the level it configures, read ${JSON.stringify(view.signals)}`).toEqual(['MODERATE'])
  // not observable: the trigger "late" of the evaluation - no screen shows the trigger; the capture as evidence is read from the signal
  // sitting in the evaluation of that capture
})

test('T113 AC2 A Module with no late level raises nothing', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  // both Modules are requested at the same control point; the one configuring a late level shows the announcement was evaluated
  const plain = await leveledModule(dsl, 'Plain check', {})
  const control = await leveledModule(dsl, 'Late check', { late: 'MODERATE' })
  const g = await following(dsl, fixed, [plain, control], (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) }])
  await fixed.clock.set(at(1))
  await evaluationOf(dsl, g, control, (v) => moduleSignals(v, control).length > 0)
  const view = await evaluationOf(dsl, g, plain, (v) => v.state === 'late')
  expect(moduleSignals(view, plain), `the late capture of the Module with no late level raises no signal, read ${JSON.stringify(view.signals)}`).toEqual([])
})

test('T113 AC2 A Module with no late level raises nothing (the seeded Modules)', async ({ dsl }) => {
  for (const name of SEEDED_MODULE_NAMES) {
    const levels = await dsl.developer.moduleSignalLevels(name)
    expect(levels, `the seeded Module ${name} is read back`).not.toBeNull()
    const expected = name === 'Symptom questionnaire A' || name === 'Symptom questionnaire B' ? 'MODERATE' : null
    expect(levels!.late, `${name} carries ${expected ? 'a late level of MODERATE' : 'no late level'}`).toBe(expected)
  }
})

test('T113 AC3 Each late occurrence raises its own signal, once', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  const m = await leveledModule(dsl, 'Late check', { late: 'MODERATE' })
  const g = await following(dsl, fixed, [m], ([a]) => [0, 3].map((offset) => ({ offset, requests: [engineRequest(a, { close: closeAfter(2) })] })))
  await fixed.clock.set(at(1))
  await evaluationOf(dsl, g, m, (v) => moduleSignals(v, m).length > 0)
  await fixed.clock.set(at(4))
  const second = await evaluationOf(dsl, g, m, (v) => moduleSignals(v, m).length > 0)
  const first = await evaluationOf(dsl, g, m, () => true, 1)
  expect(
    [moduleSignals(second, m).map((s) => s.grade), moduleSignals(first, m).map((s) => s.grade)],
    `two signals are raised, one in the evaluation of each occurrence, read ${JSON.stringify([second.signals, first.signals])}`,
  ).toEqual([['MODERATE'], ['MODERATE']])
  // not observable: a second delivery of the same announcement - delivering an announcement again has no gesture or operation from outside
})

test('T113 AC4 The signal stays when the patient answers afterwards', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  // the Module composes a Sensor of its own whose question carries a rule of its own: its signal shows the answer was evaluated
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  await ruleOn(dsl, ownSignalRule('Nausea often', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor, question: 'q1' }])
  const m = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Late check' })
  expect(await dsl.developer.setModuleSignalLevels(m, { late: 'MODERATE' }), 'the Module configures a late level').toBeNull()
  const g = await following(dsl, fixed, [m], ([a]) => [{ offset: 0, requests: [engineRequest(a, { close: closeAfter(2) })] }], true)
  await fixed.clock.set(at(1))
  await evaluationOf(dsl, g, m, (v) => moduleSignals(v, m).length > 0)
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), m, [{ choose: 'Often' }]), 'the patient answers the late capture').toBeNull()
  const view = await evaluationOf(dsl, g, m, (v) => v.signals.signals.some((s) => fold(s.raisedBy).includes('nausea')))
  expect(moduleSignals(view, m).map((s) => s.grade), `the late signal stays, read ${JSON.stringify(view.signals)}`).toEqual(['MODERATE'])
  expect(['satisfied', 'satisfied late'], `the capture is now fulfilled, read ${view.state}`).toContain(view.state)
  // the answer's evaluation is read through the signal its rule raised beside the late one
})

// not observable: T113 AC5 (The published evaluation carries the late signal) - the published evaluation, the signal's identifier and its
// key are internal to the platform; its level and its Module target are judged in AC1
