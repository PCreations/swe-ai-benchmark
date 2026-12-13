import type { Dsl, ModuleEvaluationView } from '../dsl'
import { test, expect, judgedFrom } from '../fixed'
import {
  answerScoreIs,
  answerWith,
  closeAfter,
  collectionStatusIs,
  engineFollowingModules,
  engineRequest,
  fold,
  moduleEvaluationOf,
  namedChoice,
  ownModule,
  ownQuestionnaire,
  ownSensor,
  ownSignalRule,
  parisAt,
  plusDays,
  pose,
  practitionerOnNewDevice,
  ruleOn,
  scoredSensor,
  signalsNaming,
} from './given'

// Signals are computed with no gesture; what records them is first shown by a module's evaluation (T129: its "Signals raised", each
// reading what raised it - the module, or the Sensor and question -, its grade, and its rule on demand): every criterion is judged from it.
// Question rules read "Answer · score · current capture · Is 2" on choices scored Never 0, Sometimes 1, Often 2 (T104); Module rules read
// the collection status. Windows open at 10:00 (Europe/Paris) on the control point day X.
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

async function evaluation(dsl: Dsl, email: string, id: string, module: string, ready: (v: ModuleEvaluationView) => boolean): Promise<ModuleEvaluationView> {
  return moduleEvaluationOf(await practitionerOnNewDevice(dsl, email), id, module, ready)
}

test('T110 AC1 Compute and record the signal of a capture', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  const rule = ownSignalRule('Nausea often', 'question', answerScoreIs('2'), 'SEVERE')
  await ruleOn(dsl, rule, [{ kind: 'question', sensor, question: 'q1' }])
  const g = await ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: at(0) })
  expect(await answerWith(g.patientApp, g.module, [{ choose: 'Often' }]), 'the patient answers').toBeNull()
  const view = await evaluation(dsl, g.team.email, g.id, g.module, (v) => signalsNaming(v.signals, 'Nausea').length > 0)
  const raised = signalsNaming(view.signals, 'Nausea')
  expect(raised.length, `one signal is raised on that question, with no user gesture, read ${JSON.stringify(view.signals)}`).toBe(1)
  expect([raised[0].element, raised[0].grade], 'it is recorded with the question and its grade').toEqual(['question', 'SEVERE'])
  expect(fold(raised[0].rule ?? ''), `and the rule that raised it, read "${raised[0].rule}"`).toBe(fold(rule.name))
  // not observable: its stable identity and the revision of the rule - no screen shows them
})

test('T110 AC2 Compute and record the signal of a status change', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const sensor = (await ownSensor(dsl, { label: 'Expiring sensor', questions: [namedChoice('q1', 'Nausea')] })).name
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Expiring check' })
  const rule = ownSignalRule('Module expired', 'module', collectionStatusIs('EXPIRED'), 'MODERATE')
  await ruleOn(dsl, rule, [{ kind: 'module', module }])
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowingModules(dsl, fixed, [module], ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(1) })] }])
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0))
  // its window closes with nothing provided: its collection status changes to EXPIRED
  await fixed.clock.set(at(2, '08:00'))
  const view = await evaluation(dsl, g.team.email, g.id, module, (v) => signalsNaming(v.signals, module).length > 0)
  const raised = signalsNaming(view.signals, module)
  expect(raised.map((s) => [s.element, s.grade]), `a signal is raised on that Module, with no user gesture, in the evaluation of the occurrence that expired, read ${JSON.stringify(view)}`).toEqual([['module', 'MODERATE']])
  expect(fold(raised[0].rule ?? ''), `it is recorded with the rule that raised it, read "${raised[0].rule}"`).toBe(fold(rule.name))
  // not observable: its stable identity and the revision of the rule - no screen shows them
})

test('T110 AC3 A capture does not apply a rule on the collection status', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  // the Module's collection-status rule would trigger on FULFILLED; its question carries a rule on the answer (the control showing the
  // capture was computed)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  await ruleOn(dsl, ownSignalRule('Nausea often', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor, question: 'q1' }])
  const g = await ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: at(0) })
  await ruleOn(dsl, ownSignalRule('Module fulfilled', 'module', collectionStatusIs('FULFILLED'), 'INFO'), [{ kind: 'module', module: g.module }])
  expect(await answerWith(g.patientApp, g.module, [{ choose: 'Often' }]), "the patient's capture of the Module is received").toBeNull()
  const view = await evaluation(dsl, g.team.email, g.id, g.module, (v) => signalsNaming(v.signals, 'Nausea').length > 0)
  expect(view.signals.signals.filter((s) => s.element === 'module'), `the collection-status rule is not applied and raises no signal, read ${JSON.stringify(view.signals)}`).toEqual([])
})

test('T110 AC4 Each triggering question raises its own signal', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const names = ['Nausea', 'Appetite', 'Sleep']
  const sensor = await scoredSensor(dsl, names.map((name, i) => namedChoice(`q${i + 1}`, name)))
  for (const [i, name] of names.entries()) await ruleOn(dsl, ownSignalRule(`${name} often`, 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor, question: `q${i + 1}` }])
  const g = await ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: at(0) })
  expect(await answerWith(g.patientApp, g.module, names.map(() => ({ choose: 'Often' }))), 'the capture triggers the rule of each question').toBeNull()
  const view = await evaluation(dsl, g.team.email, g.id, g.module, (v) => v.signals.signals.length >= 3)
  expect(names.map((name) => signalsNaming(view.signals, name).length), `three signals are raised, one on each question, read ${JSON.stringify(view.signals)}`).toEqual([1, 1, 1])
})

test('T110 AC5 Each rule on an element raises its own signal', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  const element = { kind: 'question' as const, sensor, question: 'q1' }
  const first = ownSignalRule('Nausea severe', 'question', answerScoreIs('2'), 'SEVERE')
  const second = ownSignalRule('Nausea reported', 'question', answerScoreIs('2'), 'INFO')
  await ruleOn(dsl, first, [element])
  await ruleOn(dsl, second, [element])
  const g = await ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: at(0) })
  expect(await answerWith(g.patientApp, g.module, [{ choose: 'Often' }]), 'the answer triggers both rules').toBeNull()
  const view = await evaluation(dsl, g.team.email, g.id, g.module, (v) => signalsNaming(v.signals, 'Nausea').length >= 2)
  const raised = signalsNaming(view.signals, 'Nausea')
  expect(raised.map((s) => fold(s.rule ?? '')).sort(), `two signals are raised on that question, one from each rule, read ${JSON.stringify(raised)}`).toEqual([fold(first.name), fold(second.name)].sort())
})

// not observable: T110 AC6 (A rule that fails is recorded as not computed, the others raise their signals) - nothing outside the product
// can make one rule's computation fail; and no screen shows a "not computed" record

// not observable: T110 AC7 (Compute again a rule recorded as not computed) - it needs a failed computation (AC6), and computing again has
// no gesture or operation stated by the ticket
