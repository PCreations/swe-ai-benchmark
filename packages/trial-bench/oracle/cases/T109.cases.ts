import type { Dsl, ModuleEvaluationView, ModuleInput, SignalElement } from '../dsl'
import { test, expect, alias, judgedFrom, type Fixed } from '../fixed'
import {
  answerScoreIs,
  answerWith,
  closeAfter,
  collectionStatusIs,
  type Engine,
  engineFollowingModules,
  engineRequest,
  libraryKey,
  moduleEvaluationOf,
  namedChoice,
  ownQuestionnaire,
  ownSensor,
  ownSignalRule,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  ruleOn,
  scoredSensor,
  signalsNaming,
} from './given'

// Rules are associated and dissociated by developer operations (no screen). The signals an element raises are first shown by a module's
// evaluation (T129: its "Signals raised", each reading what raised it): every criterion is judged from it. Each scenario keeps one element
// carrying a rule throughout (a control: its signal shows the engine computed the capture before an absence is read). Question rules read
// "Answer · score · current capture · Is 2" on choices scored Never 0, Sometimes 1, Often 2 (T104); Sensor and Module rules read
// "Collection · status · current capture · Is EXPIRED". Windows open at 10:00 (Europe/Paris) on the control point day and close the day after.
const X = '2027-01-11'
const T0 = parisAt(plusDays(X, -3), '08:00')
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

/** The input of a Module of its own (aliased `label`) composing these Sensors, kept to provision it again later. */
function moduleInput(label: string, sensors: string[]): ModuleInput {
  const key = libraryKey(label)
  return { key, name: alias(label), technicalIdentifier: key, channel: 'pro', blocks: sensors.map((sensor) => ({ kind: 'question' as const, sensor, required: true })) }
}

/** Clock at T0; a patient following a template of its own requesting `modules` at control points on days 0 and 3 (infusion posed on X). */
async function twoOccurrences(dsl: Dsl, fixed: Fixed, modules: string[], signedIn = false): Promise<Engine> {
  await fixed.clock.set(T0)
  const g = await engineFollowingModules(dsl, fixed, modules, (ms) => [0, 3].map((offset) => ({ offset, requests: ms.map((m) => engineRequest(m, { close: closeAfter(1) })) })), { signedIn })
  await pose(g.team.app, g.id, X)
  return g
}

/** The evaluation of the `index`-th entry of `module` (0: the latest), read on a new device once a signal naming `control` is listed. */
async function evaluationWith(dsl: Dsl, g: Engine, module: string, control: string, index = 0): Promise<ModuleEvaluationView> {
  return moduleEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, module, (v) => signalsNaming(v.signals, control).length > 0, index)
}

test('T109 AC1 Dissociate a signal rule from a question', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea'), namedChoice('q2', 'Appetite')])
  const rule = ownSignalRule('Often', 'question', answerScoreIs('2'), 'SEVERE')
  await ruleOn(dsl, rule, [{ kind: 'question', sensor, question: 'q1' }, { kind: 'question', sensor, question: 'q2' }])
  const input = moduleInput('Dissociated check', [sensor])
  expect(await dsl.developer.provisionModule(input)).toBeNull()
  const g = await twoOccurrences(dsl, fixed, [input.name], true)
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), input.name, [{ choose: 'Often' }, { choose: 'Often' }]), 'the patient answers on day 0').toBeNull()
  const before = await evaluationWith(dsl, g, input.name, 'Appetite')
  expect(signalsNaming(before.signals, 'Nausea').length, `precondition: the question raised a signal from the rule, read ${JSON.stringify(before.signals)}`).toBe(1)
  expect(await dsl.developer.dissociateSignalRule(rule.key, { kind: 'question', sensor, question: 'q1' }), 'the rule is dissociated from the question').toBeNull()
  await dsl.developer.publishSensorRevision(sensor, 'Dr Ada Lovelace')
  expect(await dsl.developer.provisionModule(input), "the Module is provisioned again, pinning the Sensor's new revision").toBeNull()
  await fixed.clock.set(at(3))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), input.name, [{ choose: 'Often' }, { choose: 'Often' }]), 'the patient answers on day 3').toBeNull()
  const after = await evaluationWith(dsl, g, input.name, 'Appetite')
  expect(signalsNaming(after.signals, 'Nausea'), `the new published revision raises no signal from that rule on that question, read ${JSON.stringify(after.signals)}`).toEqual([])
})

/** A Sensor of its own (one question) named `label`. */
async function plainSensor(dsl: Dsl, label: string): Promise<string> {
  return (await ownSensor(dsl, { label, questions: [namedChoice('q1', label)] })).name
}

