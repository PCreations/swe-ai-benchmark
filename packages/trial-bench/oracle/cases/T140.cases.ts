import type { Dsl, EmissionDetailView, Practitioner } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import {
  answerScoreIs,
  type AnswerStep,
  answerWith,
  closeAfter,
  emissionTeam,
  engineRequest,
  engineTemplate,
  fold,
  holds,
  listTeam,
  monitoredPatient,
  namedChoice,
  ownModule,
  PAIN_24H,
  painQuestion,
  parisAt,
  patientOnNewDevice,
  pose,
  ownSignalRule,
  ruleOn,
  scoredSensor,
  signalPatient,
} from './given'

// Each scenario has a practitioner of its own (a program team of its own organization, default browser) and a patient of its own following
// a template whose control point sits on the treatment infusion posed on X, requesting a Module of its own in a window opening at 10:00
// (Europe/Paris) that day. The set-up runs on X from 06:00; the patient answers at 10:05 on a new device; the emission is opened from its
// signal card in the agenda calendar (T139) later that day, the agenda reopened until the card is in (the engine emits with no gesture).
const X = '2027-01-11'
const at = (time: string) => parisAt(X, time)
const NO_INTERPRETATION = ['diagnos', 'urgen', 'emergenc', 'recommend', 'advice', 'advise']

/** On `app`, reopens the patient's agenda until a signal card is shown on X (30 seconds), then opens the emission of its first one. */
async function emissionOf(app: Practitioner, id: string): Promise<EmissionDetailView> {
  await expect
    .poll(
      async () => {
        await app.openPatient(id)
        await app.openAgenda()
        await app.showAgendaMonth(X.slice(0, 7))
        return ((await app.agendaSignalCards()) ?? []).filter((c) => c.day === X).length
      },
      { message: 'a signal card is shown on the day of the answer', timeout: 30_000 },
    )
    .toBeGreaterThan(0)
  await app.openAgendaSignalCard(X)
  const detail = await app.emissionDetail()
  expect(detail, "the emission's detail opens").not.toBeNull()
  return detail!
}

/** A program team of its own whose template requests `module`, a signed-in patient following it who answers it with `steps` at 10:05. */
async function answering(dsl: Dsl, fixed: Fixed, module: string, steps: AnswerStep[]): Promise<{ app: Practitioner; id: string }> {
  const template = engineTemplate('Emission follow-up', [{ offset: 0, requests: [engineRequest(module, { close: closeAfter(1) })] }])
  const g = await listTeam(dsl, fixed, [template])
  const p = await monitoredPatient(dsl, fixed, g, template.name, { signedIn: true })
  await pose(g.team.app, p.id, X)
  await fixed.clock.set(at('10:05'))
  expect(await answerWith(await patientOnNewDevice(dsl, p.email!), module, steps), 'the patient answers').toBeNull()
  return { app: g.team.app, id: p.id }
}

test("T140 AC1 Read each signal with the patient's answer", async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // "Sometimes" on "Nausea" (asked first) raises MODERATE, "Often" on "Appetite" raises SEVERE
  await fixed.clock.set(at('06:00'))
  const g = await emissionTeam(dsl, fixed, [0])
  const a = await signalPatient(dsl, fixed, g, X)
  await fixed.clock.set(at('10:05'))
  expect(await answerWith(await patientOnNewDevice(dsl, a.email!), g.module, [{ choose: 'Sometimes' }, { choose: 'Often' }]), 'the patient answers').toBeNull()
  const detail = await emissionOf(g.team.app, a.id)
  const questions = ['Appetite', 'Nausea']
  const answers = ['Often', 'Sometimes']
  expect(
    detail.signals.map((s, i) => [holds(s.question, questions[i]), s.grade, holds(s.answer, answers[i])]),
    `both signals, the higher grade first, each with its question, its grade and the patient's answer, read ${JSON.stringify(detail.signals)}`,
  ).toEqual([
    [true, 'SEVERE', true],
    [true, 'MODERATE', true],
  ])
})

