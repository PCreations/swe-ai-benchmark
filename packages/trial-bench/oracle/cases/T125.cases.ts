import type { CatalogTrial, Dsl, PatientIdentityInput, ProgramTemplateInput, ReviewStatus } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import {
  closeAfter,
  engineRequest,
  engineTemplate,
  idsShown,
  listTeam,
  type ListTeam,
  monitoredPatient,
  type MonitoredPatient,
  nameAlias,
  parisAt,
  plusDays,
  pose,
  programModule,
  setFromList,
  typedOrganization,
  wholePatient,
  wholeSignalsList,
} from './given'

// The Signals list (T115) of a practitioner of its own holds only that scenario's monitored patients (each following a template of its own,
// Europe/Paris, windows at 10:00). Statuses are set by hand from the list (T122); no patient answers, so no signal sets a status. Names are
// unique letter-only aliases: "Alpha ..." sorts before "Bravo ...", and so on. The set-up runs on X from 06:00.
const X = '2027-01-11'
const RANK: Record<ReviewStatus, number> = { NEED_REVIEW: 0, FOLLOWING: 1, UP_TO_DATE: 2 }

interface Team extends ListTeam {
  templates: ProgramTemplateInput[]
}

async function team(dsl: Dsl, fixed: Fixed, programs = 1, options: { organization?: string; trialOverrides?: Partial<CatalogTrial> } = {}): Promise<Team> {
  await fixed.clock.set(parisAt(X, '06:00'))
  const templates: ProgramTemplateInput[] = []
  for (let i = 0; i < programs; i += 1) templates.push(engineTemplate('Review follow-up', [{ offset: 0, requests: [engineRequest(await programModule(dsl), { close: closeAfter(1) })] }]))
  return { ...(await listTeam(dsl, fixed, templates, options)), templates }
}

/** A patient of the team following its `program`-th template, with this last name (a unique alias of it) and identity. */
async function named(dsl: Dsl, fixed: Fixed, g: Team, last: string, identity: Partial<PatientIdentityInput> = {}, program = 0): Promise<MonitoredPatient> {
  return monitoredPatient(dsl, fixed, g, g.templates[program].name, { identity: { birthName: nameAlias(last), ...identity } })
}

const order = async (g: ListTeam, ps: MonitoredPatient[]) => idsShown((await g.team.app.signalsList()).rows, ps.map((p) => p.id))

test('T125 AC1 The patients to review come first by default', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  const g = await team(dsl, fixed)
  const alpha = await named(dsl, fixed, g, 'Alpha')
  const bravo = await named(dsl, fixed, g, 'Bravo')
  const charlie = await named(dsl, fixed, g, 'Charlie')
  const mike = await named(dsl, fixed, g, 'Mike')
  const yankee = await named(dsl, fixed, g, 'Yankee')
  const zulu = await named(dsl, fixed, g, 'Zulu')
  await setFromList(g.team.app, zulu.id, 'NEED_REVIEW')
  await setFromList(g.team.app, mike.id, 'NEED_REVIEW')
  await setFromList(g.team.app, yankee.id, 'FOLLOWING')
  await setFromList(g.team.app, charlie.id, 'FOLLOWING')
  await setFromList(g.team.app, charlie.id, 'UP_TO_DATE')
  await wholeSignalsList(g.team.app)
  expect(
    await order(g, [alpha, bravo, charlie, mike, yankee, zulu]),
    'NEED_REVIEW first, then FOLLOWING, then UP_TO_DATE (the patients nobody set counted as UP_TO_DATE), by last name within each status',
  ).toEqual([mike.id, zulu.id, yankee.id, alpha.id, bravo.id, charlie.id])
})

test('T125 AC2 The order holds on every page', async ({ dsl, fixed }) => {
  test.setTimeout(900_000)
  const g = await team(dsl, fixed)
  const [organization] = g.team.organizations
  await g.team.app.useApp()
  const ids: string[] = []
  for (let i = 0; i < 26; i += 1) {
    const patient = wholePatient(g.trial, { birthName: nameAlias(`Patient ${'abcdefghijklmnopqrstuvwxyz'[i]}`) })
    expect(await g.team.app.requestPatientCreation({ ...patient, organization, trial: g.trial }), `patient ${i + 1} is enrolled`).toBeNull()
    expect(await g.team.app.requestProgramActivation(patient.trialIdentifier, g.templates[0].name), `patient ${i + 1} follows the program`).toBeNull()
    ids.push(patient.trialIdentifier)
  }
  // by last name, the last patients would sit on the second batch: they are set to review and followed
  const statuses = new Map<string, ReviewStatus>(ids.map((id) => [id, 'UP_TO_DATE']))
  for (const [i, status] of [[25, 'NEED_REVIEW'], [24, 'NEED_REVIEW'], [23, 'FOLLOWING'], [12, 'FOLLOWING']] as const) {
    await setFromList(g.team.app, ids[i], status)
    statuses.set(ids[i], status)
  }
  const shown = idsShown((await wholeSignalsList(g.team.app)).rows, ids)
  expect(shown.length, 'precondition: every patient is loaded by scrolling').toBe(26)
  const ranks = shown.map((id) => RANK[statuses.get(id)!])
  const misplaced = ranks.findIndex((r, i) => i > 0 && r < ranks[i - 1])
  expect(misplaced, `no NEED_REVIEW patient after a FOLLOWING or UP_TO_DATE one, no FOLLOWING after an UP_TO_DATE one, read ${JSON.stringify(shown.map((id) => statuses.get(id)))}`).toBe(-1)
})

