import { test, expect } from '../fixed'
import type { Dsl, NewPatient } from '../dsl'
import type { Fixed } from '../fixed'
import { enrol, enroller, holds, letterIdentifier, nameAlias, openTrial, typedOrganization, wholePatient } from './given'

const NO_MATCH = 'No patient matches your search and filters.'
const ids = (rows: { trialIdentifier: string | null }[]) => rows.map((r) => r.trialIdentifier ?? '').sort()

/** An enroller on a new CHU (IPP assigned) with an ACTIVE trial of Oncology, signed in and working in Oncology. */
async function searcher(dsl: Dsl, fixed: Fixed) {
  const org = await typedOrganization(dsl, 'CHU')
  const p = await enroller(dsl, fixed, { organizations: [org] })
  const trial = await openTrial(dsl, [org], 'AURORA-2')
  await p.app.useApp()
  return { p, trial }
}

/** A patient matching none of the queries of these scenarios: other names, born 15/03/1975, a letters-only identifier, no IPP. */
function control(trial: string): NewPatient {
  return wholePatient(
    trial,
    { birthName: nameAlias('Bernard'), birthFirstName: nameAlias('Paul'), dateOfBirth: '15/03/1975' },
    { trialIdentifier: letterIdentifier() },
  )
}

test('T051 AC1 Match the query against every property it searches', async ({ dsl, fixed }) => {
  const { p, trial } = await searcher(dsl, fixed)
  const birth = await enrol(p.app, wholePatient(trial, {}, { trialIdentifier: letterIdentifier() }))
  const used = await enrol(p.app, wholePatient(trial, { usageName: nameAlias('Vasseur') }, { trialIdentifier: letterIdentifier() }))
  const firstNames = nameAlias('Heloise')
  const marie = nameAlias('Marie')
  const birthFirstNames = await enrol(p.app, wholePatient(trial, { birthFirstName: marie, birthFirstNames: `${marie} ${firstNames}` }, { trialIdentifier: letterIdentifier() }))
  const usedFirst = await enrol(p.app, wholePatient(trial, { usedFirstName: nameAlias('Odile') }, { trialIdentifier: letterIdentifier() }))
  const born = await enrol(p.app, wholePatient(trial, { dateOfBirth: '21/07/1958' }, { trialIdentifier: letterIdentifier() }))
  const ipp = await enrol(p.app, wholePatient(trial, { ipp: '7781-55-902' }, { trialIdentifier: letterIdentifier() }))
  const identified = await enrol(p.app, wholePatient(trial))
  const none = await enrol(p.app, control(trial))
  const cases: { property: string; query: string; expected: NewPatient }[] = [
    // name-matching normalisation: case, accents and punctuation are folded on both sides
    { property: 'birth last name', query: birth.identity.birthName!.toUpperCase().replace('A', 'Á'), expected: birth },
    { property: 'used last name', query: used.identity.usageName!.toLowerCase(), expected: used },
    { property: 'birth first names', query: firstNames.replace('e', 'é').replace('i', 'ï'), expected: birthFirstNames },
    { property: 'used first name', query: usedFirst.identity.usedFirstName!.toUpperCase(), expected: usedFirst },
    { property: 'date of birth', query: '21/07/1958', expected: born },
    { property: 'IPP', query: '7781 55 902', expected: ipp },
    { property: 'clinical trial identifier', query: identified.trialIdentifier, expected: identified },
  ]
  await p.app.openPatientsView()
  for (const c of cases) {
    await p.app.searchPatients(c.query)
    const rows = (await p.app.patientsView()).rows
    expect(ids(rows), `query "${c.query}" (${c.property}) holds ${JSON.stringify(ids(rows))}`).toEqual([c.expected.trialIdentifier])
    expect(ids(rows)).not.toContain(none.trialIdentifier)
  }
})

test('T051 AC2 Find the same patient through any property', async ({ dsl, fixed }) => {
  const { p, trial } = await searcher(dsl, fixed)
  const patient = await enrol(
    p.app,
    wholePatient(trial, { birthName: nameAlias('Dalmasso'), usageName: nameAlias('Vasseur'), ipp: '0042-03-456' }, { trialIdentifier: letterIdentifier() }),
  )
  const none = await enrol(p.app, control(trial))
  await p.app.openPatientsView()
  for (const query of ['dalm', 'vass', '0042-03-456']) {
    await p.app.searchPatients(query)
    const found = ids((await p.app.patientsView()).rows)
    expect(found, `query "${query}" holds ${JSON.stringify(found)}`).toContain(patient.trialIdentifier)
    expect(found, `query "${query}" holds the patient it does not match`).not.toContain(none.trialIdentifier)
  }
})

