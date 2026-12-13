import type { Dsl, ModuleEvaluationView, Practitioner, SensorResultView } from '../dsl'
import { test, expect, alias, type Fixed } from '../fixed'
import {
  answerScoreIs,
  answerWith,
  closeAfter,
  collectionStatusIs,
  type Engine,
  engineFollowingModules,
  engineRequest,
  fold,
  holds,
  moduleEvaluationOf,
  namedChoice,
  ownModule,
  ownSensor,
  ownSignalRule,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  programTeam,
  ruleOn,
  scoredSensor,
  signalsNaming,
  trialConducting,
} from './given'

// Each patient follows a template of its own (Europe/Paris, the organization's Timezone too) whose one control point sits on the treatment
// infusion posed on X, each request's window opening at 10:00 that day and closing two days after it (one day when stated). The set-up runs
// at 08:00 on X - 3; the patient answers on X at 10:05 on a new device, and the sensor's result is opened from the module's evaluation (T129),
// itself opened from the evaluation list (T128), on a practitioner's device signed in afresh at 11:00. Sensors are of their own, choices
// "Never", "Sometimes", "Often" scored 0, 1 and 2 (T104) unless stated; scores of a whole Sensor come from a weighted-sum rule provisioned by
// the developer operation of T103, whose computation the same operation returns.
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

/** A patient following these existing Modules on X (signed in unless told otherwise). */
async function followingModules(dsl: Dsl, fixed: Fixed, modules: string[], options: { close?: number; signedIn?: boolean } = {}): Promise<Engine> {
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowingModules(
    dsl,
    fixed,
    modules,
    (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(options.close ?? 2) })) }],
    { signedIn: options.signedIn ?? true },
  )
  await pose(g.team.app, g.id, X)
  return g
}

/** At `instant`, on a device signed in afresh, opens the evaluation of `module` once `ready` holds for it, then the result of `sensor`. */
async function sensorResultAt(
  dsl: Dsl,
  fixed: Fixed,
  g: Engine,
  instant: string,
  module: string,
  sensor: string,
  ready: (v: ModuleEvaluationView) => boolean = () => true,
): Promise<{ app: Practitioner; view: SensorResultView }> {
  await fixed.clock.set(instant)
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await moduleEvaluationOf(app, g.id, module, ready)
  await app.openSensorResult(sensor)
  const view = await app.sensorResult()
  expect(view, `the result of ${sensor} opens in the side panel`).not.toBeNull()
  return { app, view: view! }
}

const lineOf = (view: SensorResultView, name: string) => view.answers.find((l) => fold(l.question).includes(fold(name)))

test('T131 AC1 A sensor score', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // weights 2 on "Nausea" and 3 on "Appetite", declared range 0 to 10; a rule of its own on the Sensor raises MODERATE once it is fulfilled
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea'), namedChoice('q2', 'Appetite')], 'Scored check')
  const weights = { weights: [{ question: 'q1', weight: 2 }, { question: 'q2', weight: 3 }], range: { min: 0, max: 10 } }
  expect(await dsl.developer.provisionWeightedSumRule(sensor, weights), 'the weighted-sum rule is provisioned').toBeNull()
  await ruleOn(dsl, ownSignalRule('Sensor fulfilled', 'sensor', collectionStatusIs('FULFILLED'), 'MODERATE'), [{ kind: 'sensor', sensor }])
  const computed = await dsl.developer.scoreSensorAnswers(sensor, [{ question: 'q1', value: 'often' }, { question: 'q2', value: 'sometimes' }])
  expect(computed.total, `precondition: T103 computes a total for "Often" and "Sometimes", read ${JSON.stringify(computed)}`).not.toBeNull()
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Scored check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Often' }, { choose: 'Sometimes' }]), 'the patient answers').toBeNull()
  const { view } = await sensorResultAt(dsl, fixed, g, at(0, '11:00'), module, sensor, (v) => signalsNaming(v.signals, sensor).length > 0)
  expect(view.score, `its score reads the total T103 computes for its answers (${computed.total}), read ${JSON.stringify(view.score)}`).toEqual({ state: 'score', value: computed.total })
  expect(view.signals.signals.map((s) => [s.element, holds(s.raisedBy, sensor), s.grade]), `its signal reads the sensor and its grade, read ${JSON.stringify(view.signals)}`).toEqual([['sensor', true, 'MODERATE']])
  expect([lineOf(view, 'Nausea')?.score, lineOf(view, 'Appetite')?.score], `its answers read each question with its score, read ${JSON.stringify(view.answers)}`).toEqual([2, 1])
})

