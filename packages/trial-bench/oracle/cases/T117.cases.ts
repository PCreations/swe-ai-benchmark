import type { DataCollectionCell, Dsl, ProgramTemplateInput, ScenarioInput } from '../dsl'
import { test, expect, alias, type Fixed } from '../fixed'
import {
  closeAfter,
  daysOffset,
  type EngineControlPoint,
  engineRequest,
  engineTemplate,
  fold,
  libraryKey,
  LYMPHODEPLETION,
  listTeam,
  type ListTeam,
  monitoredPatient,
  type MonitoredPatient,
  namesDay,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  programModule,
  signalsRowWhen,
  teamOnNewDevice,
} from './given'

// The Signals list (T115) of a practitioner of its own shows, on each patient's row, the data collection of the current follow-up moment
// of each program scenario (T117), read from the module's capture (T086 as T101 states it). Each module is a Module of its own (one numeric
// question); the template's control points sit on days of the treatment infusion posed on X, each window opening at 10:00 (Europe/Paris)
// that day and closing as given. The data collection follows the clock with no gesture, so rows are read again until settled.
// The set-up runs on X - 3: once the clock moved on, the list is read on a device signed in afresh (24-hour idle limit, T023).
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

interface Moments extends ListTeam {
  template: ProgramTemplateInput
  modules: string[]
}

/** The clock at X - 3; Modules of their own (`labels`), a program team of its own following a template with these control points. */
async function moments(dsl: Dsl, fixed: Fixed, labels: string[], points: (modules: string[]) => EngineControlPoint[]): Promise<Moments> {
  await fixed.clock.set(at(-3, '08:00'))
  const modules: string[] = []
  for (const label of labels) modules.push(await programModule(dsl, label))
  const template = engineTemplate('Signals follow-up', points(modules))
  return { ...(await listTeam(dsl, fixed, [template])), template, modules }
}

/** A patient of the team following its template (signed in when asked), the infusion posed on X. */
async function patientOf(dsl: Dsl, fixed: Fixed, g: Moments, signedIn = false): Promise<MonitoredPatient> {
  const p = await monitoredPatient(dsl, fixed, g, g.template.name, { signedIn })
  await pose(g.team.app, p.id, X)
  return p
}

/** The data collection of the patient's row once `ready` holds for it. */
async function collectionWhen(g: ListTeam, p: MonitoredPatient, ready: (c: DataCollectionCell) => boolean, message: string): Promise<DataCollectionCell> {
  const row = await signalsRowWhen(g.team.app, p.id, (r) => r.dataCollection !== null && ready(r.dataCollection), message)
  return row.dataCollection!
}

const names = (c: DataCollectionCell) => c.modules.map((m) => fold(m.module))
const cell = (c: DataCollectionCell, module: string) => c.modules.find((m) => fold(m.module) === fold(module))

test('T117 AC1 Show the modules of the current follow-up moment', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await moments(dsl, fixed, ['Module A', 'Module B'], (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) }])
  const [a, b] = g.modules
  const p = await patientOf(dsl, fixed, g, true)
  await fixed.clock.set(at(0))
  await teamOnNewDevice(dsl, g.team)
  expect(await (await patientOnNewDevice(dsl, p.email!)).answerQuestionnaire(a), 'the patient answers Module A').toBeNull()
  const c = await collectionWhen(g, p, (x) => cell(x, a)?.state === 'satisfied', 'Module A is satisfied')
  expect(names(c), `the modules of the current moment, in program time, read ${JSON.stringify(c)}`).toEqual([fold(a), fold(b)])
  expect([cell(c, a)!.shownAs, cell(c, b)!.shownAs], 'Module A is shown satisfied and Module B awaited').toEqual(['satisfied', 'awaited'])
  expect(cell(c, b)!.state, 'Module B reads awaited on demand').toBe('awaited')
  expect(c.count, 'one of the two expected modules was satisfied').toEqual({ satisfied: 1, expected: 2 })
  expect(namesDay(cell(c, a)!.answeredOn, X), `the day Module A was answered is readable, read "${cell(c, a)!.answeredOn}"`).toBe(true)
})

test('T117 AC2 A missed module is a monitoring gap', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await moments(dsl, fixed, ['Module A'], ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(1) })] }])
  const p = await patientOf(dsl, fixed, g)
  await fixed.clock.set(at(2, '08:00'))
  await teamOnNewDevice(dsl, g.team)
  const c = await collectionWhen(g, p, (x) => cell(x, g.modules[0])?.state === 'missed', 'Module A is missed')
  expect(cell(c, g.modules[0])!.shownAs, 'it is shown as missed, apart from the satisfied, awaited and late ones').toBe('missed')
})

test('T117 AC3 A late module is shown as late', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await moments(dsl, fixed, ['Module B'], ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] }])
  const p = await patientOf(dsl, fixed, g)
  await fixed.clock.set(at(1))
  await teamOnNewDevice(dsl, g.team)
  const c = await collectionWhen(g, p, (x) => cell(x, g.modules[0])?.state === 'late', 'Module B reads late on demand')
  expect(cell(c, g.modules[0])!.shownAs, 'it is shown the same way as an awaited one').toBe('awaited')
})

