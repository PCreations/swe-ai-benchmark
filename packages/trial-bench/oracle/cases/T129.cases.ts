import type { Dsl, ModuleEvaluationDetail, ModuleEvaluationView, Practitioner, QuestionInput, SensorInput } from '../dsl'
import { test, expect, alias, judgedFrom, type Fixed } from '../fixed'
import {
  answerScoreIs,
  answerWith,
  choiceQuestion,
  closeAfter,
  collectionStatusIs,
  type Engine,
  type EngineControlPoint,
  engineFollowing,
  engineFollowingModules,
  engineRequest,
  fold,
  holds,
  libraryKey,
  moduleEvaluationOf,
  namedChoice,
  namesDay,
  numericQuestion,
  ownModule,
  ownObservable,
  ownSensor,
  ownSignalRule,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  programModule,
  programTeam,
  ruleOn,
  scoredSensor,
  signalsNaming,
  trialConducting,
} from './given'

// Each patient follows a template of its own (Europe/Paris, the organization's Timezone too) whose control point sits on the treatment
// infusion posed on X, each request's window opening at 10:00 that day (earlier when stated) and closing as given. The set-up runs at
// 08:00 on X - 3; the clock is then moved to the moments stated and the module's evaluation is opened from the evaluation list (T128) on a
// practitioner's device signed in afresh. Signals come from rules of their own (T108) on Sensors of their own, choices scored Never 0,
// Sometimes 1, Often 2 (T104).
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

async function following(dsl: Dsl, fixed: Fixed, points: (modules: string[]) => EngineControlPoint[], options: { count?: number; signedIn?: boolean } = {}): Promise<Engine> {
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowing(dsl, fixed, points, options)
  await pose(g.team.app, g.id, X)
  return g
}

/** As `following`, with these existing Modules. */
async function followingModules(dsl: Dsl, fixed: Fixed, modules: string[], close = 2): Promise<Engine> {
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowingModules(dsl, fixed, modules, (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(close) })) }], { signedIn: true })
  await pose(g.team.app, g.id, X)
  return g
}

interface Read {
  app: Practitioner
  view: ModuleEvaluationView
  detail: ModuleEvaluationDetail
}

/** At `instant`, on a device signed in afresh, the evaluation of `module` once `ready` holds, with its detail. */
async function readAt(dsl: Dsl, fixed: Fixed, g: Engine, instant: string, module: string, ready: (v: ModuleEvaluationView) => boolean = () => true): Promise<Read> {
  await fixed.clock.set(instant)
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  const view = await moduleEvaluationOf(app, g.id, module, ready)
  const detail = await app.moduleEvaluationDetail()
  expect(detail, 'the detail of the module evaluation is read').not.toBeNull()
  return { app, view, detail: detail! }
}

/** A Sensor of its own provisioned with a key kept, so that it can be provisioned again (a new definition, T062) and published. */
async function keyedSensor(dsl: Dsl, label: string, questions: QuestionInput[]): Promise<SensorInput> {
  const input: SensorInput = {
    key: libraryKey(label),
    name: alias(label),
    technicalIdentifier: libraryKey(label),
    observable: await ownObservable(dsl),
    channel: 'pro',
    source: (await dsl.developer.sensorSources('pro'))[0],
    questions,
  }
  expect(await dsl.developer.provisionSensor(input), `the sensor ${input.name} is provisioned`).toBeNull()
  return input
}

const unansweredMarks = (view: ModuleEvaluationView) => view.answers.flatMap((s) => s.questions.map((q) => q.unanswered))

