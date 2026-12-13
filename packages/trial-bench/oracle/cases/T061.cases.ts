import type { Coding, LibraryObservable } from '../dsl'
import { test, expect, judgedFrom } from '../fixed'
import { SEEDED_OBSERVABLES, type TerminologyLabel } from './catalogue'
import { libraryKey, ownObservable, ownSensor } from './given'

/** Whether a code system identifier names the terminology the reference document labels `label` (GST: any identifier that is neither SNOMED CT nor LOINC). */
function names(label: TerminologyLabel, system: string): boolean {
  const snomed = /snomed|sct/i.test(system)
  const loinc = /loinc/i.test(system)
  if (label === 'SNOMED CT') return snomed
  if (label === 'LOINC') return loinc
  return system.trim() !== '' && !snomed && !loinc
}

function expectCodings(actual: Coding[], expected: { system: TerminologyLabel; code: string; display: string }[], observable: string): void {
  const shown = JSON.stringify(actual)
  expect(actual.map((c) => [c.code, c.display]), `${observable}: codes and displays in attach order, read ${shown}`).toEqual(expected.map((c) => [c.code, c.display]))
  expected.forEach((c, i) => expect(names(c.system, actual[i].system), `${observable}: coding ${c.code} is a ${c.system} concept, read system "${actual[i].system}"`).toBe(true))
}

async function single(name: string, read: (name: string) => Promise<LibraryObservable[]>): Promise<LibraryObservable> {
  const rows = await read(name)
  expect(rows.length, `exactly one Observable named "${name}", read ${rows.length}`).toBe(1)
  return rows[0]
}

test('T061 AC1 An Observable is coded against the terminology reference', async ({ dsl }) => {
  const read = (name: string) => dsl.developer.observablesNamed(name)
  for (const name of ['Diarrhea', 'Body weight', 'Insomnia', 'REM sleep behavior disorder']) {
    const expected = SEEDED_OBSERVABLES.find((o) => o.name === name)!
    const observable = await single(name, read)
    expectCodings(observable.codings, expected.codings, name)
    expect(observable.local, `${name} carries a concept: not local`).toBe(false)
  }
})

test('T061 AC2 An Observable with no terminology concept stays local', async ({ dsl }) => {
  const read = (name: string) => dsl.developer.observablesNamed(name)
  const fever = await single('Fever', read)
  expect(fever.codings, 'Fever: no coding').toEqual([])
  expect(fever.local, 'Fever reads as local').toBe(true)
  const own = await single(await ownObservable(dsl, 'Grip strength'), read)
  expect(own.codings, 'no coding').toEqual([])
  expect(own.local, 'reads as local').toBe(true)
})

test('T061 AC3 Provisioning is idempotent', async ({ dsl }) => {
  const dev = dsl.developer
  const read = (name: string) => dev.observablesNamed(name)
  const key = libraryKey('grip-strength')
  const name = `Grip strength ${key}`
  expect(await dev.provisionObservable({ key, name, codings: [] })).toBeNull()
  const first = await single(name, read)
  expect(await dev.provisionObservable({ key, name, codings: [] }), 'provisioning again succeeds').toBeNull()
  expect((await single(name, read)).id, 'the existing Observable keeps its identity').toBe(first.id)

  const diarrhea = await single('Diarrhea', read)
  const weight = await single('Body weight', read)
  expect(await dev.runSeed(), 'the seed runs again').toBeNull()
  for (const before of [diarrhea, weight]) {
    const after = await single(before.name, read)
    expect(after.id, `${before.name} keeps its identity`).toBe(before.id)
    expect(after.codings, `${before.name} keeps its codings`).toEqual(before.codings)
  }
})

test('T061 AC4 Every provisioned Observable is readable with its codings', async ({ dsl }) => {
  const own = await ownObservable(dsl, 'Grip strength')
  const library = await dsl.developer.observableLibrary()
  for (const expected of SEEDED_OBSERVABLES) {
    const rows = library.filter((o) => o.name === expected.name)
    expect(rows.length, `"${expected.name}" listed once, read ${rows.length}`).toBe(1)
    expectCodings(rows[0].codings, expected.codings, expected.name)
    expect(rows[0].local, `${expected.name}: local exactly when it has no coding`).toBe(expected.codings.length === 0)
  }
  const mine = library.filter((o) => o.name === own)
  expect(mine.length, 'the Observable just provisioned is listed').toBe(1)
  expect(mine[0].local, 'listed as local').toBe(true)
})

test('T061 AC5 Several Sensors measure the same Observable', async ({ dsl }) => {
  judgedFrom('T062')
  const dev = dsl.developer
  const fatigue = (await dev.observablesNamed('Fatigue'))[0]
  expect(fatigue, 'the Fatigue Observable exists').toBeTruthy()
  for (const name of ['Fatigue · 24 hours', 'Fatigue · 7 days', 'DLWQ · Q10', 'DLWQ · Q12', 'DLWQ · Q18']) {
    const sensor = await dev.sensor(name)
    expect(sensor, `sensor ${name} exists`).not.toBeNull()
    expect(sensor!.observable, `${name} measures Fatigue`).toBe('Fatigue')
    expect(sensor!.observableId, `${name} points to the Fatigue Observable itself`).toBe(fatigue.id)
  }
  const observable = await ownObservable(dsl, 'Grip strength')
  const a = await ownSensor(dsl, { label: 'Grip strength · instrument A', observable })
  const b = await ownSensor(dsl, { label: 'Grip strength · instrument B', observable })
  expect(a.observableId, 'both point to the same Observable').toBe(b.observableId)
  expect((await dev.observablesNamed(observable)).length, 'the Observable is not duplicated').toBe(1)
})
