import type { Dsl, EvaluationEntry, Practitioner } from '../dsl'
import { test, expect, alias, type Fixed } from '../fixed'
import {
  answerWith,
  cancelEventOn,
  closeAfter,
  ddmmyyyy,
  type Engine,
  type EngineControlPoint,
  engineFollowing,
  engineFollowingModules,
  engineRequest,
  evaluationEntriesOf,
  fold,
  libraryKey,
  openEventOn,
  ownModule,
  PAIN_24H,
  parisAt,
  patientOnNewDevice,
  plusDays,
  pose,
  practitionerOnNewDevice,
  programModule,
  programTeam,
  trialConducting,
} from './given'

// Each patient follows a template of its own (Europe/Paris, the organization's Timezone too) whose control points sit on days of the
// treatment infusion posed on X; each request's window opens at 10:00 on its day (earlier when stated) and closes as given. Modules are of
// their own (one numeric question each) unless stated. The set-up runs at 08:00 on X - 3; the clock is then moved to the moments stated and
// the evaluation list is read on a practitioner's device signed in afresh. A capture exists whatever the notification (T101), so patients
// are invited only to answer.
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

async function following(dsl: Dsl, fixed: Fixed, points: (modules: string[]) => EngineControlPoint[], options: { count?: number; signedIn?: boolean } = {}): Promise<Engine> {
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowing(dsl, fixed, points, options)
  await pose(g.team.app, g.id, X)
  return g
}

/** At `instant`, the patient answers `module` on a new device. */
async function answer(dsl: Dsl, fixed: Fixed, g: Engine, module: string, instant: string): Promise<void> {
  await fixed.clock.set(instant)
  expect(await (await patientOnNewDevice(dsl, g.email!)).answerQuestionnaire(module), `the patient answers ${module}`).toBeNull()
}

/** At `instant`, the entries of the patient's evaluation list showing `module` (all when absent), read on a device signed in afresh. */
async function entriesAt(dsl: Dsl, fixed: Fixed, g: Engine, instant: string, module?: string): Promise<EvaluationEntry[]> {
  await fixed.clock.set(instant)
  const entries = await evaluationEntriesOf(await practitionerOnNewDevice(dsl, g.team.email), g.id)
  return module === undefined ? entries : entries.filter((e) => fold(e.module) === fold(module))
}

const dated = (entries: EvaluationEntry[]) => entries.map((e) => [e.date, e.state])

test('T128 AC1 An answered module, dated with its answer (answered by its due day)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { open: -2, close: closeAfter(2) })] }], { signedIn: true })
  await answer(dsl, fixed, g, g.modules[0], at(-1))
  const entries = await entriesAt(dsl, fixed, g, at(10), g.modules[0])
  expect(dated(entries), `dated with the day of the answer, not its due day, and satisfied, read ${JSON.stringify(entries)}`).toEqual([[ddmmyyyy(plusDays(X, -1)), 'satisfied']])
})

test('T128 AC1 An answered module, dated with its answer (answered after its due day)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(3) })] }], { signedIn: true })
  await answer(dsl, fixed, g, g.modules[0], at(2))
  const entries = await entriesAt(dsl, fixed, g, at(10), g.modules[0])
  expect(dated(entries), `dated with the day of the answer, and satisfied late, read ${JSON.stringify(entries)}`).toEqual([[ddmmyyyy(plusDays(X, 2)), 'satisfied late']])
})

test('T128 AC1 An answered module, dated with its answer (satisfied late is decided on the day)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const S = '2027-09-14'
  await fixed.clock.set(parisAt(plusDays(S, -3), '08:00'))
  const g = await engineFollowing(dsl, fixed, (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) }], { count: 2, signedIn: true })
  await pose(g.team.app, g.id, S)
  const [before, after] = g.modules
  await answer(dsl, fixed, g, before, parisAt(S, '23:50'))
  await answer(dsl, fixed, g, after, parisAt(plusDays(S, 1), '00:10'))
  const entries = await entriesAt(dsl, fixed, g, parisAt(plusDays(S, 10), '10:05'))
  const of = (m: string) => entries.filter((e) => fold(e.module) === fold(m)).map((e) => e.state)
  expect([of(before), of(after)], `answered on 14 September at 23:50: satisfied; on 15 September at 00:10: satisfied late, read ${JSON.stringify(entries)}`).toEqual([['satisfied'], ['satisfied late']])
})

