import type { Dsl, ProgramTemplateInput } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import {
  answerScoreIs,
  answerSignals,
  type AnswerStep,
  answerWith,
  closeAfter,
  engineRequest,
  engineTemplate,
  holds,
  listTeam,
  type ListTeam,
  monitoredPatient,
  type MonitoredPatient,
  namedChoice,
  ownModule,
  ownSignalRule,
  PAIN_24H,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  programModule,
  rowOf,
  ruleOn,
  scoredSensor,
  signalsRowWhen,
  teamOnNewDevice,
  wholeSignalsList,
} from './given'

// The Signals list (T115) of a practitioner of its own shows, on each patient's row, the signals the engine emitted on the latest answer
// of each module (T116). Signals come from rules of its own on Sensors of their own (choices scored Never 0, Sometimes 1, Often 2, T104),
// or from the seeded rules of the seeded Sensors (T111, T112) composed in Modules of their own. The patient answers on the control point
// day X, inside the window (opening at 10:00, Europe/Paris); the engine evaluates with no gesture, so rows are read again until settled.
// The set-up runs on X - 3: once the clock moved to an answer, the list is read on a device signed in afresh (24-hour idle limit, T023).
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

/** The clock at X - 3; a program team of its own following a template whose control points (days 0, 3...) request these Modules. */
async function teamOn(dsl: Dsl, fixed: Fixed, points: string[][]): Promise<ListTeam & { template: ProgramTemplateInput }> {
  await fixed.clock.set(at(-3, '08:00'))
  const template = engineTemplate('Signals follow-up', points.map((modules, k) => ({ offset: 3 * k, requests: modules.map((m) => engineRequest(m, { close: closeAfter(1) })) })))
  return { ...(await listTeam(dsl, fixed, [template])), template }
}

/** A signed-in patient of the team following its template, the infusion posed on X. */
async function answeringPatient(dsl: Dsl, fixed: Fixed, g: ListTeam & { template: ProgramTemplateInput }): Promise<MonitoredPatient> {
  const p = await monitoredPatient(dsl, fixed, g, g.template.name, { signedIn: true })
  await pose(g.team.app, p.id, X)
  return p
}

/** On day `n`, the patient (new device) answers `module` with `steps`. */
async function answerOn(dsl: Dsl, fixed: Fixed, p: MonitoredPatient, n: number, module: string, steps: AnswerStep[]): Promise<void> {
  await fixed.clock.set(at(n))
  expect(await answerWith(await patientOnNewDevice(dsl, p.email!), module, steps), `the patient answers ${module} on day ${n}`).toBeNull()
}

const NO_INTERPRETATION = ['diagnos', 'urgen', 'emergenc', 'recommend', 'advice', 'advise']

test('T116 AC1 Show the signals of the latest answers, the highest grade first', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  // q1 raises MODERATE, q2 raises SEVERE: the module order puts the lower grade first
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Appetite'), namedChoice('q2', 'Nausea')])
  await ruleOn(dsl, ownSignalRule('Appetite often', 'question', answerScoreIs('2'), 'MODERATE'), [{ kind: 'question', sensor, question: 'q1' }])
  await ruleOn(dsl, ownSignalRule('Nausea often', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor, question: 'q2' }])
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Module A' })
  const g = await teamOn(dsl, fixed, [[module]])
  const a = await answeringPatient(dsl, fixed, g)
  await answerOn(dsl, fixed, a, 0, module, [{ choose: 'Often' }, { choose: 'Often' }])
  await teamOnNewDevice(dsl, g.team)
  const row = await signalsRowWhen(g.team.app, a.id, (r) => answerSignals(r).length >= 2, 'both signals of the latest answer are shown')
  const signals = answerSignals(row)
  expect(signals.map((s) => s.grade), `both signals, the higher grade first, each reading its grade, read ${JSON.stringify(row.signals)}`).toEqual(['SEVERE', 'MODERATE'])
  for (const s of signals) {
    expect(s.detail?.label, `its full label is readable on demand, read ${JSON.stringify(s)}`).toBeTruthy()
    expect(s.detail?.grade, 'and its grade').toBe(s.grade)
  }
})

test('T116 AC2 Two graded questions on one symptom are two signals', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  // the seeded "General pain · 24 hours" carries graded-appearance (T111): frequency "Frequently" (3) raises SEVERE, interference
  // "Somewhat" (2, a first answer) raises MODERATE, severity "None" (0) raises nothing
  const module = await ownModule(dsl, [{ kind: 'question', sensor: PAIN_24H, required: true }], { label: 'Pain check' })
  const g = await teamOn(dsl, fixed, [[module]])
  const a = await answeringPatient(dsl, fixed, g)
  await answerOn(dsl, fixed, a, 0, module, [{ choose: 'Frequently' }, { choose: 'None' }, { choose: 'Somewhat' }])
  await teamOnNewDevice(dsl, g.team)
  const row = await signalsRowWhen(g.team.app, a.id, (r) => answerSignals(r).length >= 2, 'the signals of the frequency and the interference are shown')
  expect(answerSignals(row).map((s) => s.grade), `two signals, each with its own grade, not merged into one for the symptom, read ${JSON.stringify(row.signals)}`).toEqual(['SEVERE', 'MODERATE'])
})