test('T129 AC1 The request of a module answered (by its due day)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { open: -2, close: closeAfter(2) })] }], { signedIn: true })
  await fixed.clock.set(at(-1))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(g.modules[0]), 'the patient answers before the due day').toBeNull()
  const { view, detail } = await readAt(dsl, fixed, g, at(1), g.modules[0], (v) => v.state === 'satisfied')
  expect(view.availableSince, `it reads when the module was made available, read ${JSON.stringify(view)}`).not.toBeNull()
  expect(namesDay(detail.dueOn, X), `its due day, read "${detail.dueOn}"`).toBe(true)
  expect(detail.expectedFor, 'the control point it is expected for').toBeTruthy()
  expect(namesDay(view.completedOn, plusDays(X, -1)), `its completion, read "${view.completedOn}"`).toBe(true)
  expect(view.expiredOn, 'and no expiry').toBeNull()
})

test('T129 AC1 The request of a module answered (after its due day)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(3) })] }], { signedIn: true })
  await fixed.clock.set(at(2))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(g.modules[0]), 'the patient answers after the due day').toBeNull()
  const { view, detail } = await readAt(dsl, fixed, g, at(4), g.modules[0], (v) => v.state !== 'late' && v.state !== 'awaited')
  expect(view.state, 'it reads the state satisfied late').toBe('satisfied late')
  expect(namesDay(detail.dueOn, X), `its due day, read "${detail.dueOn}"`).toBe(true)
  expect(namesDay(view.completedOn, plusDays(X, 2)), `its completion, read "${view.completedOn}"`).toBe(true)
})

test('T129 AC2 The request of a module left unanswered (expired)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(1) })] }])
  await fixed.clock.set(at(0))
  const { view, detail } = await readAt(dsl, fixed, g, at(3), g.modules[0], (v) => v.state === 'missed')
  expect([view.availableSince !== null, view.expiredOn !== null, view.neverMadeAvailable], `it reads when it was made available and its expiry, read ${JSON.stringify(view)}`).toEqual([true, true, false])
  expect(namesDay(view.expiredOn, plusDays(X, 1)), `its expiry at the moment its window closed, read "${view.expiredOn}"`).toBe(true)
  expect(namesDay(detail.dueOn, X), `its due day, read "${detail.dueOn}"`).toBe(true)
  const marks = unansweredMarks(view)
  expect(marks.length > 0 && marks.every((m) => m === 'no answer'), `each question reads that no answer came, read ${JSON.stringify(marks)}`).toBe(true)
})

test('T129 AC2 The request of a module left unanswered (never made available)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(1) })] }])
  const { view, detail } = await readAt(dsl, fixed, g, at(3), g.modules[0], (v) => v.state === 'missed')
  expect(view.neverMadeAvailable, 'it reads that it was never made available').toBe(true)
  expect([view.availableSince, view.expiredOn], 'neither when it was made available nor an expiry').toEqual([null, null])
  expect(namesDay(detail.dueOn, X), `its due day, read "${detail.dueOn}"`).toBe(true)
  const marks = unansweredMarks(view)
  expect(marks.length > 0 && marks.every((m) => m === 'no answer'), `each question reads that no answer came, read ${JSON.stringify(marks)}`).toBe(true)
})

test('T129 AC3 The request of a module late', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] }])
  await fixed.clock.set(at(0))
  const { view, detail } = await readAt(dsl, fixed, g, at(1), g.modules[0], (v) => v.state === 'late')
  expect(view.availableSince, 'it reads when it was made available').not.toBeNull()
  expect(namesDay(detail.dueOn, X), `its due day, read "${detail.dueOn}"`).toBe(true)
  expect(detail.expectedFor, 'the control point it is expected for').toBeTruthy()
  expect([view.completedOn, view.expiredOn], 'neither a completion nor an expiry').toEqual([null, null])
  const marks = unansweredMarks(view)
  expect(marks.length > 0 && marks.every((m) => m === 'awaiting answer'), `each question reads that an answer is awaited, read ${JSON.stringify(marks)}`).toBe(true)
})

