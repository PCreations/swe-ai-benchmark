import type { Dsl, EvaluationSignal, ModuleEvaluationView } from '../dsl'
import { test, expect, judgedFrom, type Fixed } from '../fixed'
import { OTHER_SYMPTOMS_QUESTIONS, SEEDED_COMPOSITIONS } from './catalogue'
import {
  type Answering,
  type AnswerStep,
  answerEvaluationOf,
  answerScoreIs,
  answerWith,
  closeAfter,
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
  ruleOn,
  scoredSensor,
} from './given'

// The rule is provisioned by the seed and read back through the developer operation the ticket states (AC1). What an answer carries is
// first shown by the view of one answer of an evaluation (T132: its grade), the signals it raises by a module's evaluation (T129: its
// "Signals raised", each reading what raised it and its grade): AC2 to AC4 are judged from them. The question under test is the one of the
// seeded Sensor "Other symptoms · 24 hours" (carrying `free-text-reported` from the seed), composed as an optional block in a Module of
// its own after a control block: a Sensor of its own whose question "Tiredness" (scored Never 0, Sometimes 1, Often 2) carries a rule of
// its own raising INFO on any score of 0, 1 or 2, which shows the capture was evaluated. Windows open at 10:00 (Europe/Paris) on the
// control point day and close one day after it.
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)
const OTHER = 'Other symptoms · 24 hours'
const OTHER_NAMES = ['Other symptoms', 'In the last 24 hours, did you have any other troublesome symptoms that you would like to report to your care team?']

const onOther = (view: { signals: EvaluationSignal[] }) => view.signals.filter((s) => fold(s.raisedBy).includes(fold('Other symptoms')))
const onControl = (view: ModuleEvaluationView) => view.signals.signals.some((s) => fold(s.raisedBy).includes('tiredness'))

/**
 * A Module of its own: the control block, then "Other symptoms · 24 hours" (optional; shown only when the control is answered "Often" when
 * `conditioned`), and a signed-in patient following a template of its own requesting it on days 0, 3... (`captures` control points).
 */
async function freeTextFollowing(dsl: Dsl, fixed: Fixed, options: { captures?: number; conditioned?: boolean } = {}): Promise<Answering> {
  const control = await scoredSensor(dsl, [namedChoice('q1', 'Tiredness')], 'Control check')
  const rule = ownSignalRule('Tiredness answered', 'question', answerScoreIs('0'), 'INFO')
  rule.clauses.push({ conditions: [answerScoreIs('1')], raise: 'INFO' }, { conditions: [answerScoreIs('2')], raise: 'INFO' })
  await ruleOn(dsl, rule, [{ kind: 'question', sensor: control, question: 'q1' }])
  const module = await ownModule(
    dsl,
    [
      { kind: 'question', sensor: control, required: true },
      {
        kind: 'question',
        sensor: OTHER,
        required: false,
        ...(options.conditioned ? { condition: { source: { position: 0, question: 'q1' }, operator: 'equals' as const, values: ['often'] } } : {}),
      },
    ],
    { label: 'Report check' },
  )
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowingModules(
    dsl,
    fixed,
    [module],
    ([m]) => Array.from({ length: options.captures ?? 1 }, (_, k) => ({ offset: 3 * k, requests: [engineRequest(m, { close: closeAfter(1) })] })),
    { signedIn: true },
  )
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0))
  return { ...g, patientApp: await patientOnNewDevice(dsl, g.email!), module }
}

/** The patient's latest evaluation of the Module, read once the control signal is listed. */
async function latest(dsl: Dsl, g: Answering): Promise<ModuleEvaluationView> {
  return moduleEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, g.module, onControl)
}

async function answered(dsl: Dsl, g: Answering, steps: AnswerStep[]): Promise<ModuleEvaluationView> {
  expect(await answerWith(g.patientApp, g.module, steps), 'the patient sends the answers').toBeNull()
  return latest(dsl, g)
}