test('T125 AC3 A column sort orders the patients within each status', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  const g = await team(dsl, fixed)
  const n1 = await named(dsl, fixed, g, 'Alpha')
  const n2 = await named(dsl, fixed, g, 'Bravo')
  const u1 = await named(dsl, fixed, g, 'Charlie')
  const u2 = await named(dsl, fixed, g, 'Delta')
  for (const [p, n] of [[n1, 5], [n2, 2], [u1, 1], [u2, 4]] as const) await pose(g.team.app, p.id, plusDays(X, n))
  for (const p of [n1, n2]) await setFromList(g.team.app, p.id, 'NEED_REVIEW')
  await wholeSignalsList(g.team.app)
  await g.team.app.sortSignalsList('next event')
  expect(await order(g, [n1, n2, u1, u2]), 'sorted on the next event: the nearest first within each status, NEED_REVIEW first').toEqual([n2.id, n1.id, u1.id, u2.id])
  await g.team.app.reverseSignalsListSort()
  expect(await order(g, [n1, n2, u1, u2]), 'reversed: the farthest first within each status, NEED_REVIEW still first').toEqual([n1.id, n2.id, u2.id, u1.id])
})

test('T125 AC3 A column sort orders the patients within each status (a patient without an IPP last when sorting on the IPP)', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  // a CHU assigns an IPP (T043)
  const g = await team(dsl, fixed, 1, { organization: await typedOrganization(dsl, 'CHU') })
  const a = await named(dsl, fixed, g, 'Alpha', { ipp: '0042-03-200' })
  const b = await named(dsl, fixed, g, 'Bravo')
  const c = await named(dsl, fixed, g, 'Charlie', { ipp: '0042-03-100' })
  const d = await named(dsl, fixed, g, 'Delta')
  const e = await named(dsl, fixed, g, 'Echo', { ipp: '0042-03-300' })
  for (const p of [a, b, c]) await setFromList(g.team.app, p.id, 'NEED_REVIEW')
  await wholeSignalsList(g.team.app)
  await g.team.app.sortSignalsListOnIpp()
  expect(await order(g, [a, b, c, d, e]), 'sorted on the IPP within each status, a patient without one last within its status').toEqual([c.id, a.id, b.id, e.id, d.id])
})

test('T125 AC4 The order holds with the filter and the search', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  const g = await team(dsl, fixed, 2)
  const stem = nameAlias('Moreau')
  const up = await named(dsl, fixed, g, 'x', { birthName: `${stem} Alpha` })
  const need = await named(dsl, fixed, g, 'x', { birthName: `${stem} Bravo` })
  const following = await named(dsl, fixed, g, 'x', { birthName: `${stem} Charlie` })
  const otherProgram = await named(dsl, fixed, g, 'x', { birthName: `${stem} Delta` }, 1)
  const otherName = await named(dsl, fixed, g, 'Bernard')
  await setFromList(g.team.app, need.id, 'NEED_REVIEW')
  await setFromList(g.team.app, following.id, 'FOLLOWING')
  await setFromList(g.team.app, otherName.id, 'NEED_REVIEW')
  await wholeSignalsList(g.team.app)
  await g.team.app.filterSignalsList({ kind: 'program', values: [g.templates[0].name] })
  await g.team.app.searchSignalsList(stem)
  expect(await order(g, [up, need, following, otherProgram, otherName]), 'only the matching patients remain, still grouped by status').toEqual([need.id, following.id, up.id])
})

test('T125 AC5 A status changed from the list keeps its row in place', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  const g = await team(dsl, fixed)
  const alpha = await named(dsl, fixed, g, 'Alpha')
  const bravo = await named(dsl, fixed, g, 'Bravo')
  const charlie = await named(dsl, fixed, g, 'Charlie')
  await wholeSignalsList(g.team.app)
  expect(await order(g, [alpha, bravo, charlie]), 'precondition: the three UP_TO_DATE patients by last name').toEqual([alpha.id, bravo.id, charlie.id])
  const gesture = await g.team.app.setReviewStatusFromSignalsList(charlie.id, 'NEED_REVIEW')
  expect(gesture.refusal, 'precondition: the status is changed from the list').toBeNull()
  expect(await order(g, [alpha, bravo, charlie]), 'the row keeps its place until the list is reloaded').toEqual([alpha.id, bravo.id, charlie.id])
  await wholeSignalsList(g.team.app)
  expect(await order(g, [alpha, bravo, charlie]), 'once reloaded, the patient to review comes first').toEqual([charlie.id, alpha.id, bravo.id])
})