test('T129 AC4 The request of a module not available yet', async ({ dsl, fixed }) => {
  judgedFrom('T130')
  test.setTimeout(300_000)
  // an upcoming module has no entry (T128): it is opened from its control point (T130), reached from the other module of that control
  // point, whose window opened two days earlier
  const g = await following(dsl, fixed, ([early, upcoming]) => [{ offset: 0, requests: [engineRequest(early, { open: -2, close: closeAfter(2) }), engineRequest(upcoming, { close: closeAfter(2) })] }], { count: 2 })
  const [early, upcoming] = g.modules
  const { app } = await readAt(dsl, fixed, g, at(-1), early)
  await app.openExpectedFor()
  await app.openControlPointModule(upcoming)
  const view = await app.moduleEvaluation()
  const detail = await app.moduleEvaluationDetail()
  expect(view?.state, `it reads the state upcoming, read ${JSON.stringify(view)}`).toBe('upcoming')
  expect(namesDay(detail?.opensOn, X), `the day its window opens, read "${detail?.opensOn}"`).toBe(true)
  expect(namesDay(detail?.dueOn, X), `its due day, read "${detail?.dueOn}"`).toBe(true)
  expect(detail?.expectedFor, 'the control point it is expected for').toBeTruthy()
  expect([view!.availableSince, view!.completedOn, view!.expiredOn], 'neither when it was made available, a completion nor an expiry').toEqual([null, null, null])
  const marks = unansweredMarks(view!)
  expect(marks.length > 0 && marks.every((m) => m === 'awaiting answer'), `each question reads that an answer is awaited, read ${JSON.stringify(marks)}`).toBe(true)
})

test('T129 AC5 The signals the module raised (the highest grade first)', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  // q1 and q2 raise SEVERE on "Often" (one rule), q3 raises EXTREME on "Often" (another rule): the module asks q1, q2, then q3
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea'), namedChoice('q2', 'Appetite'), namedChoice('q3', 'Fatigue')])
  const severe = ownSignalRule('Often severe', 'question', answerScoreIs('2'), 'SEVERE')
  const extreme = ownSignalRule('Often extreme', 'question', answerScoreIs('2'), 'EXTREME')
  await ruleOn(dsl, severe, [{ kind: 'question', sensor, question: 'q1' }, { kind: 'question', sensor, question: 'q2' }])
  await ruleOn(dsl, extreme, [{ kind: 'question', sensor, question: 'q3' }])
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Graded check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Often' }, { choose: 'Often' }, { choose: 'Often' }]), 'the patient answers Often three times').toBeNull()
  const { view, detail } = await readAt(dsl, fixed, g, at(0, '11:00'), module, (v) => v.signals.signals.length >= 3)
  expect(view.signals.signals.map((s) => s.grade), `the EXTREME one first, then the SEVERE ones, read ${JSON.stringify(view.signals)}`).toEqual(['EXTREME', 'SEVERE', 'SEVERE'])
  const questions = ['Fatigue', 'Nausea', 'Appetite']
  expect(
    view.signals.signals.map((s, i) => holds(s.raisedBy, sensor) && holds(s.raisedBy, questions[i])),
    `each names the sensor and the question, the SEVERE ones in the order of the module, read ${JSON.stringify(view.signals)}`,
  ).toEqual([true, true, true])
  expect(detail.signalTexts.every((t) => /\b2\b/.test(t)), `each reads the answer's score, read ${JSON.stringify(detail.signalTexts)}`).toBe(true)
  expect(view.signals.signals.map((s) => fold(s.rule ?? '')), 'the rule that raised it is at hand on each').toEqual([fold(extreme.name), fold(severe.name), fold(severe.name)])
})