test('T140 AC2 Two questions on one symptom stay two signals', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // the seeded "General pain · 24 hours" carries graded-appearance (T111): frequency "Frequently" (3) raises SEVERE, interference
  // "Somewhat" (2, a first answer) raises MODERATE, severity "None" raises nothing
  await fixed.clock.set(at('06:00'))
  const module = await ownModule(dsl, [{ kind: 'question', sensor: PAIN_24H, required: true }], { label: 'Pain check' })
  const { app, id } = await answering(dsl, fixed, module, [{ choose: 'Frequently' }, { choose: 'None' }, { choose: 'Somewhat' }])
  const detail = await emissionOf(app, id)
  const named = (s: { question: string }, q: 'frequency' | 'interference') => painQuestion(q).some((n) => holds(s.question, n))
  expect(
    detail.signals.map((s) => [named(s, 'frequency') ? 'frequency' : named(s, 'interference') ? 'interference' : s.question, s.grade]),
    `two signals, each with its own grade, never merged into one, read ${JSON.stringify(detail.signals)}`,
  ).toEqual([
    ['frequency', 'SEVERE'],
    ['interference', 'MODERATE'],
  ])
})

test('T140 AC3 Read a free-text message in full', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // a graded Sensor of its own ("Often" on "Nausea" raises SEVERE), then the seeded "Other symptoms · 24 hours" (free-text-reported, T112)
  await fixed.clock.set(at('06:00'))
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  await ruleOn(dsl, ownSignalRule('Often severe', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor, question: 'q1' }])
  const module = await ownModule(dsl, [sensor, 'Other symptoms · 24 hours'].map((s) => ({ kind: 'question' as const, sensor: s, required: true })), { label: 'Report check' })
  const text = 'Dizzy after lunch, then a headache all afternoon, worse when standing up'
  const { app, id } = await answering(dsl, fixed, module, [{ choose: 'Often' }, { text }])
  const detail = await emissionOf(app, id)
  expect(detail.messages.some((m) => m.includes(text)), `I read the message in full, read ${JSON.stringify(detail.messages)}`).toBe(true)
  expect(detail.signals.map((s) => s.grade), `precondition: the graded signal is read, read ${JSON.stringify(detail.signals)}`).toContain('SEVERE')
  expect(detail.signals.filter((s) => s.grade !== 'INFO' && s.grade !== null && s.text.includes(text)), 'apart from the graded signals').toEqual([])
})

test('T140 AC4 Read the rule that emitted the signals', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  await fixed.clock.set(at('06:00'))
  const g = await emissionTeam(dsl, fixed, [0])
  const a = await signalPatient(dsl, fixed, g, X)
  await fixed.clock.set(at('10:05'))
  expect(await answerWith(await patientOnNewDevice(dsl, a.email!), g.module, [{ choose: 'Often' }, { choose: 'Never' }]), 'the patient answers').toBeNull()
  const detail = await emissionOf(g.team.app, a.id)
  expect(detail.rules.map(fold), `I read the rule, as the engine names it ("${g.rule.name}"), read ${JSON.stringify(detail.rules)}`).toContain(fold(g.rule.name))
})

// not observable: T140 AC5 (The signals of the emission cannot be read) - a failure to read them cannot be provoked from outside the product

test('T140 AC6 The detail does not interpret', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // "Almost constantly" (4) on the frequency of the seeded "General pain · 24 hours" raises EXTREME (T111)
  await fixed.clock.set(at('06:00'))
  const module = await ownModule(dsl, [{ kind: 'question', sensor: PAIN_24H, required: true }], { label: 'Pain check' })
  const { app, id } = await answering(dsl, fixed, module, [{ choose: 'Almost constantly' }, { choose: 'None' }, { choose: 'Not at all' }])
  const detail = await emissionOf(app, id)
  expect(detail.signals.map((s) => s.grade), `I read the grade the engine gave it, read ${JSON.stringify(detail.signals)}`).toEqual(['EXTREME'])
  const said = detail.text.toLowerCase()
  expect(NO_INTERPRETATION.filter((word) => said.includes(word)), `the detail states no diagnosis, no urgency and no recommendation, read "${detail.text}"`).toEqual([])
})
