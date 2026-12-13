import type { Dsl, EvaluationEntry, Practitioner } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import {
  closeAfter,
  type Engine,
  engineFollowing,
  engineFollowingModules,
  engineRequest,
  evaluationEntriesOf,
  fold,
  monitoredPatient,
  parisAt,
  plusDays,
  pose,
  practitionerOnNewDevice,
  programModule,
} from './given'

// Each patient follows a template of its own (Europe/Paris, the organization's Timezone too) whose control points sit on days of the
// treatment infusion posed on X, each requesting the patient's Modules (of their own, one numeric question each) in a window opening at
// 10:00 that day and closing two days after it. The set-up runs at 08:00 on X - 3; the evaluation list is read on X + 1 at 10:05 on a
// practitioner's device signed in afresh, when the modules of both days are available (no one answers).
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

/** A patient following these Modules of their own on control points of days X and X + 1 (`days`). */
async function following(dsl: Dsl, fixed: Fixed, labels: string[], days = [0, 1]): Promise<Engine> {
  await fixed.clock.set(at(-3, '08:00'))
  const modules: string[] = []
  for (const label of labels) modules.push(await programModule(dsl, label))
  const g = await engineFollowingModules(dsl, fixed, modules, (ms) => days.map((offset) => ({ offset, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) })), { invite: false })
  await pose(g.team.app, g.id, X)
  return g
}

/** On X + 1, a device signed in afresh, the patient's evaluation list open. */
async function listAt(dsl: Dsl, fixed: Fixed, g: Engine): Promise<{ app: Practitioner; entries: EvaluationEntry[] }> {
  await fixed.clock.set(at(1))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  return { app, entries: await evaluationEntriesOf(app, g.id) }
}

const key = (e: EvaluationEntry) => `${fold(e.module)} | ${e.date} | ${e.text}`
const of = (entries: EvaluationEntry[], modules: string[]) => entries.filter((e) => modules.some((m) => fold(m) === fold(e.module)))

test('T133 AC1 Keep one module in view', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await following(dsl, fixed, ['Module A', 'Module B', 'Module C', 'Module D'])
  const [kept, , back] = g.modules
  const { app, entries } = await listAt(dsl, fixed, g)
  expect(entries.length, `precondition: the four modules of both days are listed, read ${JSON.stringify(entries)}`).toBe(8)
  for (const m of g.modules.filter((m) => m !== kept)) await app.showEvaluationModule(m, false)
  const one = await app.evaluationEntries()
  expect(one.map(key), 'the list keeps only the entries of that module').toEqual(of(entries, [kept]).map(key))
  const display = await app.evaluationDisplay()
  expect(display.hiddenCount, `"Display" reads three modules hidden, read "${display.text}"`).toBe(3)
  await app.showEvaluationModule(back, true)
  expect((await app.evaluationEntries()).map(key), 'the entries of the module shown again come back in their place among the entries').toEqual(of(entries, [kept, back]).map(key))
})

test('T133 AC1 Keep one module in view (the switches in the order the program requests them)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await following(dsl, fixed, ['Module A', 'Module B', 'Module C'])
  const { app } = await listAt(dsl, fixed, g)
  const display = await app.evaluationDisplay()
  expect(display.offered, 'precondition: "Display" is offered').toBe(true)
  expect(display.switches.map((s) => fold(s.module)), `one switch for each of the three, in the order in which the program requests them, read ${JSON.stringify(display.switches)}`).toEqual(g.modules.map(fold))
  expect(display.switches.every((s) => s.on), 'every switch is on at first').toBe(true)
})

test('T133 AC1 Keep one module in view (the module open in the side panel)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await following(dsl, fixed, ['Module A', 'Module B'])
  const [open] = g.modules
  const { app } = await listAt(dsl, fixed, g)
  await app.openModuleEvaluation(open)
  expect((await app.evaluationSidePanel())?.kind, 'precondition: the module is open in the side panel').toBe('module')
  await app.showEvaluationModule(open, false)
  expect(of(await app.evaluationEntries(), [open]), 'its entries leave the list').toEqual([])
  const panel = await app.evaluationSidePanel()
  expect([panel?.kind, fold(panel?.title ?? '')], `the side panel keeps reading the module, read ${JSON.stringify(panel)}`).toEqual(['module', fold(open)])
})

test('T133 AC2 Every module hidden', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await following(dsl, fixed, ['Module A', 'Module B'])
  const { app } = await listAt(dsl, fixed, g)
  for (const m of g.modules) await app.showEvaluationModule(m, false)
  expect(await app.evaluationEntries(), 'no entry is left').toEqual([])
  fixed.text.same((await app.evaluationListNotice())?.text, 'Every module is hidden. Turn one back on in Display.')
})

test('T133 AC3 Another patient starts from every module', async ({ dsl, fixed }) => {
  test.setTimeout(480_000)
  const g = await following(dsl, fixed, ['Module A', 'Module B'])
  const other = await monitoredPatient(dsl, fixed, g, g.program)
  await pose(g.team.app, other.id, X)
  const { app } = await listAt(dsl, fixed, g)
  await app.showEvaluationModule(g.modules[0], false)
  expect(of(await app.evaluationEntries(), [g.modules[0]]), 'precondition: a module is hidden in the first patient\'s evaluations').toEqual([])
  const entries = await evaluationEntriesOf(app, other.id)
  expect(g.modules.map((m) => of(entries, [m]).length > 0), `every module of the other patient's evaluations is shown, read ${JSON.stringify(entries)}`).toEqual([true, true])
  const display = await app.evaluationDisplay()
  expect(display.switches.map((s) => s.on), `every switch is on, read ${JSON.stringify(display)}`).toEqual([true, true])
})

test('T133 AC4 No filter for a single module', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  const g = await following(dsl, fixed, ['Module A'])
  const { app, entries } = await listAt(dsl, fixed, g)
  expect(entries.map((e) => fold(e.module)), 'the only module stays in view').toEqual([fold(g.modules[0]), fold(g.modules[0])])
  expect((await app.evaluationDisplay()).offered, 'the "Display" menu is not offered').toBe(false)
})

test('T133 AC4 No filter for a single module (no module available yet)', async ({ dsl, fixed }) => {
  test.setTimeout(420_000)
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowing(dsl, fixed, (ms) => [{ offset: 5, requests: ms.map((m) => engineRequest(m, { close: closeAfter(1) })) }], { count: 2, invite: false })
  await pose(g.team.app, g.id, X)
  const { app, entries } = await listAt(dsl, fixed, g)
  expect(entries, 'precondition: no module is available to the patient yet').toEqual([])
  expect((await app.evaluationDisplay()).offered, 'the "Display" menu is not offered either').toBe(false)
})