test('T129 AC5 The signals the module raised (on the module and on its sensors)', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const first = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')], 'First check')
  const second = await scoredSensor(dsl, [namedChoice('q1', 'Appetite')], 'Second check')
  const module = await ownModule(dsl, [{ kind: 'question', sensor: first, required: true }, { kind: 'question', sensor: second, required: true }], { label: 'Graded check' })
  await ruleOn(dsl, ownSignalRule('Module fulfilled', 'module', collectionStatusIs('FULFILLED'), 'SEVERE'), [{ kind: 'module', module }])
  await ruleOn(dsl, ownSignalRule('Sensor fulfilled', 'sensor', collectionStatusIs('FULFILLED'), 'MODERATE'), [{ kind: 'sensor', sensor: first }, { kind: 'sensor', sensor: second }])
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Never' }, { choose: 'Never' }]), 'the patient answers').toBeNull()
  const { view } = await readAt(dsl, fixed, g, at(0, '11:00'), module, (v) => v.signals.signals.length >= 3)
  const onModule = view.signals.signals.filter((s) => s.element === 'module')
  expect(onModule.map((s) => [holds(s.raisedBy, module), s.grade]), `the module's signal reads the module and its grade, read ${JSON.stringify(view.signals)}`).toEqual([[true, 'SEVERE']])
  for (const sensor of [first, second]) {
    expect(signalsNaming(view.signals, sensor).map((s) => [s.element, s.grade]), `the signal of ${sensor} reads the sensor and its grade`).toEqual([['sensor', 'MODERATE']])
  }
})

test('T129 AC5 The signals the module raised (none raised, or no rule)', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  await ruleOn(dsl, ownSignalRule('Often severe', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor, question: 'q1' }])
  const watched = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Watched check' })
  const unwatched = await programModule(dsl, 'Unwatched check')
  const g = await followingModules(dsl, fixed, [watched, unwatched])
  await fixed.clock.set(at(0))
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(await answerWith(patient, watched, [{ choose: 'Never' }]), 'the watched module is answered, raising nothing').toBeNull()
  expect(await patient.answerQuestionnaire(unwatched), 'the module no rule watches is answered').toBeNull()
  const w = await readAt(dsl, fixed, g, at(0, '11:00'), watched, (v) => v.state === 'satisfied')
  expect(w.view.signals.state, `a module watched by a rule that raised nothing states that no signal was raised, read ${JSON.stringify(w.view.signals)}`).toBe('no signal raised')
  const u = await readAt(dsl, fixed, g, at(0, '11:00'), unwatched, (v) => v.state === 'satisfied')
  expect(u.view.signals.state, `a module no rule watches carries no signals at all, read ${JSON.stringify(u.view.signals)}`).toBe('nothing')
})

