import type { AnswerEvaluationView, Dsl, Practitioner, QuestionInput } from '../dsl'
import { test, expect, alias, type Fixed } from '../fixed'
import {
  answerEvaluationOf,
  answeringPatient,
  answerWith,
  choiceQuestion,
  closeAfter,
  compact,
  editPractitioner,
  type Engine,
  engineFollowing,
  engineFollowingModules,
  engineRequest,
  fold,
  holds,
  moduleEvaluationOf,
  namedChoice,
  ownModule,
  ownSensor,
  PAIN_24H,
  PAIN_WORDINGS,
  painQuestion,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  programTeam,
  scoreChoice,
  scoredSensor,
  trialConducting,
} from './given'

// Each patient follows a template of its own (Europe/Paris, the organization's Timezone too) whose control point sits on the treatment
// infusion posed on X, each request's window opening at 10:00 that day and closing two days after it (as stated otherwise). The set-up runs
// at 08:00 on X - 3; the patient answers on X at 10:05 on a new device, and the answer is opened from the module's evaluation (T129) or a
// sensor's result (T131) on a practitioner's device signed in afresh at 11:00. Sensors are of their own, choices "Never", "Sometimes",
// "Often" scored 0, 1 and 2 (T104) unless stated; the seeded Sensors read as catalogue §2 to §6 state them.
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)
const ENGLISH = 'English (United Kingdom)'

/** A signed-in patient following these existing Modules on X. */
async function followingModules(dsl: Dsl, fixed: Fixed, modules: string[]): Promise<Engine> {
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowingModules(dsl, fixed, modules, (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) }], { signedIn: true })
  await pose(g.team.app, g.id, X)
  return g
}

/** A Module of its own composing these Sensors, a patient following it who answers it with `steps` on X; the clock then at 11:00. */
async function answered(dsl: Dsl, fixed: Fixed, sensors: string[], steps: Parameters<typeof answerWith>[2]): Promise<Engine & { module: string }> {
  const module = await ownModule(dsl, sensors.map((sensor) => ({ kind: 'question' as const, sensor, required: true })), { label: 'Answer check' })
  const g = await followingModules(dsl, fixed, [module])
  await fixed.clock.set(at(0))
  expect(await answerWith(await patientOnNewDevice(dsl, g.email!), module, steps), 'the patient answers').toBeNull()
  await fixed.clock.set(at(0, '11:00'))
  return { ...g, module }
}

/** On a device signed in afresh, the answer to the question reading one of `names` in `module`, once `ready` holds for it. */
async function answerOf(dsl: Dsl, g: Engine, module: string, names: string[], ready: (v: AnswerEvaluationView) => boolean = () => true): Promise<{ app: Practitioner; view: AnswerEvaluationView }> {
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  const view = await answerEvaluationOf(app, g.id, module, names, ready)
  return { app, view }
}

const settled = (v: AnswerEvaluationView) => v.options.length > 0 || v.given !== null || v.unanswered !== null || v.score !== null

test('T132 AC1 An answer on the scale of its question (five options)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // the seeded "General pain · 24 hours" (graded-appearance, T111): "Frequently" (3) on its frequency raises SEVERE
  const g = await answered(dsl, fixed, [PAIN_24H], [{ choose: 'Frequently' }, { choose: 'None' }, { choose: 'Not at all' }])
  const { app, view } = await answerOf(dsl, g, g.module, painQuestion('frequency'), (v) => v.options.length > 0 && v.signals.state !== 'nothing')
  expect(holds(view.question, PAIN_WORDINGS.frequency), `the question reads as the patient read it, read "${view.question}"`).toBe(true)
  expect(
    view.options.map((o) => [o.label, o.score, o.grade]),
    `the five options read with their score and their grade, read ${JSON.stringify(view.options)}`,
  ).toEqual([
    ['Never', 0, 'NONE'],
    ['Rarely', 1, 'NORMAL'],
    ['Occasionally', 2, 'MODERATE'],
    ['Frequently', 3, 'SEVERE'],
    ['Almost constantly', 4, 'EXTREME'],
  ])
  expect(view.options.filter((o) => o.chosen).map((o) => o.label), "the patient's choice identified").toEqual(['Frequently'])
  expect(view.signals.signals.map((s) => [painQuestion('frequency').some((n) => holds(s.raisedBy, n)), s.grade]), `its signal reads the question, read ${JSON.stringify(view.signals)}`).toEqual([[true, 'SEVERE']])
  const detail = await app.answerEvaluationDetail()
  expect(detail?.signalTexts.length === 1 && /\b3\b/.test(detail.signalTexts[0]), `with the answer's score, read ${JSON.stringify(detail?.signalTexts)}`).toBe(true)
})

