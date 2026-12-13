import type { Dsl, PatientIdentityInput, ProgramTemplateInput } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import {
  answerScoreIs,
  answerWith,
  closeAfter,
  engineRequest,
  engineTemplate,
  idsShown,
  listTeam,
  type ListTeam,
  monitoredPatient,
  type MonitoredPatient,
  namedChoice,
  nameAlias,
  ownModule,
  ownSignalRule,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  programModule,
  ruleOn,
  scoredSensor,
  signalsRowWhen,
  teamOnNewDevice,
  wholeSignalsList,
} from './given'

// The Signals list (T115) of a practitioner of its own holds only that scenario's monitored patients, each following one of the trial's
// templates of its own (Europe/Paris, windows opening at 10:00 on the control point day). A module is missed once its window closed with
// no answer, satisfied once answered (T117); a patient whose infusion was never posed has nothing expected. The data collection and the
// signals follow the clock and the answers with no gesture: each scenario first waits until the rows it relies on read as expected.
// The set-up runs on X - 3: once the clock moved on, the list is read on a device signed in afresh (24-hour idle limit, T023).
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

interface Programs extends ListTeam {
  templates: ProgramTemplateInput[]
  modules: string[][]
}

/** The clock at X - 3; a program team of its own whose trial conducts one template per entry, each requesting these Modules of its own on the infusion day (window closing one day after it). */
async function teamWith(dsl: Dsl, fixed: Fixed, programs: string[][]): Promise<Programs> {
  await fixed.clock.set(at(-3, '08:00'))
  const templates: ProgramTemplateInput[] = []
  const modules: string[][] = []
  for (const labels of programs) {
    const own: string[] = []
    for (const label of labels) own.push(await programModule(dsl, label))
    templates.push(engineTemplate('Signals follow-up', [{ offset: 0, requests: own.map((m) => engineRequest(m, { close: closeAfter(1) })) }]))
    modules.push(own)
  }
  return { ...(await listTeam(dsl, fixed, templates)), templates, modules }
}

/** A patient of the team following the template `program` (index), the infusion posed on X unless `posed` is false. */
async function patientOf(
  dsl: Dsl,
  fixed: Fixed,
  g: Programs,
  program: number,
  options: { posed?: boolean; signedIn?: boolean; identity?: Partial<PatientIdentityInput> } = {},
): Promise<MonitoredPatient> {
  const p = await monitoredPatient(dsl, fixed, g, g.templates[program].name, { signedIn: options.signedIn, identity: options.identity })
  if (options.posed ?? true) await pose(g.team.app, p.id, X)
  return p
}

const ids = (ps: MonitoredPatient[]) => ps.map((p) => p.id)
const sorted = (xs: string[]) => [...xs].sort()

/** The identifiers among `all` the open list shows, in display order. */
async function shown(g: ListTeam, all: MonitoredPatient[]): Promise<string[]> {
  return idsShown((await g.team.app.signalsList()).rows, ids(all))
}

/** Waits until the data collection of each patient reads as `ready` says (the clock having moved past the windows). */
async function settled(g: ListTeam, ready: [MonitoredPatient, 'missed' | 'satisfied' | 'nothing'][]): Promise<void> {
  for (const [p, state] of ready) {
    await signalsRowWhen(
      g.team.app,
      p.id,
      (r) => (state === 'nothing' ? r.dataCollection?.nothingExpected === true : (r.dataCollection?.modules ?? []).some((m) => m.state === state)),
      `precondition: the data collection of ${p.id} reads ${state}`,
    )
  }
}

/** Patients A (a missed module), B (every module satisfied) and C (nothing expected) of one program. */
async function collections(dsl: Dsl, fixed: Fixed): Promise<{ g: Programs; a: MonitoredPatient; b: MonitoredPatient; c: MonitoredPatient }> {
  const g = await teamWith(dsl, fixed, [['Module A']])
  const a = await patientOf(dsl, fixed, g, 0)
  const b = await patientOf(dsl, fixed, g, 0, { signedIn: true })
  const c = await patientOf(dsl, fixed, g, 0, { posed: false })
  await fixed.clock.set(at(0))
  expect(await (await patientOnNewDevice(dsl, b.email!)).answerQuestionnaire(g.modules[0][0]), 'Patient B answers the module expected').toBeNull()
  await fixed.clock.set(at(2, '08:00'))
  await teamOnNewDevice(dsl, g.team)
  await settled(g, [
    [a, 'missed'],
    [b, 'satisfied'],
    [c, 'nothing'],
  ])
  return { g, a, b, c }
}

test('T120 AC1 Filter on missing data collection', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const { g, a, b, c } = await collections(dsl, fixed)
  await g.team.app.openSignalsList()
  await g.team.app.filterSignalsList({ kind: 'data collection', values: ['something missing'] })
  expect(await shown(g, [a, b, c]), 'only Patient A remains').toEqual([a.id])
})

