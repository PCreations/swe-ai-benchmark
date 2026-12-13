import type { Dsl, Practitioner, ProgramTemplateInput } from '../dsl'
import { test, expect, alias, type Fixed } from '../fixed'
import {
  answerScoreIs,
  answerWith,
  closeAfter,
  type Engine,
  type EngineControlPoint,
  engineFollowing,
  engineFollowingModules,
  engineRequest,
  engineTemplate,
  engineTrial,
  evaluationEntriesOf,
  fold,
  followingPatient,
  holds,
  moduleEvaluationOf,
  namedChoice,
  namesDay,
  ownModule,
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
  TREATMENT_INFUSION,
  trialConducting,
} from './given'

// Each patient follows a template of its own (Europe/Paris, the organization's Timezone too) whose control point sits on a day of the
// treatment infusion (posed on X unless stated), each request's window opening at 10:00 that day (earlier when stated) and closing as
// given. Modules are of their own (one numeric question each) unless stated. The set-up runs at 08:00 on X - 3; the clock is then moved to
// the moments stated and the control point is opened from a module's evaluation (T129), itself opened from the evaluation list (T128), on
// a practitioner's device signed in afresh.
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

async function following(dsl: Dsl, fixed: Fixed, points: (modules: string[]) => EngineControlPoint[], options: { count?: number; signedIn?: boolean; infusion?: string } = {}): Promise<Engine> {
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowing(dsl, fixed, points, options)
  await pose(g.team.app, g.id, options.infusion ?? X)
  return g
}

/** At `instant`, on a device signed in afresh, opens the evaluation of `module` then its control point. */
async function controlPointAt(dsl: Dsl, fixed: Fixed, g: Engine, instant: string, module: string): Promise<Practitioner> {
  await fixed.clock.set(instant)
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await moduleEvaluationOf(app, g.id, module)
  await app.openExpectedFor()
  expect((await app.evaluationSidePanel())?.kind, 'the control point opens in the side panel').toBe('control point')
  return app
}

const cardOf = async (app: Practitioner, module: string) => (await app.controlPointPanel())?.cards.find((c) => fold(c.module) === fold(module))

test('T130 AC1 Open the control point from a module', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  // the infusion is posed on X - 90, the control point "Month 3" on X (D+90): the late module's window closes on X + 2
  const g = await following(
    dsl,
    fixed,
    ([late, answered]) => [{ offset: 90, occurrenceName: 'Month 3', requests: [engineRequest(late, { close: closeAfter(2) }), engineRequest(answered, { close: closeAfter(2) })] }],
    { count: 2, signedIn: true, infusion: plusDays(X, -90) },
  )
  const [late, answered] = g.modules
  await fixed.clock.set(at(0))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(answered), 'the other module is answered').toBeNull()
  const app = await controlPointAt(dsl, fixed, g, at(1), late)
  const cp = (await app.controlPointPanel())!
  expect(namesDay(cp.dueOn, X), `it reads its due day, read ${JSON.stringify(cp)}`).toBe(true)
  fixed.text.same(cp.anchor, `${TREATMENT_INFUSION} · D+90`)
  expect(holds(cp.program, g.program), `and its program, read "${cp.program}"`).toBe(true)
  const lateCard = cp.cards.find((c) => fold(c.module) === fold(late))
  const answeredCard = cp.cards.find((c) => fold(c.module) === fold(answered))
  expect(cp.cards, `its two modules are listed, read ${JSON.stringify(cp.cards)}`).toHaveLength(2)
  expect([lateCard?.state, lateCard?.completedOn?.trim()], 'the late one with no completion').toEqual(['late', '-'])
  expect(answeredCard?.state, 'the answered one satisfied').toBe('satisfied')
  expect(namesDay(answeredCard?.completedOn, X), `with its completion, read "${answeredCard?.completedOn}"`).toBe(true)
  expect(holds(cp.title, late) && holds(cp.title, answered), `its title reads the names of its two modules, read "${cp.title}"`).toBe(true)
})

