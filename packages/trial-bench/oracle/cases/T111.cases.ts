import type { Dsl, EvaluationSignal, LibrarySignalRule, ModuleEvaluationView, QuestionInput, SignalClause } from '../dsl'
import { test, expect, judgedFrom, type Fixed } from '../fixed'
import { GRADED_QUESTIONS, PRESENCE_QUESTIONS, SEEDED_COMPOSITIONS } from './catalogue'
import {
  type AnswerStep,
  answerWith,
  closeAfter,
  engineFollowingModules,
  engineRequest,
  fold,
  moduleEvaluationOf,
  namedChoice,
  ownModule,
  ownQuestionnaire,
  ownSensor,
  PAIN_24H,
  painQuestion,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
} from './given'

// The rules are provisioned by the seed and read back through the developer operation the ticket states (AC1). The signals an answer
// raises are first shown by a module's evaluation (T129: its "Signals raised", each reading what raised it - the Sensor and the question -
// and its grade): AC2 to AC8 are judged from it. The questions under test are those of the seeded Sensor "General pain · 24 hours"
// (frequency, severity, interference on the graded scales, published numbers 0 to 4, each carrying `graded-appearance` from the seed),
// composed in Modules of their own; the seeded Sensor and rules are never changed. Severity and interference are posed only when frequency
// is not "Never". Windows open at 10:00 (Europe/Paris) on each control point day and close one day after it; captures are three days apart.
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

const FREQUENCY = ['Never', 'Rarely', 'Occasionally', 'Frequently', 'Almost constantly']
const SEVERITY = ['None', 'Mild', 'Moderate', 'Severe', 'Very severe']
const INTERFERENCE = ['Not at all', 'A little bit', 'Somewhat', 'Quite a bit', 'Very much']

/** The answer steps to "General pain · 24 hours" scoring frequency `f`, then (when f > 0) severity `s` and interference `i`. */
function pain(f: number, s = 0, i = 0): AnswerStep[] {
  return f === 0 ? [{ choose: FREQUENCY[0] }] : [{ choose: FREQUENCY[f] }, { choose: SEVERITY[s] }, { choose: INTERFERENCE[i] }]
}

/** The signals of the evaluation raised on the pain question `id` (its line read by its name or its wording). */
function on(view: ModuleEvaluationView, id: 'frequency' | 'severity' | 'interference'): EvaluationSignal[] {
  return view.signals.signals.filter((s) => painQuestion(id).some((name) => fold(s.raisedBy).includes(fold(name))))
}

const grades = (view: ModuleEvaluationView, id: 'frequency' | 'severity' | 'interference') => on(view, id).map((s) => s.grade)

interface Timeline {
  team: string
  id: string
  email: string
  modules: string[]
}

/**
 * A signed-in patient following a template of its own whose control points, on days 0, 3, 6... of the infusion posed on X, request these
 * Modules in turn (each window opening at 10:00 that day and closing one day after it). The clock is left at the set-up time.
 */
async function timeline(dsl: Dsl, fixed: Fixed, modules: string[]): Promise<Timeline> {
  await fixed.clock.set(at(-3, '08:00'))
  const unique = [...new Set(modules)]
  const g = await engineFollowingModules(
    dsl,
    fixed,
    unique,
    () => modules.map((m, k) => ({ offset: 3 * k, requests: [engineRequest(m, { close: closeAfter(1) })] })),
    { signedIn: true },
  )
  await pose(g.team.app, g.id, X)
  return { team: g.team.email, id: g.id, email: g.email!, modules }
}

/** A Module of its own composing the seeded "General pain · 24 hours". */
const painModule = (dsl: Dsl, label = 'Pain check') => ownModule(dsl, [{ kind: 'question', sensor: PAIN_24H, required: true }], { label })

/** On day 3k, the patient (on a new device) answers the questionnaire of `module` with `steps`. */
async function answerOn(dsl: Dsl, fixed: Fixed, t: Timeline, k: number, module: string, steps: AnswerStep[]): Promise<void> {
  await fixed.clock.set(at(3 * k))
  expect(await answerWith(await patientOnNewDevice(dsl, t.email), module, steps), `the patient answers ${module} on day ${3 * k}`).toBeNull()
}