test('T109 AC2 Dissociate a signal rule from a Sensor', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  const kept = await plainSensor(dsl, 'Kept sensor')
  const dropped = await plainSensor(dsl, 'Dropped sensor')
  const rule = ownSignalRule('Sensor expired', 'sensor', collectionStatusIs('EXPIRED'), 'MODERATE')
  const element: SignalElement = { kind: 'sensor', sensor: dropped }
  await ruleOn(dsl, rule, [{ kind: 'sensor', sensor: kept }, element])
  const input = moduleInput('Expiring check', [kept, dropped])
  expect(await dsl.developer.provisionModule(input)).toBeNull()
  const g = await twoOccurrences(dsl, fixed, [input.name])
  await fixed.clock.set(at(2, '08:00'))
  const before = await evaluationWith(dsl, g, input.name, kept)
  expect(signalsNaming(before.signals, dropped).length, `precondition: the Sensor raised a signal when the first occurrence expired, read ${JSON.stringify(before.signals)}`).toBe(1)
  expect(await dsl.developer.dissociateSignalRule(rule.key, element), 'the rule is dissociated from the Sensor').toBeNull()
  await dsl.developer.publishSensorRevision(dropped, 'Dr Ada Lovelace')
  expect(await dsl.developer.provisionModule(input), "the Module is provisioned again, pinning the Sensor's new revision").toBeNull()
  await fixed.clock.set(at(5, '08:00'))
  const after = await evaluationWith(dsl, g, input.name, kept)
  expect(signalsNaming(after.signals, dropped), `when the next occurrence expires, the new published revision raises no signal from that rule, read ${JSON.stringify(after.signals)}`).toEqual([])
})

test('T109 AC3 Dissociate a signal rule from a Module', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  const keptInput = moduleInput('Kept check', [await plainSensor(dsl, 'Kept sensor')])
  const droppedInput = moduleInput('Dropped check', [await plainSensor(dsl, 'Dropped sensor')])
  for (const input of [keptInput, droppedInput]) expect(await dsl.developer.provisionModule(input)).toBeNull()
  const rule = ownSignalRule('Module expired', 'module', collectionStatusIs('EXPIRED'), 'MODERATE')
  const element: SignalElement = { kind: 'module', module: droppedInput.name }
  await ruleOn(dsl, rule, [{ kind: 'module', module: keptInput.name }, element])
  const g = await twoOccurrences(dsl, fixed, [keptInput.name, droppedInput.name])
  await fixed.clock.set(at(2, '08:00'))
  await evaluationWith(dsl, g, keptInput.name, keptInput.name)
  const before = await evaluationWith(dsl, g, droppedInput.name, droppedInput.name)
  expect(signalsNaming(before.signals, droppedInput.name).length, `precondition: the Module raised a signal when its first occurrence expired, read ${JSON.stringify(before.signals)}`).toBe(1)
  expect(await dsl.developer.dissociateSignalRule(rule.key, element), 'the rule is dissociated from the Module').toBeNull()
  await dsl.developer.publishModuleRevision(droppedInput.name, 'Dr Ada Lovelace')
  await fixed.clock.set(at(5, '08:00'))
  await evaluationWith(dsl, g, keptInput.name, keptInput.name)
  const after = await moduleEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, droppedInput.name, (v) => v.state === 'missed')
  expect(signalsNaming(after.signals, droppedInput.name), `the new published revision raises no signal from that rule, read ${JSON.stringify(after.signals)}`).toEqual([])
})

test('T109 AC4 The signals already raised stay', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  const rule = ownSignalRule('Nausea often', 'question', answerScoreIs('2'), 'SEVERE')
  await ruleOn(dsl, rule, [{ kind: 'question', sensor, question: 'q1' }])
  const g = await ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: at(0) })
  expect(await answerWith(g.patientApp, g.module, [{ choose: 'Often' }]), 'the patient answers').toBeNull()
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await moduleEvaluationOf(app, g.id, g.module, (v) => signalsNaming(v.signals, 'Nausea').length > 0)
  expect(await dsl.developer.dissociateSignalRule(rule.key, { kind: 'question', sensor, question: 'q1' }), 'the rule is dissociated from the question').toBeNull()
  const after = await moduleEvaluationOf(app, g.id, g.module)
  expect(signalsNaming(after.signals, 'Nausea').map((s) => s.grade), `the signal already raised stays on that question, read ${JSON.stringify(after.signals)}`).toEqual(['SEVERE'])
})

test('T109 AC5 The other elements keep the rule', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea'), namedChoice('q2', 'Appetite')])
  const rule = ownSignalRule('Often', 'question', answerScoreIs('2'), 'SEVERE')
  await ruleOn(dsl, rule, [{ kind: 'question', sensor, question: 'q1' }, { kind: 'question', sensor, question: 'q2' }])
  expect(await dsl.developer.dissociateSignalRule(rule.key, { kind: 'question', sensor, question: 'q1' }), 'the rule is dissociated from one question (a draft Sensor)').toBeNull()
  const g = await ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: at(0) })
  expect(await answerWith(g.patientApp, g.module, [{ choose: 'Often' }, { choose: 'Often' }]), 'the patient answers both alike').toBeNull()
  const view = await moduleEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, g.module, (v) => signalsNaming(v.signals, 'Appetite').length > 0)
  expect(signalsNaming(view.signals, 'Appetite').map((s) => s.grade), `the other question keeps raising signals from the rule, read ${JSON.stringify(view.signals)}`).toEqual(['SEVERE'])
  expect(signalsNaming(view.signals, 'Nausea'), 'the question it was dissociated from raises none').toEqual([])
})