test('T128 AC1 An answered module, dated with its answer (relative days)', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const g = await following(dsl, fixed, ([m]) => [0, 1, 6].map((offset) => ({ offset, requests: [engineRequest(m, { close: closeAfter(1) })] })), { signedIn: true })
  for (const n of [0, 1, 6]) await answer(dsl, fixed, g, g.modules[0], at(n))
  const entries = await entriesAt(dsl, fixed, g, at(7), g.modules[0])
  expect(entries.map((e) => e.state), `precondition: the three answers are listed, read ${JSON.stringify(entries)}`).toEqual(['satisfied', 'satisfied', 'satisfied'])
  fixed.text.same(entries[0].date, 'Yesterday')
  fixed.text.same(entries[1].date, '6 days ago')
  expect(entries[2].date, 'answered 7 days ago: the date of the answer').toBe(ddmmyyyy(X))
})

test('T128 AC2 An unanswered module, dated with its due day (awaited)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { open: -2, close: closeAfter(2) })] }])
  const entries = await entriesAt(dsl, fixed, g, at(-1), g.modules[0])
  expect(entries.map((e) => e.state), `made available, unanswered, its due day not passed: awaited, read ${JSON.stringify(entries)}`).toEqual(['awaited'])
  fixed.text.same(entries[0].date, 'Tomorrow')
})

test('T128 AC2 An unanswered module, dated with its due day (late)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] }])
  const entries = await entriesAt(dsl, fixed, g, at(1), g.modules[0])
  expect(entries.map((e) => e.state), `unanswered after its due day, its window still open: late, read ${JSON.stringify(entries)}`).toEqual(['late'])
  fixed.text.same(entries[0].date, 'Yesterday')
})

test('T128 AC2 An unanswered module, dated with its due day (missed, made available or not)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  // the window of day X opens while the clock stands in it (made available), the one of day X + 3 opens and closes while nothing runs
  const g = await following(dsl, fixed, ([m]) => [0, 3].map((offset) => ({ offset, requests: [engineRequest(m, { close: closeAfter(1) })] })))
  await fixed.clock.set(at(0))
  const entries = await entriesAt(dsl, fixed, g, at(10), g.modules[0])
  expect(dated(entries), `each window closed without an answer, made available or not: dated with its due day, missed, read ${JSON.stringify(entries)}`).toEqual([
    [ddmmyyyy(plusDays(X, 3)), 'missed'],
    [ddmmyyyy(X), 'missed'],
  ])
})

test('T128 AC2 An unanswered module, dated with its due day (relative days)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [0, 1, 2, 6, 7].map((offset) => ({ offset, requests: [engineRequest(m, { open: -7, close: closeAfter(1) })] })))
  const entries = await entriesAt(dsl, fixed, g, at(0), g.modules[0])
  expect(entries.map((e) => e.state), `precondition: five awaited modules, read ${JSON.stringify(entries)}`).toEqual(['awaited', 'awaited', 'awaited', 'awaited', 'awaited'])
  expect(entries[0].date, 'due in 7 days: the due date').toBe(ddmmyyyy(plusDays(X, 7)))
  for (const [i, label] of [[1, 'In 6 days'], [2, 'In 2 days'], [3, 'Tomorrow'], [4, 'Today']] as const) fixed.text.same(entries[i].date, label)
})

test("T128 AC3 The entry's title, then its state and its control point (the name for the practitioner)", async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const name = alias('Wellbeing check · early signs of relapse')
  const practitionerName = alias('Wellbeing check')
  const key = libraryKey('Wellbeing check')
  const plain = await programModule(dsl, 'Wellbeing base')
  const blocks = (await dsl.developer.module(plain))!.blocks.map((b) => ({ kind: 'question' as const, sensor: b.sensor!, required: true }))
  expect(await dsl.developer.provisionModule({ key, name, practitionerName, technicalIdentifier: key, channel: 'pro', blocks }), 'the module is provisioned with its name for the practitioner').toBeNull()
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowingModules(dsl, fixed, [name], ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] }])
  await pose(g.team.app, g.id, X)
  const entries = await entriesAt(dsl, fixed, g, at(0))
  expect(entries.map((e) => e.module), `its entry is titled with its name for the practitioner, read ${JSON.stringify(entries)}`).toEqual([practitionerName])
})

test("T128 AC3 The entry's title, then its state and its control point (the control point's occurrence name)", async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, occurrenceName: 'Month 3', requests: [engineRequest(m, { close: closeAfter(2) })] }])
  const [entry] = await entriesAt(dsl, fixed, g, at(1), g.modules[0])
  expect(entry?.state, 'precondition: the module is late').toBe('late')
  const text = fold(entry.text)
  expect(text.indexOf('late') >= 0 && text.indexOf('late') < text.indexOf('month 3'), `it reads its state, then the control point's name, read "${entry.text}"`).toBe(true)
})