/** The latest evaluation of `module` (first entry of the list), once a signal is listed on the pain question `control`. */
async function latest(dsl: Dsl, t: { team: string; id: string }, module: string, control: 'frequency' | 'severity' | 'interference'): Promise<ModuleEvaluationView> {
  return moduleEvaluationOf(await practitionerOnNewDevice(dsl, t.team), t.id, module, (v) => on(v, control).length > 0)
}

const clauseText = (c: SignalClause) => `${c.conditions.map((k) => `${k.source}·${k.attribute}·${k.period}·${k.operator}·${k.value ?? ''}`).join(' & ')} => ${c.raise}`
const isCurrentGrade = (c: SignalClause, grade: string) =>
  c.conditions.some((k) => fold(k.source) === 'answer' && fold(k.attribute) === 'grade' && fold(k.period) === 'current capture' && fold(k.operator) === 'is' && fold(k.value ?? '') === fold(grade))
const readsPrevious = (c: SignalClause) => c.conditions.some((k) => fold(k.period) === fold('1 capture ago'))

function expectThresholdHead(rule: LibrarySignalRule): void {
  const read = rule.clauses.map(clauseText)
  expect(rule.clauses.slice(0, 2).map((c) => c.raise), `${rule.key}: clauses 1 and 2 raise EXTREME then SEVERE, read ${JSON.stringify(read)}`).toEqual(['EXTREME', 'SEVERE'])
  expect(isCurrentGrade(rule.clauses[0], 'EXTREME') && !readsPrevious(rule.clauses[0]), `${rule.key}: clause 1 reads the current grade EXTREME only, read ${read[0]}`).toBe(true)
  expect(isCurrentGrade(rule.clauses[1], 'SEVERE') && !readsPrevious(rule.clauses[1]), `${rule.key}: clause 2 reads the current grade SEVERE only, read ${read[1]}`).toBe(true)
}

test('T111 AC1 The seeded rules are provisioned as the catalogue states', async ({ dsl, fixed }) => {
  const appearance = await dsl.developer.signalRule('graded-appearance')
  expect(appearance, '"Graded symptom · appearance or worsening" exists').not.toBeNull()
  fixed.text.same(appearance!.name, 'Graded symptom · appearance or worsening')
  expect(appearance!.covers, 'it covers graded-0-4').toBe('graded-0-4')
  fixed.text.same(
    appearance!.description,
    "Raises the answer's grade on a severe or extreme answer. Raises MODERATE on a moderate answer when the previous capture read NONE or had no answer. A normal answer, and a moderate one that follows a normal or moderate one, raise nothing.",
  )
  expectThresholdHead(appearance!)
  // the third case (current MODERATE, previous NONE or not filled) may be written as one clause or as one clause per previous reading
  const rest = appearance!.clauses.slice(2)
  expect(rest.length, `clause 3 follows, read ${JSON.stringify(appearance!.clauses.map(clauseText))}`).toBeGreaterThan(0)
  for (const c of rest) {
    expect([c.raise, isCurrentGrade(c, 'MODERATE'), readsPrevious(c)], `clause 3 raises MODERATE on a current MODERATE according to the previous answer, read ${clauseText(c)}`).toEqual(['MODERATE', true, true])
  }

  const threshold = await dsl.developer.signalRule('graded-threshold')
  expect(threshold, '"Graded symptom · threshold" exists').not.toBeNull()
  fixed.text.same(threshold!.name, 'Graded symptom · threshold')
  expect(threshold!.covers, 'it covers graded-0-4').toBe('graded-0-4')
  fixed.text.same(threshold!.description, "Raises the answer's grade on a moderate, severe or extreme answer, whatever the previous capture read. Any other answer raises nothing. Attached to no question.")
  expectThresholdHead(threshold!)
  expect(threshold!.clauses.length, `three clauses, read ${JSON.stringify(threshold!.clauses.map(clauseText))}`).toBe(3)
  expect([threshold!.clauses[2].raise, isCurrentGrade(threshold!.clauses[2], 'MODERATE'), readsPrevious(threshold!.clauses[2])], 'clause 3 raises MODERATE on a current MODERATE, the previous grade ignored').toEqual(['MODERATE', true, false])

  const key = (e: { sensor: string; question: string }) => `${fold(e.sensor)} / ${fold(e.question)}`
  // scenarios may associate the seeded rule with questions of their own Sensors (T111 AC4): only the seeded Sensors are compared
  const seeded = new Set(SEEDED_COMPOSITIONS.flatMap((c) => c.blocks.map((b) => fold(b.sensor))))
  const attached = (await dsl.developer.signalRuleAssociations('graded-appearance')).filter((e) => e.kind === 'module' || seeded.has(fold(e.sensor)))
  const questions = attached.flatMap((e) => (e.kind === 'question' ? [key(e)] : []))
  expect(attached.length, `graded-appearance is associated with no seeded Sensor or Module, only questions, read ${JSON.stringify(attached)}`).toBe(questions.length)
  expect(questions.sort(), 'graded-appearance is attached to exactly the 62 graded questions of Symptom questionnaire A and B').toEqual(GRADED_QUESTIONS.map(key).sort())
  expect(await dsl.developer.signalRuleAssociations('graded-threshold'), 'graded-threshold is attached to no question').toEqual([])
  for (const q of PRESENCE_QUESTIONS) {
    expect(await dsl.developer.signalRulesOn({ kind: 'question', ...q }), `the presence question of ${q.sensor} carries no signal rule`).toEqual([])
  }
})