test('T116 AC3 Only the latest answer of each module counts', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  await ruleOn(dsl, ownSignalRule('Nausea often', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor, question: 'q1' }])
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Module A' })
  const g = await teamOn(dsl, fixed, [[module], [module]])
  const a = await answeringPatient(dsl, fixed, g)
  await answerOn(dsl, fixed, a, 0, module, [{ choose: 'Often' }])
  await teamOnNewDevice(dsl, g.team)
  await signalsRowWhen(g.team.app, a.id, (r) => answerSignals(r).length > 0, 'precondition: the earlier answer emitted a signal, shown')
  await answerOn(dsl, fixed, a, 3, module, [{ choose: 'Never' }])
  await teamOnNewDevice(dsl, g.team)
  const row = await signalsRowWhen(g.team.app, a.id, (r) => answerSignals(r).length === 0, 'the latest answer emitted none: no signal from Module A is shown')
  expect(answerSignals(row)).toEqual([])
})

test('T116 AC4 A free-text message is shown among the signals', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  // the seeded "Other symptoms · 24 hours" carries free-text-reported (T112): a filled answer raises INFO
  const module = await ownModule(dsl, [{ kind: 'question', sensor: 'Other symptoms · 24 hours', required: true }], { label: 'Report check' })
  const g = await teamOn(dsl, fixed, [[module]])
  const b = await answeringPatient(dsl, fixed, g)
  await answerOn(dsl, fixed, b, 0, module, [{ text: 'Dizzy after lunch' }])
  await teamOnNewDevice(dsl, g.team)
  const row = await signalsRowWhen(g.team.app, b.id, (r) => answerSignals(r).length > 0, 'the free-text message is shown among the signals')
  const signal = answerSignals(row)[0]
  expect(signal.grade, `it reads its grade, read ${JSON.stringify(row.signals)}`).toBe('INFO')
  expect(holds(signal.text, 'Dizzy after lunch'), `the text the patient wrote can be read, read "${signal.text}"`).toBe(true)
})

test('T116 AC5 Nothing to report', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const answered = await programModule(dsl, 'Weight check')
  const expected = await programModule(dsl, 'Waist check')
  const g = await teamOn(dsl, fixed, [[answered, expected]])
  const b = await answeringPatient(dsl, fixed, g)
  await fixed.clock.set(at(0))
  expect(await (await patientOnNewDevice(dsl, b.email!)).answerQuestionnaire(answered), 'the patient answers one of the two modules, raising no signal').toBeNull()
  await teamOnNewDevice(dsl, g.team)
  const row = await signalsRowWhen(g.team.app, b.id, (r) => r.signals.state !== 'no result collected', 'the answer is taken into account')
  expect(row.signals.state, `I am told there is nothing to report, read ${JSON.stringify(row.signals)}`).toBe('nothing to report')
  expect(row.signals.signals, 'the module still expected is not read among the signals').toEqual([])
})

test('T116 AC6 No answer received yet', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await teamOn(dsl, fixed, [[await programModule(dsl)]])
  const c = await monitoredPatient(dsl, fixed, g, g.template.name)
  const row = rowOf((await wholeSignalsList(g.team.app)).rows, c.id)
  expect(row?.signals.state, `I am told no result has been collected, not that there is nothing to report, read ${JSON.stringify(row?.signals)}`).toBe('no result collected')
})

// not observable: T116 AC7 (The signals cannot be read) - a failure to read one patient's signals cannot be provoked from outside the product

test('T116 AC8 The signals can never be hidden', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await teamOn(dsl, fixed, [[await programModule(dsl)]])
  await monitoredPatient(dsl, fixed, g, g.template.name)
  await g.team.app.openSignalsList()
  expect(await g.team.app.signalsHideOffered(), 'the list offers no way to hide the signals of the latest answers').toBe(false)
})

test('T116 AC9 The list does not interpret the grade', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  // "Almost constantly" (4) on the frequency of the seeded "General pain · 24 hours" raises EXTREME, the highest grade of graded-0-4
  const module = await ownModule(dsl, [{ kind: 'question', sensor: PAIN_24H, required: true }], { label: 'Pain check' })
  const g = await teamOn(dsl, fixed, [[module]])
  const a = await answeringPatient(dsl, fixed, g)
  await answerOn(dsl, fixed, a, 0, module, [{ choose: 'Almost constantly' }, { choose: 'None' }, { choose: 'Not at all' }])
  await teamOnNewDevice(dsl, g.team)
  const row = await signalsRowWhen(g.team.app, a.id, (r) => answerSignals(r).length > 0, 'the signal is shown')
  expect(answerSignals(row).map((s) => s.grade), `the signal reads the grade the engine gave it, read ${JSON.stringify(row.signals)}`).toEqual(['EXTREME'])
  const said = [row.text, ...answerSignals(row).map((s) => s.detail?.label ?? '')].join(' ').toLowerCase()
  expect(NO_INTERPRETATION.filter((word) => said.includes(word)), `the list states no diagnosis, no urgency and no recommendation, read "${said}"`).toEqual([])
})