test("T128 AC3 The entry's title, then its state and its control point (the program's name)", async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] }])
  const [entry] = await entriesAt(dsl, fixed, g, at(1), g.modules[0])
  const text = fold(entry?.text ?? '')
  expect(text.indexOf('late') >= 0 && text.indexOf('late') < text.indexOf(fold(g.program)), `no occurrence name: it reads its state, then the program's name, read "${entry?.text}"`).toBe(true)
})

test('T128 AC4 Neither an upcoming module nor a cancelled request (upcoming)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [0, 5].map((offset) => ({ offset, requests: [engineRequest(m, { close: closeAfter(1) })] })))
  const entries = await entriesAt(dsl, fixed, g, at(0), g.modules[0])
  expect(entries.map((e) => e.date), `the module requested on day X + 5, not made available yet, has no entry, read ${JSON.stringify(entries)}`).toEqual([expect.anything()])
  fixed.text.same(entries[0].date, 'Today')
})

test('T128 AC4 Neither an upcoming module nor a cancelled request (cancelled with its patient event)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] }])
  expect(await entriesAt(dsl, fixed, g, at(0), g.modules[0]), 'precondition: the module is available, listed').toHaveLength(1)
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openAgenda()
  await cancelEventOn(app, X)
  expect(await evaluationEntriesOf(app, g.id).then((es) => es.filter((e) => fold(e.module) === fold(g.modules[0]))), 'its request cancelled with the infusion: no entry').toEqual([])
})

test('T128 AC4 Neither an upcoming module nor a cancelled request (withdrawn)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(2) })] }])
  expect(await entriesAt(dsl, fixed, g, at(0), g.modules[0]), 'precondition: the module is available, listed').toHaveLength(1)
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openAgenda()
  await openEventOn(app, X)
  await app.startDeletingEvent()
  expect(await app.confirmEventDeletion(), 'the infusion is deleted').toBeNull()
  expect(await evaluationEntriesOf(app, g.id).then((es) => es.filter((e) => fold(e.module) === fold(g.modules[0]))), 'its request withdrawn: no entry').toEqual([])
})

test('T128 AC5 An entry never reads the answers', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  // "Almost constantly" on the frequency of the seeded "General pain · 24 hours" raises EXTREME (T111); the other module has no rule
  const pain = await ownModule(dsl, [{ kind: 'question', sensor: PAIN_24H, required: true }], { label: 'Pain check' })
  const plain = await programModule(dsl)
  await fixed.clock.set(at(-3, '08:00'))
  const g = await engineFollowingModules(dsl, fixed, [pain, plain], (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) }], { signedIn: true })
  await pose(g.team.app, g.id, X)
  await fixed.clock.set(at(0))
  const patient = await patientOnNewDevice(dsl, g.email!)
  expect(await answerWith(patient, pain, [{ choose: 'Almost constantly' }, { choose: 'None' }, { choose: 'Not at all' }]), 'the pain module is answered, raising an EXTREME signal').toBeNull()
  expect(await patient.answerQuestionnaire(plain), 'the other module is answered, raising none').toBeNull()
  const entries = await entriesAt(dsl, fixed, g, at(1))
  const of = (m: string) => entries.find((e) => fold(e.module) === fold(m))
  expect([of(pain)?.state, of(plain)?.state], `both entries read satisfied, alike, read ${JSON.stringify(entries)}`).toEqual(['satisfied', 'satisfied'])
  const said = entries.map((e) => `${e.module} ${e.date} ${e.text}`).join(' ').toLowerCase()
  expect(['extreme', 'severe', 'moderate', 'signal', 'score'].filter((w) => said.includes(w)), `no entry reads a grade, a score or a signal, read "${said}"`).toEqual([])
})

test('T128 AC6 The most recent first (different dates)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [
    { offset: -1, requests: [engineRequest(m, { close: closeAfter(1) })] },
    { offset: 1, requests: [engineRequest(m, { open: -2, close: closeAfter(1) })] },
  ], { signedIn: true })
  await answer(dsl, fixed, g, g.modules[0], at(-1))
  const entries = await entriesAt(dsl, fixed, g, at(0), g.modules[0])
  expect(dated(entries).map(([, s]) => s), `the due day to come first, then the answer of yesterday, read ${JSON.stringify(entries)}`).toEqual(['awaited', 'satisfied'])
})