test('T129 AC6 The answers, skipped and unasked questions included', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // Sensor A: a choice, a follow-up asked unless "Never", an optional number; Sensor B: a number in kg; Sensor C, asked only when A's
  // choice is "Often"; then the seeded "Other symptoms · 24 hours" (free text)
  const questionsA: QuestionInput[] = [
    choiceQuestion('q1'),
    choiceQuestion('q2', { internalName: 'Follow-up', condition: { source: 'q1', operator: 'not equals', values: ['never'] } }),
    numericQuestion('q3', { internalName: 'Optional weight', optional: true }),
  ]
  const sensorA = (await ownSensor(dsl, { label: 'Answers A', questions: questionsA })).name
  for (const q of ['q1', 'q2']) expect(await dsl.developer.setOptionScores(sensorA, q, [{ value: 'never', score: 0 }, { value: 'sometimes', score: 1 }, { value: 'often', score: 2 }])).toBeNull()
  const sensorB = (await ownSensor(dsl, { label: 'Answers B', questions: [numericQuestion('q1')] })).name
  const sensorC = (await ownSensor(dsl, { label: 'Answers C', questions: [choiceQuestion('q1')] })).name
  const module = await ownModule(dsl, [
    { kind: 'question', sensor: sensorA, required: true },
    { kind: 'question', sensor: sensorB, required: true },
    { kind: 'question', sensor: sensorC, required: true, condition: { source: { position: 0, question: 'q1' }, operator: 'equals', values: ['often'] } },
    { kind: 'question', sensor: 'Other symptoms · 24 hours', required: true },
  ], { label: 'Answers check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  const text = 'Dizzy after lunch, then a headache all afternoon'
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Never' }, 'skip', { values: ['72.5'] }, { text }]), 'the patient answers').toBeNull()
  const { app, view, detail } = await readAt(dsl, fixed, g, at(0, '11:00'), module, (v) => v.state === 'satisfied')
  const sections = detail.sensors
  expect(sections.map((s) => s.sensor).map(fold).map((n, i) => n.includes(fold([sensorA, sensorB, sensorC, 'Other symptoms'][i]))), `every sensor is listed in the order the module asks them, read ${JSON.stringify(sections.map((s) => s.sensor))}`).toEqual([true, true, true, true])
  const [lineChoice, lineFollowUp, lineOptional] = sections[0].questions
  expect([holds(lineChoice?.text, 'Never'), view.answers[0].questions[0]?.score], `the choice reads its answer and its score, read ${JSON.stringify(lineChoice)}`).toEqual([true, 0])
  expect([lineFollowUp?.unanswered, lineOptional?.unanswered], 'the follow-up question reads as not asked, the optional one as skipped').toEqual(['not asked', 'skipped'])
  const weight = sections[1].questions[0]?.text ?? ''
  expect([(weight.match(/72[.,]5/g) ?? []).length, /kg/i.test(weight)], `a number reads its score once, with its unit, read "${weight}"`).toEqual([1, true])
  expect([sections[2].notAsked, sections[2].questions], 'the sensor its condition left out reads as not asked, without its questions').toEqual([true, []])
  expect(holds(sections[3].questions[0]?.text, text), `the free text reads in full under its question, read ${JSON.stringify(sections[3].questions)}`).toBe(true)
  const shown = await app.sensorAnswersShown(sensorA)
  await app.toggleSensorAnswers(sensorA)
  expect(await app.sensorAnswersShown(sensorA), 'I can fold (or unfold) the answers').toBe(!shown)
  await app.toggleSensorAnswers(sensorA)
  expect(await app.sensorAnswersShown(sensorA), 'and unfold (or fold) them again').toBe(shown)
})

test('T129 AC7 The answers and sensors that raised a signal are marked', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // Sensor A: q1 graded EXTREME on "Often" and raising EXTREME on it; q2 graded SEVERE on "Often", no rule. Sensors B and C raise a
  // sensor signal once fulfilled.
  const sensorA = await scoredSensor(dsl, [namedChoice('q1', 'Nausea'), namedChoice('q2', 'Appetite')], 'Marked check')
  expect(await dsl.developer.setOptionGrades(sensorA, 'q1', [{ value: 'often', grade: 'EXTREME' }])).toBeNull()
  expect(await dsl.developer.setOptionGrades(sensorA, 'q2', [{ value: 'often', grade: 'SEVERE' }])).toBeNull()
  await ruleOn(dsl, ownSignalRule('Often extreme', 'question', answerScoreIs('2'), 'EXTREME'), [{ kind: 'question', sensor: sensorA, question: 'q1' }])
  const sensorB = await scoredSensor(dsl, [namedChoice('q1', 'Sleep')], 'Second check')
  const sensorC = await scoredSensor(dsl, [namedChoice('q1', 'Mood')], 'Third check')
  await ruleOn(dsl, ownSignalRule('Sensor fulfilled', 'sensor', collectionStatusIs('FULFILLED'), 'MODERATE'), [{ kind: 'sensor', sensor: sensorB }, { kind: 'sensor', sensor: sensorC }])
  const module = await ownModule(dsl, [sensorA, sensorB, sensorC].map((sensor) => ({ kind: 'question' as const, sensor, required: true })), { label: 'Marked check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Often' }, { choose: 'Often' }, { choose: 'Never' }, { choose: 'Never' }]), 'the patient answers').toBeNull()
  const { detail } = await readAt(dsl, fixed, g, at(0, '11:00'), module, (v) => v.signals.signals.length >= 3)
  const [s1, s2, s3] = detail.sensors
  expect([s1.questions[0]?.grade, s1.questions[0]?.marks], `the answer graded EXTREME is marked with one signal, graded EXTREME, read ${JSON.stringify(s1.questions[0])}`).toEqual(['EXTREME', ['EXTREME']])
  expect([s1.questions[1]?.grade, s1.questions[1]?.marks], `the answer no rule flagged carries no mark, its grade alone telling its severity, read ${JSON.stringify(s1.questions[1])}`).toEqual(['SEVERE', []])
  for (const s of [s2, s3]) {
    expect(s.marks.length, `the row of ${s.sensor} is marked, read ${JSON.stringify(s)}`).toBe(1)
    expect(s.questions.flatMap((q) => q.marks), 'the lines of its questions are not').toEqual([])
  }
})