test('T130 AC2 Open a module from the control point, and come back', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) }], { count: 2 })
  const [from, other] = g.modules
  const app = await controlPointAt(dsl, fixed, g, at(0), from)
  await app.openControlPointModule(other)
  const opened = await app.evaluationSidePanel()
  expect([opened?.kind, fold(opened?.title ?? '')], "that module's view opens").toEqual(['module', fold(other)])
  await app.goBackInSidePanel()
  expect((await app.evaluationSidePanel())?.kind, 'back once: the control point reads again').toBe('control point')
  await app.goBackInSidePanel()
  const back = await app.evaluationSidePanel()
  expect([back?.kind, fold(back?.title ?? '')], 'back twice: the module I came from').toEqual(['module', fold(from)])
})

test('T130 AC3 A module of the control point that raised signals', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  // the first Module's three questions raise SEVERE on "Often"; the second's rule raises nothing on "Never"; the third has no rule
  const raising = await scoredSensor(dsl, [namedChoice('q1', 'Nausea'), namedChoice('q2', 'Appetite'), namedChoice('q3', 'Fatigue')], 'Raising check')
  await ruleOn(dsl, ownSignalRule('Often severe', 'question', answerScoreIs('2'), 'SEVERE'), ['q1', 'q2', 'q3'].map((question) => ({ kind: 'question' as const, sensor: raising, question })))
  const quiet = await scoredSensor(dsl, [namedChoice('q1', 'Sleep')], 'Quiet check')
  await ruleOn(dsl, ownSignalRule('Sleep often', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor: quiet, question: 'q1' }])
  const first = await ownModule(dsl, [{ kind: 'question', sensor: raising, required: true }], { label: 'Raising check' })
  const second = await ownModule(dsl, [{ kind: 'question', sensor: quiet, required: true }], { label: 'Quiet check' })
  const third = await programModule(dsl, 'Unwatched check')
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowingModules(dsl, fixed, [first, second, third], (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) }], { signedIn: true })
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0))
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(await answerWith(patient, first, [{ choose: 'Often' }, { choose: 'Often' }, { choose: 'Often' }]), 'the first module is answered, raising three signals').toBeNull()
  expect(await answerWith(patient, second, [{ choose: 'Never' }]), 'the second is answered, raising none').toBeNull()
  expect(await patient.answerQuestionnaire(third), 'the third is answered').toBeNull()
  await fixed.clock.set(at(0, '11:00'))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await moduleEvaluationOf(app, g.id, first, (v) => v.signals.signals.length >= 3)
  await app.openExpectedFor()
  const [c1, c2, c3] = [await cardOf(app, first), await cardOf(app, second), await cardOf(app, third)]
  expect([c1?.state, c1?.signals], `the first card reads satisfied and the three signals it raised, read ${JSON.stringify(c1)}`).toEqual(['satisfied', { state: 'count', count: 3 }])
  expect([c2?.state, c2?.signals.state], `the second reads satisfied and that no signal was raised, read ${JSON.stringify(c2)}`).toEqual(['satisfied', 'no signal raised'])
  expect([c3?.state, c3?.signals.state], `the third reads satisfied, and nothing about signals, read ${JSON.stringify(c3)}`).toEqual(['satisfied', 'nothing'])
  for (const c of [c1, c2, c3]) expect(namesDay(c?.completedOn, X), `each reads its completion, read "${c?.completedOn}"`).toBe(true)
})

test('T130 AC3 A module of the control point that raised signals (satisfied late)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(3) })) }], { count: 2, signedIn: true })
  const [onTime, late] = g.modules
  await fixed.clock.set(at(0))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(onTime), 'one module is answered on its due day').toBeNull()
  await fixed.clock.set(at(2))
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(late), 'the other after its due day').toBeNull()
  const app = await controlPointAt(dsl, fixed, g, at(2, '11:00'), onTime)
  expect((await cardOf(app, late))?.state, 'its card reads satisfied late').toBe('satisfied late')
})

