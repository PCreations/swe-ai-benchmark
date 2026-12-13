import type { Dsl, Grade } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import {
  closeAfter,
  engineRequest,
  engineTemplate,
  gradesOf,
  listTeam,
  type ListTeam,
  monitoredPatient,
  type MonitoredPatient,
  parisAt,
  plusDays,
  pose,
  programModule,
  signalsRowWhen,
  teamOnNewDevice,
} from './given'

// The Signals list (T115) of a practitioner of its own shows on a patient's row the late and missed signals of a module (T113, T114), told
// apart from the signals raised on an answer (T116). Each module is a Module of its own (one numeric question) whose levels are configured
// through the Module operation of the library (developer operation); the patients are not invited (a capture exists whatever the
// notification, T101) and never answer. One control point on the treatment infusion posed on X, its window opening at 10:00
// (Europe/Paris) that day and closing as given.
// The set-up runs on X - 3: once the clock moved on, the list is read on a device signed in afresh (24-hour idle limit, T023).
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

/** The clock at X - 3; a program team of its own whose trial conducts one template per entry (its Module configuring these levels, its window closing `close` days after X). */
async function teamWith(dsl: Dsl, fixed: Fixed, programs: { levels: { late?: Grade; missed?: Grade }; close: number }[]): Promise<ListTeam & { programs: string[] }> {
  await fixed.clock.set(at(-3, '08:00'))
  const templates = []
  for (const program of programs) {
    const module = await programModule(dsl, 'Symptom check')
    if (program.levels.late || program.levels.missed) expect(await dsl.developer.setModuleSignalLevels(module, program.levels), `the Module configures ${JSON.stringify(program.levels)}`).toBeNull()
    templates.push(engineTemplate('Signals follow-up', [{ offset: 0, requests: [engineRequest(module, { close: closeAfter(program.close) })] }]))
  }
  return { ...(await listTeam(dsl, fixed, templates)), programs: templates.map((t) => t.name) }
}

async function patientOf(dsl: Dsl, fixed: Fixed, g: ListTeam, program: string): Promise<MonitoredPatient> {
  const p = await monitoredPatient(dsl, fixed, g, program)
  await pose(g.team.app, p.id, X)
  return p
}

test('T118 AC1 A missed module shows its signal', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await teamWith(dsl, fixed, [{ levels: { missed: 'SEVERE' }, close: 1 }])
  const a = await patientOf(dsl, fixed, g, g.programs[0])
  await fixed.clock.set(at(2, '08:00'))
  await teamOnNewDevice(dsl, g.team)
  const row = await signalsRowWhen(g.team.app, a.id, (r) => gradesOf(r, 'missed').length > 0, "the row of Patient A shows the module's missed signal")
  expect(gradesOf(row, 'missed'), `with its level, read ${JSON.stringify(row.signals)}`).toEqual(['SEVERE'])
})

test('T118 AC2 A late module shows its signal', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await teamWith(dsl, fixed, [{ levels: { late: 'MODERATE' }, close: 2 }])
  const a = await patientOf(dsl, fixed, g, g.programs[0])
  await fixed.clock.set(at(1))
  await teamOnNewDevice(dsl, g.team)
  const row = await signalsRowWhen(g.team.app, a.id, (r) => gradesOf(r, 'late').length > 0, "the row of Patient A shows the module's late signal")
  expect(gradesOf(row, 'late'), `with its level, read ${JSON.stringify(row.signals)}`).toEqual(['MODERATE'])
})

test('T118 AC3 A module that raises no late or missed signal shows nothing', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  // Patient C's module configures a missed level and expires at the same moment: its signal shows the expiries were evaluated
  const g = await teamWith(dsl, fixed, [
    { levels: {}, close: 1 },
    { levels: { missed: 'SEVERE' }, close: 1 },
  ])
  const b = await patientOf(dsl, fixed, g, g.programs[0])
  const c = await patientOf(dsl, fixed, g, g.programs[1])
  await fixed.clock.set(at(2, '08:00'))
  await teamOnNewDevice(dsl, g.team)
  await signalsRowWhen(g.team.app, c.id, (r) => gradesOf(r, 'missed').length > 0, "precondition: the row of Patient C shows its module's missed signal")
  const row = await signalsRowWhen(g.team.app, b.id, () => true, 'the row of Patient B is shown')
  expect(gradesOf(row, 'missed'), `the row of Patient B shows no missed signal, read ${JSON.stringify(row.signals)}`).toEqual([])
})
