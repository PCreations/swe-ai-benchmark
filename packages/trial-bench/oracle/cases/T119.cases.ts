import type { Dsl, PatientIdentityInput } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import {
  closeAfter,
  engineRequest,
  engineTemplate,
  fold,
  idsShown,
  listTeam,
  type ListTeam,
  monitoredPatient,
  type MonitoredPatient,
  nameAlias,
  parisAt,
  plusDays,
  programModule,
} from './given'

// The Signals list (T115) of a practitioner of its own holds only that scenario's monitored patients (each following a template of its
// own); the search bar sits above it (T119). Names are unique letter-only aliases.
const X = '2027-01-11'

async function team(dsl: Dsl, fixed: Fixed): Promise<ListTeam & { program: string }> {
  await fixed.clock.set(parisAt(plusDays(X, -3), '08:00'))
  const template = engineTemplate('Signals follow-up', [{ offset: 0, requests: [engineRequest(await programModule(dsl), { close: closeAfter(1) })] }])
  return { ...(await listTeam(dsl, fixed, [template])), program: template.name }
}

/** Patients of the team following its program, with these identities (overriding a whole identity). */
async function patients(dsl: Dsl, fixed: Fixed, g: ListTeam & { program: string }, identities: Partial<PatientIdentityInput>[]): Promise<MonitoredPatient[]> {
  const out: MonitoredPatient[] = []
  for (const identity of identities) out.push(await monitoredPatient(dsl, fixed, g, g.program, { identity }))
  return out
}

/** The identifiers among `all` that the open list shows once the search ran, in display order. */
async function shown(g: ListTeam, all: MonitoredPatient[]): Promise<string[]> {
  return idsShown((await g.team.app.signalsList()).rows, all.map((p) => p.id))
}

test('T119 AC1 Find a patient by part of their name', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed)
  const all = await patients(dsl, fixed, g, [{ birthName: nameAlias('Dalmasso') }, { birthName: nameAlias('Bernard') }])
  await g.team.app.openSignalsList()
  await g.team.app.searchSignalsList(all[0].patient.identity.birthName!.slice(0, -2))
  expect(await shown(g, all), 'only Patient A remains').toEqual([all[0].id])
})

test('T119 AC2 Names are compared with the name-matching rule', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed)
  const accented = nameAlias('Bérénice')
  const all = await patients(dsl, fixed, g, [{ birthName: accented }, { birthName: nameAlias('Bernard') }])
  await g.team.app.openSignalsList()
  await g.team.app.searchSignalsList(fold(accented).toUpperCase())
  expect(await shown(g, all), `the search "${fold(accented).toUpperCase()}" finds Patient A`).toEqual([all[0].id])
})

test('T119 AC3 A patient is found by their birth name when the list shows their used name', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed)
  const birth = nameAlias('Abadie')
  const all = await patients(dsl, fixed, g, [{ birthName: nameAlias('Dalmasso') }, { birthName: birth, usageName: nameAlias('Vasseur') }])
  await g.team.app.openSignalsList()
  await g.team.app.searchSignalsList(birth)
  expect(await shown(g, all), 'Patient B is found by their birth name').toEqual([all[1].id])
})

test('T119 AC4 Typing without submitting does not search', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed)
  const all = await patients(dsl, fixed, g, [{ birthName: nameAlias('Dalmasso') }, { birthName: nameAlias('Bernard') }])
  await g.team.app.openSignalsList()
  await g.team.app.typeSignalsListSearch(all[0].patient.identity.birthName!)
  expect((await shown(g, all)).sort(), 'the list is not narrowed').toEqual(all.map((p) => p.id).sort())
})

test('T119 AC5 Find a patient by identifier', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed)
  const all = await patients(dsl, fixed, g, [{}, {}])
  await g.team.app.openSignalsList()
  await g.team.app.searchSignalsList(all[1].id)
  expect(await shown(g, all), 'only Patient B remains').toEqual([all[1].id])
})

test('T119 AC6 Clear the search', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed)
  const all = await patients(dsl, fixed, g, [{ birthName: nameAlias('Dalmasso') }, { birthName: nameAlias('Bernard') }])
  await g.team.app.openSignalsList()
  await g.team.app.searchSignalsList(all[0].patient.identity.birthName!)
  expect(await shown(g, all), 'precondition: the list is narrowed').toEqual([all[0].id])
  await g.team.app.clearSignalsListSearch()
  expect((await shown(g, all)).sort(), 'the whole list is shown again').toEqual(all.map((p) => p.id).sort())
})

test('T119 AC7 No patient matches', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed)
  await patients(dsl, fixed, g, [{}])
  const term = nameAlias('Zyxwv')
  await g.team.app.openSignalsList()
  await g.team.app.searchSignalsList(term)
  const view = await g.team.app.signalsList()
  expect([view.rows.length, view.emptyState?.kind], `I am told that no patient matches my search, read ${JSON.stringify(view.emptyState)}`).toEqual([0, 'no match'])
  expect((await g.team.app.signalsListCriteria()).query, 'my search term is kept').toBe(term)
})
