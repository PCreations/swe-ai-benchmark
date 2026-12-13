import type { Dsl, ModuleEvaluationView, ModuleInput, Practitioner } from '../dsl'
import { test, expect, alias, judgedFrom, type Fixed } from '../fixed'
import {
  answerScoreIs,
  answerWith,
  closeAfter,
  collectionStatusIs,
  engineFollowingModules,
  engineRequest,
  libraryKey,
  moduleEvaluationOf,
  namedChoice,
  ownModule,
  ownQuestionnaire,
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

// Rules are defined and associated by developer operations (no screen), which refuse what the ticket states. The signals an answer
// raises are first shown by a module's evaluation (T129: its "Signals raised", each reading what raised it, its grade, and its rule on
// demand): those criteria are judged from it. Each question of its own is a choice scored Never 0, Sometimes 1, Often 2 (T104); the rules
// read "Answer · score · current capture · Is 2". The patient answers on day X, inside the window (opening at 10:00, Europe/Paris).
// Every Sensor and Module here is one of its own: associating a rule with a seeded one would change what other scenarios observe.
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

/** Reads the module's evaluation on a new device once a signal naming `name` is listed (the engine computes signals with no gesture). */
async function evaluationWith(dsl: Dsl, email: string, id: string, module: string, name: string, index = 0): Promise<ModuleEvaluationView> {
  const app: Practitioner = await practitionerOnNewDevice(dsl, email)
  return moduleEvaluationOf(app, id, module, (v) => signalsNaming(v.signals, name).length > 0, index)
}

const grades = (view: ModuleEvaluationView, name: string) => signalsNaming(view.signals, name).map((s) => s.grade)

test('T108 AC1 Associate a signal rule with a question', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  await ruleOn(dsl, ownSignalRule('Nausea often', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor, question: 'q1' }])
  const g = await ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: at(0) })
  expect(await answerWith(g.patientApp, g.module, [{ choose: 'Often' }]), 'the patient answers').toBeNull()
  const view = await evaluationWith(dsl, g.team.email, g.id, g.module, 'Nausea')
  const raised = signalsNaming(view.signals, 'Nausea')
  expect(raised.map((s) => [s.element, s.grade]), `the answer raises the signal the rule defines, on that question, read ${JSON.stringify(view.signals)}`).toEqual([['question', 'SEVERE']])
})

test('T108 AC2 Associate the same rule with several questions', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea'), namedChoice('q2', 'Appetite')])
  await ruleOn(dsl, ownSignalRule('Often', 'question', answerScoreIs('2'), 'SEVERE'), [
    { kind: 'question', sensor, question: 'q1' },
    { kind: 'question', sensor, question: 'q2' },
  ])
  const g = await ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: at(0) })
  expect(await answerWith(g.patientApp, g.module, [{ choose: 'Often' }, { choose: 'Often' }]), 'the patient answers').toBeNull()
  const view = await moduleEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, g.module, (v) => v.signals.signals.length >= 2)
  expect([grades(view, 'Nausea'), grades(view, 'Appetite')], `each question raises its own signal from the rule, read ${JSON.stringify(view.signals)}`).toEqual([['SEVERE'], ['SEVERE']])
})

test('T108 AC3 An element with no rule associated raises no signal', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  // Nausea carries the rule (it shows the signals have been computed), Appetite carries none
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea'), namedChoice('q2', 'Appetite')])
  await ruleOn(dsl, ownSignalRule('Nausea often', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor, question: 'q1' }])
  const g = await ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: at(0) })
  expect(await answerWith(g.patientApp, g.module, [{ choose: 'Often' }, { choose: 'Often' }]), 'the patient answers both alike').toBeNull()
  const view = await evaluationWith(dsl, g.team.email, g.id, g.module, 'Nausea')
  expect(signalsNaming(view.signals, 'Appetite'), `no signal is raised on the question with no rule, read ${JSON.stringify(view.signals)}`).toEqual([])
})

test('T108 AC4 Refuse a Sensor or Module rule on a question', async ({ dsl }) => {
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  for (const writtenFor of ['sensor', 'module'] as const) {
    const rule = ownSignalRule(`Expired ${writtenFor}`, writtenFor, collectionStatusIs('EXPIRED'), 'MODERATE')
    expect(await dsl.developer.defineSignalRule(rule), `precondition: a rule written for a ${writtenFor} is defined`).toBeNull()
    expect(await dsl.developer.associateSignalRule(rule.key, { kind: 'question', sensor, question: 'q1' }), `associating a rule written for a ${writtenFor} with a question is refused`).toBeTruthy()
  }
})

test('T108 AC5 Refuse a question rule on a Sensor or a Module', async ({ dsl }) => {
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Signal check' })
  const rule = ownSignalRule('Nausea often', 'question', answerScoreIs('2'), 'SEVERE')
  expect(await dsl.developer.defineSignalRule(rule), 'precondition: a rule written for a question is defined').toBeNull()
  expect(await dsl.developer.associateSignalRule(rule.key, { kind: 'sensor', sensor }), 'associating it with a Sensor is refused').toBeTruthy()
  expect(await dsl.developer.associateSignalRule(rule.key, { kind: 'module', module }), 'associating it with a Module is refused').toBeTruthy()
})