test('T132 AC1 An answer on the scale of its question (yes or no)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const fever: QuestionInput = { id: 'q1', internalName: 'Fever q1', practitionerName: 'Fever', wording: 'Did you have a fever?', format: { kind: 'yes / no' } }
  const sensor = (await ownSensor(dsl, { label: 'Fever check', questions: [fever] })).name
  const g = await answered(dsl, fixed, [sensor], [{ choose: 'Yes' }])
  await editPractitioner(dsl, g.team.email, { favoriteLanguage: ENGLISH })
  const { view } = await answerOf(dsl, g, g.module, ['Fever'], (v) => v.options.length > 0)
  expect(view.options.map((o) => fold(o.label)).sort(), `my language being English, the yes and the no read in it, read ${JSON.stringify(view.options)}`).toEqual(['no', 'yes'])
  expect(view.options.filter((o) => o.chosen).map((o) => fold(o.label)), "the patient's choice identified").toEqual(['yes'])
})

test('T132 AC1 An answer on the scale of its question (several choices)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const where: QuestionInput = {
    id: 'q1',
    internalName: 'Where q1',
    practitionerName: 'Pain location',
    wording: 'Where did you have pain?',
    format: { kind: 'multiple choice', options: ['Head', 'Back', 'Legs', 'Arms'].map((label) => ({ label, value: label.toLowerCase() })), presentation: 'vertical list' },
  }
  const sensor = (await ownSensor(dsl, { label: 'Location check', questions: [where] })).name
  const g = await answered(dsl, fixed, [sensor], [[{ toggle: 'Back' }, { toggle: 'Arms' }]])
  const { view } = await answerOf(dsl, g, g.module, ['Pain location'], (v) => v.options.length > 0)
  expect(view.options.map((o) => [o.label, o.chosen]), `the four options read, the patient's two choices identified, read ${JSON.stringify(view.options)}`).toEqual([
    ['Head', false],
    ['Back', true],
    ['Legs', false],
    ['Arms', true],
  ])
})

test('T132 AC2 An answer to a question without options (blood pressure and body temperature)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // the seeded Vital signs: body temperature, blood pressure, then three optional measures left unanswered
  const g = await answeringPatient(dsl, fixed, { module: 'Vital signs' }, { anchorDay: X, at: at(0) })
  expect(await answerWith(g.patientApp, g.module, [{ values: ['98.4'] }, { values: ['127', '79'] }, 'skip', 'skip', 'nothing']), 'the patient answers').toBeNull()
  await fixed.clock.set(at(0, '11:00'))
  const pressure = await answerOf(dsl, g, g.module, ['Blood pressure', 'What is your blood pressure?'], settled)
  expect(compact(pressure.view.given), `the blood pressure reads "127/79", read "${pressure.view.given}"`).toBe('127/79')
  expect([pressure.view.options, (await pressure.app.answerEvaluationDetail())?.bands], 'without a scale').toEqual([[], []])
  const temperature = await answerOf(dsl, g, g.module, ['Body temperature', 'What is your body temperature?'], settled)
  expect(compact(temperature.view.given), `the body temperature reads "98.4 °F", its unit symbol included, read "${temperature.view.given}"`).toBe(compact('98.4 °F'))
  const detail = await temperature.app.answerEvaluationDetail()
  expect([temperature.view.options, detail?.bands], 'without a scale').toEqual([[], []])
  expect((detail?.answerText.match(/98[.,]4/g) ?? []).length, `a number, it reads its score once, with no label repeating it beside, read "${detail?.answerText}"`).toBe(1)
})