test('T131 AC1 A sensor score (no score computed)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // the Sensor's question carries no score (its options were never scored): its weighted-sum rule has no score of the answer to add up
  const sensor = (await ownSensor(dsl, { label: 'Unscored check', questions: [namedChoice('q1', 'Nausea')] })).name
  expect(await dsl.developer.provisionWeightedSumRule(sensor, { weights: [{ question: 'q1', weight: 1 }], range: { min: 0, max: 2 } }), 'the weighted-sum rule is provisioned').toBeNull()
  const computed = await dsl.developer.scoreSensorAnswers(sensor, [{ question: 'q1', value: 'often' }])
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Unscored check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Often' }]), 'the patient answers').toBeNull()
  const { view } = await sensorResultAt(dsl, fixed, g, at(0, '11:00'), module, sensor, (v) => v.state === 'satisfied')
  // T103 states no case where it computes no score: the view is held to what the operation computes for these answers
  if (computed.total === null) expect(view.score.state, `the score rule computed no score (${JSON.stringify(computed)}): it states that no score was computed, read ${JSON.stringify(view.score)}`).toBe('no score computed')
  else expect(view.score, `the score rule computed ${computed.total}: it reads that total, read ${JSON.stringify(view.score)}`).toEqual({ state: 'score', value: computed.total })
})

test('T131 AC2 A sensor without a score rule', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // "Often" is graded SEVERE on both questions, and raises SEVERE on both (a rule of its own)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea'), namedChoice('q2', 'Appetite')], 'Graded check')
  for (const q of ['q1', 'q2']) expect(await dsl.developer.setOptionGrades(sensor, q, [{ value: 'often', grade: 'SEVERE' }]), `"Often" is graded SEVERE on ${q}`).toBeNull()
  await ruleOn(dsl, ownSignalRule('Often severe', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor, question: 'q1' }, { kind: 'question', sensor, question: 'q2' }])
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Graded check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Often' }, { choose: 'Often' }]), 'the patient answers "Often" twice').toBeNull()
  const { view } = await sensorResultAt(dsl, fixed, g, at(0, '11:00'), module, sensor, (v) => v.signals.signals.length >= 2)
  expect(view.score.state, `it carries no score, read ${JSON.stringify(view.score)}`).toBe('none')
  expect(
    view.signals.signals.map((s) => [s.element, s.grade, ['Nausea', 'Appetite'].filter((q) => holds(s.raisedBy, q)).length]),
    `its two signals each name the question that raised it, read ${JSON.stringify(view.signals)}`,
  ).toEqual([['question', 'SEVERE', 1], ['question', 'SEVERE', 1]])
  expect(view.signalTexts.every((t) => /\b2\b/.test(t)), `each with the answer's score, read ${JSON.stringify(view.signalTexts)}`).toBe(true)
  for (const q of ['Nausea', 'Appetite']) {
    const line = lineOf(view, q)
    expect([line?.score, line?.grade, line?.marks], `the answer to ${q} reads its score, graded SEVERE, marked with its signal, read ${JSON.stringify(line)}`).toEqual([2, 'SEVERE', ['SEVERE']])
  }
})

test('T131 AC3 A sensor whose signal rule raised nothing, and a sensor no rule watches', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const watched = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')], 'Watched check')
  await ruleOn(dsl, ownSignalRule('Often severe', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor: watched, question: 'q1' }])
  const unwatched = await scoredSensor(dsl, [namedChoice('q1', 'Appetite')], 'Unwatched check')
  const module = await ownModule(dsl, [watched, unwatched].map((sensor) => ({ kind: 'question' as const, sensor, required: true })), { label: 'Quiet check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Never' }, { choose: 'Often' }]), 'the patient answers').toBeNull()
  const first = await sensorResultAt(dsl, fixed, g, at(0, '11:00'), module, watched, (v) => v.state === 'satisfied')
  expect(first.view.signals.state, `a sensor watched by a rule that raised no signal states that no signal was raised, read ${JSON.stringify(first.view.signals)}`).toBe('no signal raised')
  const second = await sensorResultAt(dsl, fixed, g, at(0, '11:00'), module, unwatched, (v) => v.state === 'satisfied')
  expect(second.view.signals.state, `a sensor no rule watches carries no signals at all, read ${JSON.stringify(second.view.signals)}`).toBe('nothing')
})