test('T111 AC2 Raise a signal on a score of 2 after a score of 0', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  const m = await painModule(dsl)
  const t = await timeline(dsl, fixed, [m, m])
  await answerOn(dsl, fixed, t, 0, m, pain(0))
  // frequency 2 after 0; severity 3 is the control showing the capture was evaluated
  await answerOn(dsl, fixed, t, 1, m, pain(2, 3, 0))
  const view = await latest(dsl, t, m, 'severity')
  expect(grades(view, 'frequency'), `a signal is raised on frequency, with the grade MODERATE, read ${JSON.stringify(view.signals)}`).toEqual(['MODERATE'])
})

test('T111 AC3 A first answer counts the previous one as not filled', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const g = await ownQuestionnaire(dsl, fixed, [PAIN_24H], { anchorDay: X, at: at(0), label: 'Pain check' })
  expect(await answerWith(g.patientApp, g.module, pain(2, 0, 3)), "the patient's first answer in this Module scores 2 on frequency").toBeNull()
  const view = await latest(dsl, { team: g.team.email, id: g.id }, g.module, 'interference')
  expect(grades(view, 'frequency'), `a signal is raised on frequency, with the grade MODERATE, read ${JSON.stringify(view.signals)}`).toEqual(['MODERATE'])
})

test('T111 AC4 A previous answer skipped or not posed reads NONE (not posed)', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  const m = await painModule(dsl)
  const t = await timeline(dsl, fixed, [m, m])
  // frequency "Never": severity is not posed in the last capture answered
  await answerOn(dsl, fixed, t, 0, m, pain(0))
  await answerOn(dsl, fixed, t, 1, m, pain(1, 2, 4))
  const view = await latest(dsl, t, m, 'interference')
  expect(grades(view, 'severity'), `a signal is raised on severity, with the grade MODERATE, read ${JSON.stringify(view.signals)}`).toEqual(['MODERATE'])
})

test('T111 AC4 A previous answer skipped or not posed reads NONE (skipped)', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  // every question of the seeded Sensors is required: an optional graded question of its own (on the seeded severity scale, carrying
  // graded-appearance) stands for a skipped one, after a required graded question carrying it too (the control)
  const graded = (id: string, name: string, optional: boolean): QuestionInput => ({
    id,
    internalName: name,
    practitionerName: name,
    wording: `How severe was your ${name.toLowerCase()} at its worst?`,
    format: { kind: 'single choice', options: [], presentation: 'vertical list' },
    scale: 'Graded symptom · Severity',
    optional,
  })
  const sensor = (await ownSensor(dsl, { label: 'Graded check', observable: 'General pain', questions: [graded('first', 'Tiredness', false), graded('q2', 'Cramps', true)] })).name
  for (const question of ['first', 'q2']) expect(await dsl.developer.associateSignalRule('graded-appearance', { kind: 'question', sensor, question }), `graded-appearance is associated with ${question}`).toBeNull()
  const m = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Cramps check' })
  const t = await timeline(dsl, fixed, [m, m])
  await answerOn(dsl, fixed, t, 0, m, [{ choose: 'None' }, 'skip'])
  await answerOn(dsl, fixed, t, 1, m, [{ choose: 'Severe' }, { choose: 'Moderate' }])
  const view = await moduleEvaluationOf(await practitionerOnNewDevice(dsl, t.team), t.id, m, (v) => v.signals.signals.some((s) => fold(s.raisedBy).includes('tiredness')))
  const cramps = view.signals.signals.filter((s) => fold(s.raisedBy).includes('cramps')).map((s) => s.grade)
  expect(cramps, `a signal is raised on the question skipped at the previous capture, with the grade MODERATE, read ${JSON.stringify(view.signals)}`).toEqual(['MODERATE'])
})