test('T120 AC2 A patient with nothing expected matches no collection criterion', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const { g, a, b, c } = await collections(dsl, fixed)
  await g.team.app.openSignalsList()
  await g.team.app.filterSignalsList({ kind: 'data collection', values: ['everything satisfied'] })
  expect(await shown(g, [a, b, c]), 'on everything satisfied, Patient B only: Patient C does not match').toEqual([b.id])
  await g.team.app.filterSignalsList({ kind: 'data collection', values: ['something missing'] })
  expect(await shown(g, [a, b, c]), 'on something missing, Patient A only: Patient C does not match').toEqual([a.id])
})

test('T120 AC3 Filter on the next event', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await teamWith(dsl, fixed, [['Module A']])
  const a = await patientOf(dsl, fixed, g, 0, { posed: false })
  const b = await patientOf(dsl, fixed, g, 0, { posed: false })
  await fixed.clock.set(at(0, '09:00'))
  await teamOnNewDevice(dsl, g.team)
  await pose(g.team.app, a.id, plusDays(X, 1))
  await g.team.app.openSignalsList()
  await g.team.app.filterSignalsList({ kind: 'next event', values: ['tomorrow'] })
  expect(await shown(g, [a, b]), 'on tomorrow, only Patient A remains').toEqual([a.id])
  await g.team.app.filterSignalsList({ kind: 'next event', values: ['nothing coming'] })
  expect(await shown(g, [a, b]), 'on nothing coming instead, only Patient B remains').toEqual([b.id])
})

test('T120 AC4 Several criteria combine, values within one are alternatives', async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  const g = await teamWith(dsl, fixed, [['Module A'], ['Module B'], ['Module C']])
  const a1 = await patientOf(dsl, fixed, g, 0)
  const a2 = await patientOf(dsl, fixed, g, 0, { posed: false })
  const b1 = await patientOf(dsl, fixed, g, 1)
  const c1 = await patientOf(dsl, fixed, g, 2)
  await fixed.clock.set(at(2, '08:00'))
  await teamOnNewDevice(dsl, g.team)
  await settled(g, [
    [a1, 'missed'],
    [b1, 'missed'],
    [c1, 'missed'],
  ])
  await g.team.app.openSignalsList()
  await g.team.app.filterSignalsList({ kind: 'program', values: [g.templates[0].name, g.templates[1].name] })
  await g.team.app.filterSignalsList({ kind: 'data collection', values: ['something missing'] })
  expect(sorted(await shown(g, [a1, a2, b1, c1])), 'the patients of either program who have something missing').toEqual(sorted([a1.id, b1.id]))
})

test('T120 AC5 Remove the criteria', async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  const g = await teamWith(dsl, fixed, [['Module A'], ['Module B']])
  const stem = nameAlias('Moreau')
  const named = (suffix: string) => ({ birthName: `${stem} ${suffix}` })
  const p1 = await patientOf(dsl, fixed, g, 0, { identity: named('Un') })
  const p2 = await patientOf(dsl, fixed, g, 1, { identity: named('Deux') })
  const p3 = await patientOf(dsl, fixed, g, 0, { identity: named('Trois'), posed: false })
  const other = await patientOf(dsl, fixed, g, 0, { identity: { birthName: nameAlias('Bernard') } })
  const all = [p1, p2, p3, other]
  await fixed.clock.set(at(2, '08:00'))
  await teamOnNewDevice(dsl, g.team)
  await settled(g, [
    [p1, 'missed'],
    [p2, 'missed'],
    [other, 'missed'],
  ])
  await g.team.app.openSignalsList()
  await g.team.app.searchSignalsList(stem)
  await g.team.app.filterSignalsList({ kind: 'program', values: [g.templates[0].name] })
  await g.team.app.filterSignalsList({ kind: 'data collection', values: ['something missing'] })
  expect(await shown(g, all), 'precondition: the search and both criteria narrow the list').toEqual([p1.id])
  await g.team.app.removeSignalsListCriterion('program')
  expect(sorted(await shown(g, all)), 'the list is narrowed by the other criterion and my search only').toEqual(sorted([p1.id, p2.id]))
  await g.team.app.removeAllSignalsListCriteria()
  expect(sorted(await shown(g, all)), 'the list is narrowed by my search only').toEqual(sorted([p1.id, p2.id, p3.id]))
  expect((await g.team.app.signalsListCriteria()).query, 'my search is kept').toBe(stem)
})