test('T117 AC4 A later moment makes the earlier one obsolete', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await moments(dsl, fixed, ['Module A', 'Module B'], ([a, b]) => [
    { offset: 0, requests: [engineRequest(a, { close: closeAfter(1) })] },
    { offset: 3, requests: [engineRequest(b, { close: closeAfter(2) })] },
  ])
  const p = await patientOf(dsl, fixed, g)
  await fixed.clock.set(at(3))
  await teamOnNewDevice(dsl, g.team)
  const c = await collectionWhen(g, p, (x) => cell(x, g.modules[1]) !== undefined, 'the next moment is shown')
  expect(names(c), `only the modules of the next moment are shown, read ${JSON.stringify(c)}`).toEqual([fold(g.modules[1])])
})

test('T117 AC5 Two moments shown at once', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await moments(dsl, fixed, ['Module A', 'Module B'], ([a, b]) => [
    { offset: 0, requests: [engineRequest(a, { close: closeAfter(5) })] },
    { offset: 3, requests: [engineRequest(b, { close: closeAfter(2) })] },
  ])
  const p = await patientOf(dsl, fixed, g)
  await fixed.clock.set(at(3))
  await teamOnNewDevice(dsl, g.team)
  const c = await collectionWhen(g, p, (x) => cell(x, g.modules[1]) !== undefined, 'the next moment is shown')
  expect(names(c), `Module A of the earlier moment and Module B of the next one, in program time, read ${JSON.stringify(c)}`).toEqual(g.modules.map(fold))
  expect(c.count?.expected, 'the count covers the modules of both moments').toBe(2)
})

test('T117 AC6 A moment not yet opened is not shown', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await moments(dsl, fixed, ['Module A', 'Module B'], ([a, b]) => [
    { offset: 0, requests: [engineRequest(a, { close: closeAfter(2) })] },
    { offset: 7, requests: [engineRequest(b, { close: closeAfter(2) })] },
  ])
  const p = await patientOf(dsl, fixed, g)
  await fixed.clock.set(at(1))
  await teamOnNewDevice(dsl, g.team)
  const c = await collectionWhen(g, p, (x) => cell(x, g.modules[0]) !== undefined, 'the current moment is shown')
  expect(cell(c, g.modules[1]), `none of the modules of the moment opening next week is shown, read ${JSON.stringify(c)}`).toBeUndefined()
})

test('T117 AC7 A cancelled expectation is not shown', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  // two scenarios: Module A around the treatment infusion of X, Module B around the lymphodepletion cure of X; cancelling the cure
  // cancels the expectation of Module B
  await fixed.clock.set(at(-3, '08:00'))
  const a = await programModule(dsl, 'Module A')
  const b = await programModule(dsl, 'Module B')
  const template = engineTemplate('Signals follow-up', [{ offset: 0, requests: [engineRequest(a, { close: closeAfter(2) })] }])
  const second: ScenarioInput = {
    name: alias('Around the cure'),
    anchor: { kind: 'patient event', eventType: 'cure', subType: 'lymphodepletion', catchUp: false },
    steps: [{ kind: 'explicit', label: null, sourceEvent: null, controlPoints: [{ id: libraryKey('cure-day'), offset: daysOffset(0), occurrenceName: null, requests: [engineRequest(b, { close: closeAfter(2) })] }] }],
  }
  template.scenarios.push(second)
  const g = await listTeam(dsl, fixed, [template])
  const p = await monitoredPatient(dsl, fixed, g, template.name)
  await pose(g.team.app, p.id, X)
  await pose(g.team.app, p.id, X, 'cure', 'lymphodepletion')
  await fixed.clock.set(at(0))
  await teamOnNewDevice(dsl, g.team)
  await collectionWhen(g, p, (x) => cell(x, b) !== undefined, 'precondition: Module B is expected')
  await g.team.app.openPatient(p.id)
  await g.team.app.openAgenda()
  const cards = (await g.team.app.agenda()).cards.filter((card) => card.day === X && fold(card.label).includes(fold(LYMPHODEPLETION)))
  expect(cards.length, 'precondition: the cure is in the agenda').toBe(1)
  await cancelEventOnLabel(g, X, cards[0].label)
  const c = await collectionWhen(g, p, (x) => cell(x, b) === undefined, 'Module B, cancelled, is no longer shown')
  expect(c.count?.expected, `it is not counted among the expected modules, read ${JSON.stringify(c)}`).toBe(1)
})

/** In the open agenda, cancels the event of `day` whose card reads `label`. */
async function cancelEventOnLabel(g: ListTeam, day: string, label: string): Promise<void> {
  const app = g.team.app
  await app.openAgendaEvent(day, label)
  await app.startCancellingEvent()
  expect(await app.confirmEventCancellation(), 'the cure is cancelled').toBeNull()
}

test('T117 AC8 Nothing is expected', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await moments(dsl, fixed, ['Module A'], ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(1) })] }])
  // no infusion is posed: no follow-up moment of the scenario is open
  const p = await monitoredPatient(dsl, fixed, g, g.template.name)
  const c = await collectionWhen(g, p, () => true, 'the data collection is shown')
  expect([c.nothingExpected, c.modules], `I see that nothing is expected, read ${JSON.stringify(c)}`).toEqual([true, []])
})