// not observable: T130 AC3 (a control point one of whose modules was cancelled) - a request is cancelled with its patient event (T074),
// which cancels every module of its control point; no ticket cancels one module of a control point alone

test('T130 AC4 An upcoming control point', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  // the control point is due on X + 3; one module's window opens on X (so that its view, and from it the control point, can be opened),
  // the other's on X + 3: on X + 1 the control point is not due yet and that module is upcoming
  const g = await following(dsl, fixed, ([early, upcoming]) => [{ offset: 3, requests: [engineRequest(early, { open: -3, close: closeAfter(1) }), engineRequest(upcoming, { close: closeAfter(1) })] }], { count: 2 })
  const [early, upcoming] = g.modules
  const app = await controlPointAt(dsl, fixed, g, at(1), early)
  const cp = (await app.controlPointPanel())!
  expect(namesDay(cp.dueOn, plusDays(X, 3)), `it reads its due day, read ${JSON.stringify(cp)}`).toBe(true)
  expect(holds(cp.anchor, TREATMENT_INFUSION), `its anchor, read "${cp.anchor}"`).toBe(true)
  expect(holds(cp.program, g.program), `and its program, read "${cp.program}"`).toBe(true)
  const card = cp.cards.find((c) => fold(c.module) === fold(upcoming))
  expect([card?.state, (card?.completedOn ?? '-').trim()], `the module whose window is not open reads upcoming, with no completion, read ${JSON.stringify(card)}`).toEqual(['upcoming', '-'])
})

test('T130 AC5 Error when consulting the control point of a patient outside my scope', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] }])
  const app = await controlPointAt(dsl, fixed, g, at(0), g.modules[0])
  const address = await app.retainSidePanelAddress()
  expect((await app.requestSidePanelContent(address)).returned, 'precondition: within reach, the control point is read').toBe(true)
  const outsider: Practitioner = (await programTeam(dsl, fixed, (await trialConducting(dsl, ['Other follow-up'], 'BOREAL-1')).trial, { on: dsl.device(alias('outsider')).practitioner })).app
  const unknown = await outsider.requestSidePanelContent(await app.unknownSidePanelAddress())
  expect(unknown.error, 'precondition: an unknown identifier is refused').toBeTruthy()
  const read = await outsider.requestSidePanelContent(address)
  expect(read.returned, 'the control point is not returned').toBe(false)
  expect(fold(read.error ?? ''), `an error is returned, the same as for an identifier that does not exist ("${unknown.error}"), read "${read.error}"`).toBe(fold(unknown.error ?? ''))
})

// not observable: T130 AC6 (Error when the control point cannot be read) - a failure to read a control point cannot be provoked from outside
// the product

test('T130 AC7 A control point without an occurrence name is named by its program', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] }])
  await fixed.clock.set(at(1))
  const [entry] = (await evaluationEntriesOf(await practitionerOnNewDevice(dsl, g.team.email), g.id)).filter((e) => fold(e.module) === fold(g.modules[0]))
  const text = fold(entry?.text ?? '')
  expect(text.indexOf('late') >= 0 && text.indexOf('late') < text.indexOf(fold(g.program)), `the entry's description reads its state, then the program's name, read "${entry?.text}"`).toBe(true)
})

test('T130 AC8 An activation anchor', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(at(-3, '08:00'))
  const module = await programModule(dsl)
  const template: ProgramTemplateInput = engineTemplate('Activation follow-up', [{ offset: 0, requests: [engineRequest(module, { open: 0, close: closeAfter(2) })] }])
  template.scenarios[0].anchor = { kind: 'program activation' }
  const trial = await engineTrial(dsl, [template])
  const p = await followingPatient(dsl, fixed, trial, template.name, { invite: false })
  await fixed.clock.set(at(-2))
  const app = await practitionerOnNewDevice(dsl, p.team.email)
  await moduleEvaluationOf(app, p.patient.trialIdentifier, module)
  await app.openExpectedFor()
  fixed.text.same((await app.controlPointPanel())?.anchor, 'Program activation')
})