test('T120 AC6 Sort on a property', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await teamWith(dsl, fixed, [['Module A']])
  const later = await patientOf(dsl, fixed, g, 0, { posed: false })
  const none = await patientOf(dsl, fixed, g, 0, { posed: false })
  const sooner = await patientOf(dsl, fixed, g, 0, { posed: false })
  await fixed.clock.set(at(0, '09:00'))
  await teamOnNewDevice(dsl, g.team)
  await pose(g.team.app, sooner.id, plusDays(X, 2))
  await pose(g.team.app, later.id, plusDays(X, 5))
  await g.team.app.openSignalsList()
  await g.team.app.sortSignalsList('next event')
  expect(await shown(g, [later, none, sooner]), 'the nearest event first, nothing coming last').toEqual([sooner.id, later.id, none.id])
  await g.team.app.reverseSignalsListSort()
  expect(await shown(g, [later, none, sooner]), 'reversed, and nothing coming still last').toEqual([later.id, sooner.id, none.id])
})

test('T120 AC7 Sort on the signals and on the data collection (signals)', async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  // the Module's question raises MODERATE on "Sometimes" and SEVERE on "Often" (rules of its own)
  await fixed.clock.set(at(-3, '08:00'))
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  const rule = ownSignalRule('Nausea graded', 'question', answerScoreIs('1'), 'MODERATE')
  rule.clauses.push({ conditions: [answerScoreIs('2')], raise: 'SEVERE' })
  await ruleOn(dsl, rule, [{ kind: 'question', sensor, question: 'q1' }])
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Nausea check' })
  const template = engineTemplate('Signals follow-up', [{ offset: 0, requests: [engineRequest(module, { close: closeAfter(1) })] }])
  const g: Programs = { ...(await listTeam(dsl, fixed, [template])), templates: [template], modules: [[module]] }
  const quiet = await patientOf(dsl, fixed, g, 0, { posed: false })
  const moderate = await patientOf(dsl, fixed, g, 0, { signedIn: true })
  const severe = await patientOf(dsl, fixed, g, 0, { signedIn: true })
  await fixed.clock.set(at(0))
  await teamOnNewDevice(dsl, g.team)
  for (const [p, choice] of [[moderate, 'Sometimes'], [severe, 'Often']] as const) {
    expect(await answerWith(await patientOnNewDevice(dsl, p.email!), module, [{ choose: choice }]), `the patient answers ${choice}`).toBeNull()
    await signalsRowWhen(g.team.app, p.id, (r) => r.signals.signals.length > 0, `precondition: the signal of the answer ${choice} is shown`)
  }
  await g.team.app.openSignalsList()
  await g.team.app.sortSignalsList('signals')
  expect(await shown(g, [quiet, moderate, severe]), 'the patients whose highest grade is the highest come first').toEqual([severe.id, moderate.id, quiet.id])
})

test('T120 AC7 Sort on the signals and on the data collection (data collection)', async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  // two modules expected at the same moment, raising no signal: 2 / 2, 1 / 2 and 0 / 2 satisfied
  const g = await teamWith(dsl, fixed, [['Module A', 'Module B']])
  const [ma, mb] = g.modules[0]
  const both = await patientOf(dsl, fixed, g, 0, { signedIn: true })
  const none = await patientOf(dsl, fixed, g, 0)
  const one = await patientOf(dsl, fixed, g, 0, { signedIn: true })
  await fixed.clock.set(at(0))
  await teamOnNewDevice(dsl, g.team)
  for (const m of [ma, mb]) expect(await (await patientOnNewDevice(dsl, both.email!)).answerQuestionnaire(m), `the first patient answers ${m}`).toBeNull()
  expect(await (await patientOnNewDevice(dsl, one.email!)).answerQuestionnaire(ma), `the second patient answers ${ma} only`).toBeNull()
  for (const [p, count] of [[both, 2], [one, 1], [none, 0]] as const) {
    await signalsRowWhen(g.team.app, p.id, (r) => r.dataCollection?.count?.satisfied === count, `precondition: ${count} of the 2 modules read satisfied`)
  }
  await g.team.app.openSignalsList()
  await g.team.app.sortSignalsList('data collection')
  expect(await shown(g, [both, none, one]), 'the patients who satisfied the smallest share of their expected modules come first').toEqual([none.id, one.id, both.id])
})

test('T120 AC8 No patient matches the criteria', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await teamWith(dsl, fixed, [['Module A']])
  const a = await patientOf(dsl, fixed, g, 0)
  await fixed.clock.set(at(2, '08:00'))
  await teamOnNewDevice(dsl, g.team)
  await settled(g, [[a, 'missed']])
  await g.team.app.openSignalsList()
  await g.team.app.filterSignalsList({ kind: 'data collection', values: ['everything satisfied'] })
  const view = await g.team.app.signalsList()
  expect([view.rows.length, view.emptyState?.kind], `I am told that no patient matches, read ${JSON.stringify(view.emptyState)}`).toEqual([0, 'no match'])
  expect(view.emptyState?.clearCriteriaOffered, 'I can remove all criteria in one action').toBe(true)
  await g.team.app.removeAllSignalsListCriteria()
  expect(idsShown((await wholeSignalsList(g.team.app)).rows, [a.id]), 'once removed, the patient is listed again').toEqual([a.id])
})