test('T129 AC8 A view reads its names as the catalogue last published them (no name for the practitioner)', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const wording = 'How often did you feel restless?'
  const sensor = (await ownSensor(dsl, { label: 'Unnamed check', questions: [choiceQuestion('q1', { internalName: wording, wording })] })).name
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Unnamed check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Never' }]), 'the patient answers').toBeNull()
  const { detail } = await readAt(dsl, fixed, g, at(0, '11:00'), module, (v) => v.state === 'satisfied')
  expect(fold(detail.sensors[0]?.sensor ?? ''), 'the sensor reads its own name').toBe(fold(sensor))
  expect(fold(detail.sensors[0]?.questions[0]?.question ?? ''), 'the question reads its patient wording').toBe(fold(wording))
})

test('T129 AC8 A view reads its names as the catalogue last published them (the latest published module name)', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const plain = await programModule(dsl, 'Wellbeing base')
  const blocks = (await dsl.developer.module(plain))!.blocks.map((b) => ({ kind: 'question' as const, sensor: b.sensor!, required: true }))
  const key = libraryKey('Wellbeing check')
  const input = { key, name: alias('Wellbeing check · early signs of relapse'), technicalIdentifier: key, channel: 'pro' as const, blocks }
  expect(await dsl.developer.provisionModule(input)).toBeNull()
  const g = await followingModules(dsl, fixed, [input.name])
  await fixed.clock.set(at(0))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(input.name), 'the patient answers the module').toBeNull()
  const published = alias('Wellbeing check')
  expect(await dsl.developer.provisionModule({ ...input, practitionerName: published })).toBeNull()
  await dsl.developer.publishModuleRevision(input.name, 'Dr Ada Lovelace')
  expect(await dsl.developer.provisionModule({ ...input, practitionerName: alias('Wellbeing draft') }), 'a later draft renames it, not published').toBeNull()
  await fixed.clock.set(at(0, '11:00'))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openEvaluations()
  await app.openModuleEvaluation(published)
  const view = await app.moduleEvaluation()
  expect(fold(view?.title ?? ''), `its title reads the name of its latest published revision, read "${view?.title}"`).toBe(fold(published))
})

test('T129 AC8 A view reads its names as the catalogue last published them (the question name the latest sensor revision gives)', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const question = choiceQuestion('q1', { internalName: 'Tension', wording: 'How tense or nervous did you feel?' })
  const sensor = await keyedSensor(dsl, 'Wellbeing check · item 2 · tension or nervousness', [question])
  await dsl.developer.publishSensorRevision(sensor.name, 'Dr Ada Lovelace')
  const module = await ownModule(dsl, [{ kind: 'question', sensor: sensor.name, required: true }], { label: 'Wellbeing check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Never' }]), 'the patient answers').toBeNull()
  const nervousness = alias('Nervousness')
  expect(await dsl.developer.provisionSensor({ ...sensor, questions: [{ ...question, practitionerName: nervousness }] }), 'the question is given "Nervousness" as its name for the practitioner').toBeNull()
  await dsl.developer.publishSensorRevision(sensor.name, 'Dr Ada Lovelace')
  const { detail } = await readAt(dsl, fixed, g, at(0, '11:00'), module, (v) => v.state === 'satisfied')
  expect(fold(detail.sensors[0]?.questions[0]?.question ?? ''), 'the module still pinning the earlier revision, the question reads the name the latest published revision gives').toBe(fold(nervousness))
})