test('T108 AC6 An association keeps the revision it pinned', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  const first = ownSignalRule('Nausea often', 'question', answerScoreIs('2'), 'SEVERE')
  await ruleOn(dsl, first, [{ kind: 'question', sensor, question: 'q1' }])
  expect(await dsl.developer.defineSignalRule({ ...first, clauses: [{ conditions: [answerScoreIs('2')], raise: 'INFO' }] }), 'a new revision of the rule raises INFO instead').toBeNull()
  const g = await ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: at(0) })
  expect(await answerWith(g.patientApp, g.module, [{ choose: 'Often' }]), 'the patient answers').toBeNull()
  const view = await evaluationWith(dsl, g.team.email, g.id, g.module, 'Nausea')
  expect(grades(view, 'Nausea'), `the question keeps raising from the revision it was associated with, read ${JSON.stringify(view.signals)}`).toEqual(['SEVERE'])
})

test('T108 AC7 An association takes effect once its element is published', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  // the Sensor is published before its Module pins it; the Module's control points fall on days 0, 1 and 2, each answered on its day
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  await dsl.developer.publishSensorRevision(sensor, 'Dr Ada Lovelace')
  const key = libraryKey('Published check')
  const moduleInput: ModuleInput = { key, name: alias('Published check'), technicalIdentifier: key, channel: 'pro', blocks: [{ kind: 'question', sensor, required: true }] }
  expect(await dsl.developer.provisionModule(moduleInput), 'the Module pins the published Sensor').toBeNull()
  await fixed.clock.set(parisAt(plusDays(X, -3), '08:00'))
  const g = await engineFollowingModules(dsl, fixed, [moduleInput.name], ([m]) => [0, 1, 2].map((offset) => ({ offset, requests: [engineRequest(m, { close: closeAfter(1) })] })), { signedIn: true })
  await pose(g.team.app, g.id, X)
  const answerOn = async (n: number) => {
    await fixed.clock.set(at(n))
    expect(await answerWith(await patientOnNewDevice(dsl, g.email!), moduleInput.name, [{ choose: 'Often' }]), `the patient answers on day ${n}`).toBeNull()
  }
  await answerOn(0)
  const rule = ownSignalRule('Nausea often', 'question', answerScoreIs('2'), 'SEVERE')
  await ruleOn(dsl, rule, [{ kind: 'question', sensor, question: 'q1' }])
  await answerOn(1)
  await dsl.developer.publishSensorRevision(sensor, 'Dr Ada Lovelace')
  expect(await dsl.developer.provisionModule(moduleInput), "the Module is provisioned again, pinning the Sensor's new revision").toBeNull()
  await answerOn(2)
  const latest = await evaluationWith(dsl, g.team.email, g.id, moduleInput.name, 'Nausea')
  expect(grades(latest, 'Nausea'), `once published, the Sensor raises the signal the rule defines, read ${JSON.stringify(latest.signals)}`).toEqual(['SEVERE'])
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  for (const [index, when] of [[1, 'after the association, before the publication'], [2, 'before the association']] as const) {
    const earlier = await moduleEvaluationOf(app, g.id, moduleInput.name, (v) => v.state === 'satisfied', index)
    expect(signalsNaming(earlier.signals, 'Nausea'), `the answer received ${when} raises no signal from the rule, read ${JSON.stringify(earlier.signals)}`).toEqual([])
  }
})

test('T108 AC8 An association on a draft Sensor applies without publication', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  // the ticket names a seeded Sensor: a Sensor of its own with no published revision stands for it, as associating a rule with a seeded
  // question would change what every other scenario answering it observes
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  expect((await dsl.developer.sensor(sensor))?.lastRevision, 'precondition: the Sensor has no published revision').toBeNull()
  await ruleOn(dsl, ownSignalRule('Nausea often', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor, question: 'q1' }])
  const g = await ownQuestionnaire(dsl, fixed, [sensor], { anchorDay: X, at: at(0) })
  expect(await answerWith(g.patientApp, g.module, [{ choose: 'Often' }]), 'the patient answers after the association').toBeNull()
  const view = await evaluationWith(dsl, g.team.email, g.id, g.module, 'Nausea')
  expect(grades(view, 'Nausea'), `the answer raises the signal the rule defines, with no publication, read ${JSON.stringify(view.signals)}`).toEqual(['SEVERE'])
})

test('T108 AC9 Refuse a rule outside the grammar served', async ({ dsl }) => {
  const served = ownSignalRule('Served', 'question', answerScoreIs('2'), 'SEVERE')
  expect(await dsl.developer.defineSignalRule(served), 'precondition: a rule within the grammar is defined').toBeNull()
  const outside = [
    ['a source', { source: 'Weather', attribute: 'score', period: 'current capture', operator: 'Is', value: '2' }],
    ['an attribute', { source: 'Answer', attribute: 'colour', period: 'current capture', operator: 'Is', value: '2' }],
    ['a period', { source: 'Answer', attribute: 'score', period: '2 captures ago', operator: 'Is', value: '2' }],
    ['an operator', { source: 'Answer', attribute: 'score', period: 'current capture', operator: 'Greater than', value: '2' }],
  ] as const
  for (const [what, condition] of outside) {
    const rule = ownSignalRule(`Outside ${what}`, 'question', { ...condition }, 'SEVERE')
    expect(await dsl.developer.defineSignalRule(rule), `a rule using ${what} the system does not serve is refused`).toBeTruthy()
  }
})