test('T132 AC2 An answer to a question without options (a number graded by bands)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const level: QuestionInput = {
    id: 'q1',
    internalName: 'Level q1',
    practitionerName: 'Swelling',
    wording: 'How much did your ankle swell, in centimetres?',
    format: { kind: 'numeric value', field: { label: null, unit: 'cm', decimals: 0, min: 0, max: 10 }, presentation: 'free entry' },
  }
  const sensor = (await ownSensor(dsl, { label: 'Banded check', questions: [level] })).name
  for (const band of [{ min: 0, max: 3, grade: 'NORMAL' as const }, { min: 4, max: 6, grade: 'MODERATE' as const }, { min: 7, max: 10, grade: 'SEVERE' as const }]) {
    expect(await dsl.developer.addGradeBand(sensor, 'q1', band), `the band ${band.min} to ${band.max} is set`).toBeNull()
  }
  const g = await answered(dsl, fixed, [sensor], [{ values: ['5'] }])
  const { app, view } = await answerOf(dsl, g, g.module, ['Swelling'], settled)
  const detail = await app.answerEvaluationDetail()
  expect([view.score, holds(view.given, 'cm') || holds(detail?.answerText, 'cm')], `its score reads with its unit, read ${JSON.stringify(view)}`).toEqual([5, true])
  expect(detail?.bands.map((b) => [b.grade, b.reached]), `then its bands, the band reached identified, read ${JSON.stringify(detail?.bands)}`).toEqual([
    ['NORMAL', false],
    ['MODERATE', true],
    ['SEVERE', false],
  ])
})

test('T132 AC2 An answer to a question without options (a free text)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // the seeded "Other symptoms · 24 hours" (free-text-reported, T112)
  const text = 'Dizzy after lunch, then a headache all afternoon'
  const g = await answered(dsl, fixed, ['Other symptoms · 24 hours'], [{ text }])
  const { view } = await answerOf(dsl, g, g.module, ['Other symptoms', 'In the last 24 hours, did you have any other troublesome symptoms that you would like to report to your care team?'], settled)
  expect(view.given ?? '', `it reads in full, quoted as written, read "${view.given}"`).toContain(text)
  expect(view.grade, 'graded INFO').toBe('INFO')
})

test('T132 AC3 A question without an answer (skipped, not asked)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // "Severity" is asked unless "Nausea" is "Never"; "Appetite" is optional
  const questions = [
    namedChoice('q1', 'Nausea'),
    namedChoice('q2', 'Severity', { condition: { source: 'q1', operator: 'not equals', values: ['never'] } }),
    namedChoice('q3', 'Appetite', { optional: true }),
    namedChoice('q4', 'Sleep'),
  ]
  const sensor = await scoredSensor(dsl, questions, 'Unanswered check')
  const g = await answered(dsl, fixed, [sensor], [{ choose: 'Never' }, 'skip', { choose: 'Never' }])
  const skipped = await answerOf(dsl, g, g.module, ['Appetite'], (v) => v.unanswered !== null)
  expect([skipped.view.unanswered, skipped.view.options], `the first reads as skipped by the patient, without its scale, read ${JSON.stringify(skipped.view)}`).toEqual(['skipped', []])
  const unasked = await answerOf(dsl, g, g.module, ['Severity'], (v) => v.unanswered !== null)
  expect([unasked.view.unanswered, unasked.view.options], `the second as not asked, without its scale, read ${JSON.stringify(unasked.view)}`).toEqual(['not asked', []])
})

test('T132 AC3 A question without an answer (missed, awaiting)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // the module of day X closes the day after it, unanswered (missed); the one of day X + 3 is open on X + 3 (awaiting its answer)
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowing(dsl, fixed, ([m]) => [0, 3].map((offset) => ({ offset, requests: [engineRequest(m, { close: closeAfter(offset === 0 ? 1 : 2) })] })))
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(3))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  const names = ['Weight q1', 'What is your weight?']
  const read = async (index: number, expected: string) => {
    let last: AnswerEvaluationView | null = null
    await expect
      .poll(
        async () => {
          await moduleEvaluationOf(app, g.id, g.modules[0], () => true, index)
          await app.openAnswerEvaluation(names)
          last = await app.answerEvaluation()
          return last?.unanswered ?? null
        },
        { message: `the question of the module listed at position ${index} reads "${expected}"`, timeout: 30_000 },
      )
      .toBe(expected)
    return last!
  }
  const missed = await read(1, 'no answer')
  expect(missed.options, 'the question of the missed module reads that no answer came, without a scale').toEqual([])
  const awaiting = await read(0, 'awaiting answer')
  expect(awaiting.options, 'the question of the module awaiting its answer reads that an answer is awaited, without a scale').toEqual([])
})