test('T112 AC1 The seeded rule is provisioned as the catalogue states', async ({ dsl, fixed }) => {
  const rule = await dsl.developer.signalRule('free-text-reported')
  expect(rule, '"Free text · something reported" exists').not.toBeNull()
  fixed.text.same(rule!.name, 'Free text · something reported')
  expect(rule!.covers, 'it covers info-when-present').toBe('info-when-present')
  fixed.text.same(rule!.description, 'Raises INFO when the free-text answer reports something. A blank answer raises nothing.')
  const clauses = rule!.clauses.map((c) => [c.raise, c.conditions.map((k) => [fold(k.source), fold(k.attribute), fold(k.period), fold(k.operator), fold(k.value ?? '')])])
  expect(clauses, 'one clause: current grade INFO raises a signal graded INFO').toEqual([['INFO', [['answer', 'grade', 'current capture', 'is', 'info']]]])
  // scenarios may associate rules with questions of their own Sensors: only the seeded Sensors are compared
  const seeded = new Set(SEEDED_COMPOSITIONS.flatMap((c) => c.blocks.map((b) => fold(b.sensor))))
  const attached = (await dsl.developer.signalRuleAssociations('free-text-reported')).filter((e) => e.kind === 'module' || seeded.has(fold(e.sensor)))
  const key = (e: { sensor: string; question: string }) => `${fold(e.sensor)} / ${fold(e.question)}`
  expect(
    attached.map((e) => (e.kind === 'question' ? key(e) : JSON.stringify(e))).sort(),
    'it is attached to exactly the 2 "Other symptoms" free text questions',
  ).toEqual(OTHER_SYMPTOMS_QUESTIONS.map(key).sort())
})

test('T112 AC2 Grade a filled answer INFO and raise an INFO signal', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await freeTextFollowing(dsl, fixed)
  const view = await answered(dsl, g, [{ choose: 'Sometimes' }, { text: 'Dizzy after lunch' }])
  expect(onOther(view.signals).map((s) => s.grade), `a signal is raised on that question, with the grade INFO, read ${JSON.stringify(view.signals)}`).toEqual(['INFO'])
  const answer = await answerEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, g.module, OTHER_NAMES, (v) => v.given !== null || v.grade !== null)
  expect(answer.grade, `the answer carries the grade INFO, read ${JSON.stringify(answer)}`).toBe('INFO')
})

test('T112 AC3 An answer not filled raises no signal (submitted blank)', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await freeTextFollowing(dsl, fixed)
  const view = await answered(dsl, g, [{ choose: 'Sometimes' }, { text: '   ' }])
  expect(onOther(view.signals), `no signal is raised on that question, read ${JSON.stringify(view.signals)}`).toEqual([])
  const answer = await answerEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, g.module, OTHER_NAMES, (v) => v.grade !== null || v.unanswered !== null || v.score !== null)
  expect(answer.grade, `the answer reads NONE, read ${JSON.stringify(answer)}`).toBe('NONE')
})

test('T112 AC3 An answer not filled raises no signal (skipped)', async ({ dsl, fixed }) => {
  judgedFrom('T132')
  test.setTimeout(240_000)
  const g = await freeTextFollowing(dsl, fixed)
  const view = await answered(dsl, g, [{ choose: 'Sometimes' }, 'skip'])
  expect(onOther(view.signals), `no signal is raised on that question, read ${JSON.stringify(view.signals)}`).toEqual([])
  const answer = await answerEvaluationOf(await practitionerOnNewDevice(dsl, g.team.email), g.id, g.module, OTHER_NAMES, (v) => v.unanswered !== null || v.grade !== null)
  expect([answer.unanswered, answer.grade], `the answer is skipped and carries no grade, read ${JSON.stringify(answer)}`).toEqual(['skipped', null])
})

test('T112 AC3 An answer not filled raises no signal (not posed)', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const g = await freeTextFollowing(dsl, fixed, { conditioned: true })
  const view = await answered(dsl, g, [{ choose: 'Never' }])
  expect(onOther(view.signals), `the question not posed raises no signal, read ${JSON.stringify(view.signals)}`).toEqual([])
})

test('T112 AC4 Each filled answer raises its own signal', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  const g = await freeTextFollowing(dsl, fixed, { captures: 2 })
  await answered(dsl, g, [{ choose: 'Sometimes' }, { text: 'Dizzy after lunch' }])
  await fixed.clock.set(at(3))
  const again = await patientOnNewDevice(dsl, g.email!)
  expect(await answerWith(again, g.module, [{ choose: 'Sometimes' }, { text: 'Still dizzy' }]), 'the patient fills it again at the next capture').toBeNull()
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  const view = await moduleEvaluationOf(app, g.id, g.module, (v) => onControl(v) && v.state === 'satisfied')
  expect(onOther(view.signals).map((s) => s.grade), `a new signal is raised on that question at the latest capture, with the grade INFO, read ${JSON.stringify(view.signals)}`).toEqual(['INFO'])
  const first = await moduleEvaluationOf(app, g.id, g.module, onControl, 1)
  expect(onOther(first.signals).map((s) => s.grade), 'the signal of the previous capture stays its own').toEqual(['INFO'])
})