test('T129 AC8 A view reads its names as the catalogue last published them (a question the latest revision no longer holds)', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const kept = choiceQuestion('q1', { internalName: 'Kept question' })
  const dropped = choiceQuestion('q2', { internalName: alias('Dropped question') })
  const sensor = await keyedSensor(dsl, 'Revised check', [kept, dropped])
  await dsl.developer.publishSensorRevision(sensor.name, 'Dr Ada Lovelace')
  const module = await ownModule(dsl, [{ kind: 'question', sensor: sensor.name, required: true }], { label: 'Revised check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, [{ choose: 'Never' }, { choose: 'Often' }]), 'the patient answers both questions').toBeNull()
  expect(await dsl.developer.provisionSensor({ ...sensor, questions: [kept] }), 'the next definition no longer holds the second question').toBeNull()
  await dsl.developer.publishSensorRevision(sensor.name, 'Dr Ada Lovelace')
  const { detail } = await readAt(dsl, fixed, g, at(0, '11:00'), module, (v) => v.state === 'satisfied')
  const names = detail.sensors.flatMap((x) => x.questions.map((q) => fold(q.question)))
  expect(names, `the answer reads under its name in the revision the patient answered, read ${JSON.stringify(names)}`).toContain(fold(dropped.internalName))
})

test('T129 AC9 Selecting another module starts a fresh way back', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) }], { count: 2 })
  const [first, other] = g.modules
  const { app } = await readAt(dsl, fixed, g, at(0), first)
  await app.openModuleEvaluation(other)
  const panel = await app.evaluationSidePanel()
  expect([panel?.kind, fold(panel?.title ?? '')], 'the other module opens').toEqual(['module', fold(other)])
  expect(panel!.backOffered, 'with nothing to go back to').toBe(false)
})

test('T129 AC9 Selecting another module starts a fresh way back (after going to the control point)', async ({ dsl, fixed }) => {
  judgedFrom('T130')
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) }], { count: 2 })
  const [first, other] = g.modules
  const { app } = await readAt(dsl, fixed, g, at(0), first)
  await app.openExpectedFor()
  expect((await app.evaluationSidePanel())?.kind, 'precondition: the control point is open').toBe('control point')
  await app.openModuleEvaluation(other)
  const panel = await app.evaluationSidePanel()
  expect([panel?.kind, panel?.backOffered], 'selected from the list, the other module opens with nothing to go back to').toEqual(['module', false])
})

test('T129 AC10 Error when consulting a module of a patient outside my scope', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] }])
  const { app } = await readAt(dsl, fixed, g, at(0), g.modules[0])
  const address = await app.retainSidePanelAddress()
  expect((await app.requestSidePanelContent(address)).returned, 'precondition: within reach, the module is read').toBe(true)
  const outsider: Practitioner = (await programTeam(dsl, fixed, (await trialConducting(dsl, ['Other follow-up'], 'BOREAL-1')).trial, { on: dsl.device(alias('outsider')).practitioner })).app
  const unknown = await outsider.requestSidePanelContent(await app.unknownSidePanelAddress())
  expect(unknown.error, 'precondition: an unknown identifier is refused').toBeTruthy()
  const read = await outsider.requestSidePanelContent(address)
  expect(read.returned, 'the module is not returned').toBe(false)
  expect(fold(read.error ?? ''), `an error is returned, the same as for an identifier that does not exist ("${unknown.error}"), read "${read.error}"`).toBe(fold(unknown.error ?? ''))
})

// not observable: T129 AC11 (Error when a module's evaluation cannot be read) - a failure to read an evaluation cannot be provoked from
// outside the product
