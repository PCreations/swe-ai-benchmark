import type { Dsl, ModuleEvaluationDetail, ModuleEvaluationView, QuestionInput } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import {
  answerScoreIs,
  answerWith,
  closeAfter,
  collectionStatusIs,
  compact,
  type Engine,
  engineFollowingModules,
  engineRequest,
  holds,
  moduleEvaluationOf,
  namedChoice,
  ownModule,
  ownSensor,
  ownSignalRule,
  PAIN_24H,
  painQuestion,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  ruleOn,
  scoredSensor,
  signalsNaming,
} from './given'

// Each patient follows a template of its own (Europe/Paris, the organization's Timezone too) whose control point sits on the treatment
// infusion posed on X, the window opening at 10:00 that day and closing two days after it. The set-up runs at 08:00 on X - 3; the patient
// answers on X at 10:05 on a new device, and the module's evaluation (T129) and an answer (T132) are read on a practitioner's device signed
// in afresh at 11:00. A score read "on its maximum" is searched in a signal's text as "<score>/<maximum>", spaces ignored.
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)
// a score on its maximum, never a date (dd/mm/yyyy)
const FRACTION = /(?<![\d/])\d+(?:[.,]\d+)?\s*\/\s*\d+(?:[.,]\d+)?(?![\d/])/

/** A Module of its own composing these Sensors, a signed-in patient following it who answers it with `steps` on X; the clock then at 11:00. */
async function answered(dsl: Dsl, fixed: Fixed, sensors: string[], steps: Parameters<typeof answerWith>[2], label = 'Maximum check'): Promise<Engine & { module: string }> {
  const module = await ownModule(dsl, sensors.map((sensor) => ({ kind: 'question' as const, sensor, required: true })), { label })
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowingModules(dsl, fixed, [module], ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] }], { signedIn: true })
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, steps), 'the patient answers').toBeNull()
  await fixed.clock.set(at(0, '11:00'))
  return { ...g, module }
}

/** On a device signed in afresh, the module's evaluation once `ready` holds for it, with its detail. */
async function evaluationOf(dsl: Dsl, g: Engine & { module: string }, ready: (v: ModuleEvaluationView) => boolean) {
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  const view = await moduleEvaluationOf(app, g.id, g.module, ready)
  const detail = (await app.moduleEvaluationDetail()) as ModuleEvaluationDetail
  expect(detail, 'the detail of the module evaluation is read').not.toBeNull()
  return { app, view, detail }
}

test("T134 AC1 A question's signal on its maximum", async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // "Almost constantly" (4, the highest of 0 to 4) on the frequency of the seeded "General pain · 24 hours" raises EXTREME (T111)
  const g = await answered(dsl, fixed, [PAIN_24H], [{ choose: 'Almost constantly' }, { choose: 'None' }, { choose: 'Not at all' }])
  const { app, view, detail } = await evaluationOf(dsl, g, (v) => v.signals.signals.length > 0)
  const index = view.signals.signals.findIndex((s) => painQuestion('frequency').some((n) => holds(s.raisedBy, n)))
  expect(index, `precondition: the frequency raised a signal, read ${JSON.stringify(view.signals)}`).toBeGreaterThanOrEqual(0)
  expect(compact(detail.signalTexts[index]), `that signal reads the question with its score, "4/4", read "${detail.signalTexts[index]}"`).toContain('4/4')
  await app.openAnswerEvaluation(painQuestion('frequency'))
  const answer = await app.answerEvaluationDetail()
  expect(answer?.signalTexts.map(compact).some((t) => t.includes('4/4')), `the view of that answer reads its signal the same way, read ${JSON.stringify(answer?.signalTexts)}`).toBe(true)
})

test('T134 AC2 A signal on a Sensor gets nothing added', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')], 'Sensor check')
  await ruleOn(dsl, ownSignalRule('Sensor fulfilled', 'sensor', collectionStatusIs('FULFILLED'), 'MODERATE'), [{ kind: 'sensor', sensor }])
  const g = await answered(dsl, fixed, [sensor], [{ choose: 'Often' }])
  const { view, detail } = await evaluationOf(dsl, g, (v) => signalsNaming(v.signals, sensor).length > 0)
  const index = view.signals.signals.findIndex((s) => s.element === 'sensor')
  expect([view.signals.signals[index]?.grade, holds(view.signals.signals[index]?.raisedBy, sensor)], `the signal reads the Sensor and its grade, read ${JSON.stringify(view.signals)}`).toEqual(['MODERATE', true])
  expect(FRACTION.test(detail.signalTexts[index] ?? ''), `with no score and no maximum, read "${detail.signalTexts[index]}"`).toBe(false)
})

test('T134 AC3 Nothing is added without a known maximum', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // a number with no upper bound, whose rule raises SEVERE on 72 (the highest score it can take cannot be known), and a rule on the
  // Module raising SEVERE once it is fulfilled
  const open: QuestionInput = {
    id: 'q1',
    internalName: 'Pulse q1',
    practitionerName: 'Pulse',
    wording: 'What is your pulse at rest?',
    format: { kind: 'numeric value', field: { label: null, unit: '/min', decimals: 0, min: null, max: null }, presentation: 'free entry' },
  }
  const sensor = (await ownSensor(dsl, { label: 'Pulse check', questions: [open] })).name
  await ruleOn(dsl, ownSignalRule('Pulse 72', 'question', answerScoreIs('72'), 'SEVERE'), [{ kind: 'question', sensor, question: 'q1' }])
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Pulse check' })
  await ruleOn(dsl, ownSignalRule('Module fulfilled', 'module', collectionStatusIs('FULFILLED'), 'SEVERE'), [{ kind: 'module', module }])
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowingModules(dsl, fixed, [module], ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] }], { signedIn: true })
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ values: ['72'] }]), 'the patient answers 72').toBeNull()
  await fixed.clock.set(at(0, '11:00'))
  const { view, detail } = await evaluationOf(dsl, { ...g, module }, (v) => v.signals.signals.length >= 2)
  const onQuestion = view.signals.signals.findIndex((s) => s.element === 'question')
  const onModule = view.signals.signals.findIndex((s) => s.element === 'module')
  expect([onQuestion, onModule].every((i) => i >= 0), `precondition: a signal on the question and one on the Module, read ${JSON.stringify(view.signals)}`).toBe(true)
  expect(/\b72\b/.test(detail.signalTexts[onQuestion]) && !FRACTION.test(detail.signalTexts[onQuestion]), `the question's signal reads its score alone, read "${detail.signalTexts[onQuestion]}"`).toBe(true)
  expect(FRACTION.test(detail.signalTexts[onModule]), `the Module's signal reads as it does without a maximum, read "${detail.signalTexts[onModule]}"`).toBe(false)
})