test('T111 AC5 Expired and missed captures are ignored when reading the previous answer', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  const m = await painModule(dsl)
  const t = await timeline(dsl, fixed, [m, m, m])
  await answerOn(dsl, fixed, t, 0, m, pain(1))
  // the capture of day 3 is left unanswered: its window closes, it expires
  await answerOn(dsl, fixed, t, 2, m, pain(2, 3, 0))
  const view = await latest(dsl, t, m, 'severity')
  expect(grades(view, 'frequency'), `no signal is raised on frequency, the previous answer read being the 1 of day 0, read ${JSON.stringify(view.signals)}`).toEqual([])
  // not observable: the "missed" variant - a capture whose window closes before it could become available cannot be built from outside
  // for a Module the patient keeps answering in between
})

test('T111 AC6 The previous answer is read in the same Module', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  const mine = await painModule(dsl, 'Pain check')
  const other = await painModule(dsl, 'Pain review')
  const t = await timeline(dsl, fixed, [mine, other, mine])
  await answerOn(dsl, fixed, t, 0, mine, pain(0))
  await answerOn(dsl, fixed, t, 1, other, pain(2))
  await answerOn(dsl, fixed, t, 2, mine, pain(2, 3, 0))
  const view = await latest(dsl, t, mine, 'severity')
  expect(grades(view, 'frequency'), `the previous answer is the 0 of this Module: a MODERATE signal is raised on frequency, read ${JSON.stringify(view.signals)}`).toEqual(['MODERATE'])
})

test('T111 AC7 Raise a signal on a score of 3 or 4, whatever the previous answer', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  const m = await painModule(dsl)
  const t = await timeline(dsl, fixed, [m, m])
  // previous answers filled and above 0, so that only the grade decides
  await answerOn(dsl, fixed, t, 0, m, pain(3, 4, 2))
  await answerOn(dsl, fixed, t, 1, m, pain(3, 4, 0))
  const view = await latest(dsl, t, m, 'severity')
  expect(grades(view, 'frequency'), `a score of 3 raises SEVERE, read ${JSON.stringify(view.signals)}`).toEqual(['SEVERE'])
  expect(grades(view, 'severity'), 'a score of 4 raises EXTREME').toEqual(['EXTREME'])
})

test('T111 AC8 Raise no signal on any other answer (scores 0 and 1)', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(240_000)
  const g = await ownQuestionnaire(dsl, fixed, [PAIN_24H], { anchorDay: X, at: at(0), label: 'Pain check' })
  expect(await answerWith(g.patientApp, g.module, pain(1, 0, 4)), 'the patient answers frequency 1, severity 0 and interference 4 (the control)').toBeNull()
  const view = await latest(dsl, { team: g.team.email, id: g.id }, g.module, 'interference')
  expect([grades(view, 'frequency'), grades(view, 'severity')], `scores 1 and 0 raise no signal, read ${JSON.stringify(view.signals)}`).toEqual([[], []])
})

test('T111 AC8 Raise no signal on any other answer (2 after a filled answer other than 0)', async ({ dsl, fixed }) => {
  judgedFrom('T129')
  test.setTimeout(300_000)
  const m = await painModule(dsl)
  const t = await timeline(dsl, fixed, [m, m])
  await answerOn(dsl, fixed, t, 0, m, pain(1))
  await answerOn(dsl, fixed, t, 1, m, pain(2, 3, 0))
  const view = await latest(dsl, t, m, 'severity')
  expect(grades(view, 'frequency'), `a score of 2 after a filled 1 raises no signal, read ${JSON.stringify(view.signals)}`).toEqual([])
})