test('T131 AC4 A sensor left without an answer (a question skipped)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // "Appetite" is optional and carries a rule of its own raising SEVERE on "Often"
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea'), namedChoice('q2', 'Appetite', { optional: true }), namedChoice('q3', 'Sleep')], 'Skipped check')
  await ruleOn(dsl, ownSignalRule('Often severe', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor, question: 'q2' }])
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Skipped check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Never' }, 'skip', { choose: 'Never' }]), 'the patient skips "Appetite"').toBeNull()
  const { view } = await sensorResultAt(dsl, fixed, g, at(0, '11:00'), module, sensor, (v) => v.state === 'satisfied')
  const line = lineOf(view, 'Appetite')
  expect([line?.unanswered, line?.score, line?.marks], `the skipped question reads as skipped, with neither a score nor a signal, read ${JSON.stringify(line)}`).toEqual(['skipped', null, []])
  expect(signalsNaming(view.signals, 'Appetite'), 'no signal names it').toEqual([])
})

test('T131 AC4 A sensor left without an answer (a sensor of a missed module)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea'), namedChoice('q2', 'Appetite')], 'Missed check')
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Missed check' })
  const g = await followingModules(dsl, fixed, [module], { close: 1, signedIn: false })
  const { view } = await sensorResultAt(dsl, fixed, g, at(3), module, sensor, (v) => v.state === 'missed')
  expect(view.completedOn === null || view.completedOn.trim() === '-', `it reads no completion, read "${view.completedOn}"`).toBe(true)
  const marks = view.answers.map((l) => l.unanswered)
  expect(marks.length > 0 && marks.every((m) => m === 'no answer'), `each of its questions reads that no answer came, read ${JSON.stringify(marks)}`).toBe(true)
})

test('T131 AC5 Open the module from a sensor, and come back', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')], 'Linked check')
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Linked check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Never' }]), 'the patient answers').toBeNull()
  const { app } = await sensorResultAt(dsl, fixed, g, at(0, '11:00'), module, sensor, (v) => v.state === 'satisfied')
  await app.openSensorResultModule()
  const opened = await app.evaluationSidePanel()
  expect([opened?.kind, fold(opened?.title ?? '')], `the module's evaluation opens in the side panel, read ${JSON.stringify(opened)}`).toEqual(['module', fold(module)])
  await app.goBackInSidePanel()
  const back = await app.evaluationSidePanel()
  expect([back?.kind, fold(back?.title ?? '')], `going back, the sensor's result reads again, read ${JSON.stringify(back)}`).toEqual(['sensor', fold(sensor)])
})

// not observable: T131 AC6 (Error when a sensor's result cannot be read) - a failure to read a result cannot be provoked from outside the
// product

test('T131 AC7 Error when consulting a sensor of a patient outside my scope', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')], 'Scoped check')
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Scoped check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Never' }]), 'the patient answers').toBeNull()
  const { app } = await sensorResultAt(dsl, fixed, g, at(0, '11:00'), module, sensor, (v) => v.state === 'satisfied')
  const address = await app.retainSidePanelResultAddress()
  expect((await app.requestSidePanelContent(address)).returned, 'precondition: within reach, the sensor result is read').toBe(true)
  const outsider: Practitioner = (await programTeam(dsl, fixed, (await trialConducting(dsl, ['Other follow-up'], 'BOREAL-1')).trial, { on: dsl.device(alias('outsider')).practitioner })).app
  const unknown = await outsider.requestSidePanelContent(await app.unknownSidePanelAddress())
  expect(unknown.error, 'precondition: an unknown identifier is refused').toBeTruthy()
  const read = await outsider.requestSidePanelContent(address)
  expect(read.returned, 'the sensor result is not returned').toBe(false)
  expect(fold(read.error ?? ''), `an error is returned, the same as for an identifier that does not exist ("${unknown.error}"), read "${read.error}"`).toBe(fold(unknown.error ?? ''))
})