test('T051 AC3 Find a patient through a fragment', async ({ dsl, fixed }) => {
  const { p, trial } = await searcher(dsl, fixed)
  const anne = nameAlias('Anne')
  const target = await enrol(
    p.app,
    wholePatient(trial, { birthName: nameAlias('Dalmasso'), birthFirstName: anne, birthFirstNames: `${anne} Cecile`, usedFirstName: 'Cecile' }, { trialIdentifier: letterIdentifier() }),
  )
  const none = await enrol(p.app, control(trial))
  await p.app.openPatientsView()
  await p.app.searchPatients('anne')
  let found = ids((await p.app.patientsView()).rows)
  expect(found, `query "anne" holds ${JSON.stringify(found)}`).toContain(target.trialIdentifier)
  expect(found).not.toContain(none.trialIdentifier)

  const march = await enrol(p.app, wholePatient(trial, { birthFirstName: nameAlias('Paul'), dateOfBirth: '15/03/1962' }, { trialIdentifier: letterIdentifier() }))
  const november = await enrol(p.app, wholePatient(trial, { birthFirstName: nameAlias('Paul'), dateOfBirth: '02/11/1962' }, { trialIdentifier: letterIdentifier() }))
  const otherYear = await enrol(p.app, wholePatient(trial, { birthFirstName: nameAlias('Paul'), dateOfBirth: '19/06/1971' }, { trialIdentifier: letterIdentifier() }))
  await p.app.openPatientsView()
  await p.app.searchPatients('1962')
  found = ids((await p.app.patientsView()).rows)
  expect(found, `query "1962" holds ${JSON.stringify(found)}`).toEqual(expect.arrayContaining([march.trialIdentifier, november.trialIdentifier]))
  expect(found).not.toContain(otherYear.trialIdentifier)
  expect(found).not.toContain(none.trialIdentifier)
})

test('T051 AC4 Nothing narrows until I submit', async ({ dsl, fixed }) => {
  const { p, trial } = await searcher(dsl, fixed)
  const target = await enrol(p.app, wholePatient(trial, { birthName: nameAlias('Dalmasso') }))
  await enrol(p.app, control(trial))
  await p.app.openPatientsView()
  const before = ids((await p.app.patientsView()).rows)
  expect(before).toHaveLength(2)
  await p.app.typePatientSearch(target.identity.birthName!)
  const after = ids((await p.app.patientsView()).rows)
  expect(after, 'typing alone changes nothing').toEqual(before)
})

test('T051 AC5 Narrow on top of the active criteria', async ({ dsl, fixed }) => {
  const { p, trial } = await searcher(dsl, fixed)
  const target = await enrol(p.app, wholePatient(trial, { birthName: nameAlias('Dalmasso') }))
  await enrol(p.app, control(trial))
  await p.app.openPatientsView()
  const before = await p.app.patientsView()
  // no ticket gives the patients view a filter, so no other criterion can be put in force: the AND with one cannot be built
  await p.app.searchPatients(target.identity.birthName!)
  const view = await p.app.patientsView()
  expect(ids(view.rows)).toEqual([target.trialIdentifier])
  expect(view.query, 'the query stays in the search field').toBe(target.identity.birthName)
  expect(view.activeCriteria, 'the query is not listed among the criteria').toEqual(before.activeCriteria)
})

test('T051 AC6 Clear the query to bring back every patient', async ({ dsl, fixed }) => {
  const { p, trial } = await searcher(dsl, fixed)
  const target = await enrol(p.app, wholePatient(trial, { birthName: nameAlias('Dalmasso') }))
  await enrol(p.app, control(trial))
  await enrol(p.app, wholePatient(trial, { birthName: nameAlias('Charpin') }))
  await p.app.openPatientsView()
  const before = await p.app.patientsView()
  expect(before.rows).toHaveLength(3)
  await p.app.searchPatients(target.identity.birthName!)
  expect(ids((await p.app.patientsView()).rows), 'precondition: the view narrowed').toEqual([target.trialIdentifier])
  await p.app.clearPatientSearch()
  const after = await p.app.patientsView()
  expect(ids(after.rows)).toEqual(ids(before.rows))
  expect(after.query).toBe('')
  expect(after.activeCriteria).toEqual(before.activeCriteria)
})

test('T051 AC7 No patient matches', async ({ dsl, fixed }) => {
  const { p, trial } = await searcher(dsl, fixed)
  const mine = [await enrol(p.app, wholePatient(trial)), await enrol(p.app, control(trial))]
  await p.app.openPatientsView()
  const query = nameAlias('Zyxwvut')
  await p.app.searchPatients(query)
  const view = await p.app.patientsView()
  expect(view.rows).toEqual([])
  const told = [view.emptyState?.title ?? '', view.emptyState?.text ?? ''].join(' ')
  expect(holds(told, NO_MATCH), `told: ${told}`).toBe(true)
  expect(view.query, 'what was typed is still there').toBe(query)
  await p.app.clearPatientSearch()
  expect(ids((await p.app.patientsView()).rows)).toEqual(ids(mine))
})

// not observable: T051 "searched only on the current participation" - a patient holds at most one participation (T042) and no ticket up to T051 ends one
// not observable: T051 "an empty result is told apart from a failure to load" - a loading failure cannot be provoked from outside the product (as T043 AC10)