test('T128 AC6 The most recent first (answered the same day)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) }], { count: 2, signedIn: true })
  const [first, last] = g.modules
  await answer(dsl, fixed, g, first, at(0))
  await answer(dsl, fixed, g, last, at(0, '11:05'))
  const entries = await entriesAt(dsl, fixed, g, at(1))
  expect(entries.map((e) => fold(e.module)), 'the module answered last comes first').toEqual([fold(last), fold(first)])
})

test('T128 AC6 The most recent first (an answered module before an unanswered one)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) }], { count: 2, signedIn: true })
  const [unanswered, answered] = g.modules
  await answer(dsl, fixed, g, answered, at(0))
  const entries = await entriesAt(dsl, fixed, g, at(0, '11:00'))
  expect(entries.map((e) => fold(e.module)), `both dated today: the answered module comes first, read ${JSON.stringify(entries)}`).toEqual([fold(answered), fold(unanswered)])
})

test('T128 AC6 The most recent first (the module the program requests last)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) }], { count: 2 })
  const [requestedFirst, requestedLast] = g.modules
  const entries = await entriesAt(dsl, fixed, g, at(0))
  expect(entries.map((e) => fold(e.module)), `unanswered on the same due day: the module the program requests last comes first, read ${JSON.stringify(entries)}`).toEqual([fold(requestedLast), fold(requestedFirst)])
  // not observable: two modules answered at the same instant - two answers sent from the patient app cannot be given the same instant
})

test('T128 AC7 Open a module from its entry', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, (ms) => [{ offset: 0, requests: ms.map((m) => engineRequest(m, { close: closeAfter(2) })) }], { count: 2 })
  await fixed.clock.set(at(0))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  const entries = await evaluationEntriesOf(app, g.id)
  const index = entries.findIndex((e) => fold(e.module) === fold(g.modules[0]))
  expect(index, 'precondition: the module is listed').toBeGreaterThanOrEqual(0)
  await app.openModuleEvaluation(g.modules[0])
  const panel = await app.evaluationSidePanel()
  expect(panel?.kind, `the module's view opens in the side panel, with no control point step, read ${JSON.stringify(panel)}`).toBe('module')
  expect(fold(panel!.title), "titled with the module's name").toBe(fold(g.modules[0]))
  expect(await app.selectedEvaluationEntry(), 'its entry is identified as the selected one').toBe(index)
})

test('T128 AC8 No module available yet', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 5, requests: [engineRequest(m, { close: closeAfter(1) })] }])
  await fixed.clock.set(at(0))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  await app.openEvaluations()
  expect(await app.evaluationEntries(), 'no entry').toEqual([])
  expect((await app.evaluationListNotice())?.kind, 'I am told that no module is available to the patient yet').toBe('no module available')
})

test('T128 AC8 No module available yet (never said while loading)', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await following(dsl, fixed, (ms) => [0, 1, 2].map((offset) => ({ offset, requests: ms.map((m) => engineRequest(m, { close: closeAfter(1) })) })), { count: 3 })
  await fixed.clock.set(at(3))
  const app = await practitionerOnNewDevice(dsl, g.team.email)
  await app.openPatient(g.id)
  const watched = await app.openEvaluationsWatching()
  expect(watched.noticesSeen, 'while the evaluations load, the list never reads that no module is available').not.toContain('no module available')
  expect((await app.evaluationEntries()).length, 'precondition: the patient has modules').toBeGreaterThan(0)
})

// not observable: T128 AC9 (Error when the evaluations cannot be read) - a failure to read the evaluations cannot be provoked from outside
// the product

test('T128 AC10 Error when consulting the evaluations of a patient outside my scope', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const g = await following(dsl, fixed, ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(1) })] }])
  await g.team.app.openPatient(g.id)
  const address = await g.team.app.retainPatientRecordAddress()
  expect((await g.team.app.requestPatientEvaluations(address)).error, 'precondition: within reach, the evaluations are read').toBeNull()
  const outsider: Practitioner = (await programTeam(dsl, fixed, (await trialConducting(dsl, ['Other follow-up'], 'BOREAL-1')).trial, { on: dsl.device(alias('outsider')).practitioner })).app
  const unknown = await outsider.requestPatientEvaluations(await outsider.unknownPatientRecordAddress())
  expect(unknown.error, "precondition: an unknown patient's evaluations are refused").toBeTruthy()
  const read = await outsider.requestPatientEvaluations(address)
  expect(read.entries, 'the evaluations are not returned').toBeNull()
  expect(fold(read.error ?? ''), `an error is returned, the same as for a patient that does not exist ("${unknown.error}"), read "${read.error}"`).toBe(fold(unknown.error ?? ''))
})