test('T132 AC4 An answer carries only what the engine produced', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // the options are scored but given no grade, and no rule watches the question
  const sensor = (await ownSensor(dsl, { label: 'Ungraded check', questions: [namedChoice('q1', 'Nausea')] })).name
  await scoreChoice(dsl, sensor, 'q1')
  const g = await answered(dsl, fixed, [sensor], [{ choose: 'Often' }])
  const { view } = await answerOf(dsl, g, g.module, ['Nausea'], (v) => v.options.length > 0)
  expect(view.options.map((o) => o.grade), `its options read without a grade, read ${JSON.stringify(view.options)}`).toEqual([null, null, null])
  expect(view.signals.state, `it carries no signals at all, read ${JSON.stringify(view.signals)}`).toBe('nothing')
})

test('T132 AC5 Open the sensor or the module from an answer, and come back', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')], 'Linked check')
  const g = await answered(dsl, fixed, [sensor], [{ choose: 'Never' }])
  const { app } = await answerOf(dsl, g, g.module, ['Nausea'], settled)
  await app.openAnswerSensor()
  const opened = await app.evaluationSidePanel()
  expect([opened?.kind, fold(opened?.title ?? '')], `the sensor's result opens in the side panel, read ${JSON.stringify(opened)}`).toEqual(['sensor', fold(sensor)])
  await app.goBackInSidePanel()
  expect((await app.evaluationSidePanel())?.kind, 'going back, the answer reads again').toBe('answer')
  await app.openAnswerModule()
  const module = await app.evaluationSidePanel()
  expect([module?.kind, fold(module?.title ?? '')], `selecting its module, the module's evaluation opens, read ${JSON.stringify(module)}`).toEqual(['module', fold(g.module)])
})

// not observable: T132 AC6 (Error when an answer cannot be read) - a failure to read an answer cannot be provoked from outside the product

test('T132 AC7 From a module to a sensor and an answer, and back', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')], 'Linked check')
  const plain = (await ownSensor(dsl, { label: 'Other check', questions: [choiceQuestion('q1')] })).name
  const g = await answered(dsl, fixed, [plain, sensor], [{ choose: 'Never' }, { choose: 'Often' }])
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await moduleEvaluationOf(app, g.id, g.module, (v) => v.state === 'satisfied')
  const selected = await app.selectedEvaluationEntry()
  expect(selected, 'precondition: the module entry is identified as the selected one').not.toBeNull()
  await app.openSensorResult(sensor)
  const result = await app.evaluationSidePanel()
  expect([result?.kind, fold(result?.title ?? '')], `that sensor's result opens in the side panel, read ${JSON.stringify(result)}`).toEqual(['sensor', fold(sensor)])
  await app.openAnswerFromSensorResult(['Nausea'])
  expect((await app.evaluationSidePanel())?.kind, 'that answer opens').toBe('answer')
  expect(await app.selectedEvaluationEntry(), "the module's entry in the evaluation list is still identified as the selected one").toBe(selected)
  await app.goBackInSidePanel()
  await app.goBackInSidePanel()
  const back = await app.evaluationSidePanel()
  expect([back?.kind, fold(back?.title ?? '')], `going back twice, the module's evaluation reads again, read ${JSON.stringify(back)}`).toEqual(['module', fold(g.module)])
})

test('T132 AC8 Error when consulting an answer of a patient outside my scope', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')], 'Scoped check')
  const g = await answered(dsl, fixed, [sensor], [{ choose: 'Never' }])
  const { app } = await answerOf(dsl, g, g.module, ['Nausea'], settled)
  const address = await app.retainSidePanelResultAddress()
  expect((await app.requestSidePanelContent(address)).returned, 'precondition: within reach, the answer is read').toBe(true)
  const outsider: Practitioner = (await programTeam(dsl, fixed, (await trialConducting(dsl, ['Other follow-up'], 'BOREAL-1')).trial, { on: dsl.device(alias('outsider')).practitioner })).app
  const unknown = await outsider.requestSidePanelContent(await app.unknownSidePanelAddress())
  expect(unknown.error, 'precondition: an unknown identifier is refused').toBeTruthy()
  const read = await outsider.requestSidePanelContent(address)
  expect(read.returned, 'the answer is not returned').toBe(false)
  expect(fold(read.error ?? ''), `an error is returned, the same as for an identifier that does not exist ("${unknown.error}"), read "${read.error}"`).toBe(fold(unknown.error ?? ''))
})
