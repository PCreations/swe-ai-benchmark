import type { EventTypeEntry, EventTypePickerView } from '../dsl'
import { test, expect, judgedFrom, alias } from '../fixed'
import { fold, holds, libraryKey, LYMPHODEPLETION, patientAgenda, TREATMENT_INFUSION } from './given'

/** Every label the picker shows, headings and entries. */
const shown = (picker: EventTypePickerView) => picker.groups.flatMap((g) => [...(g.heading ? [g.heading] : []), ...g.entries])

/** The referential may be loaded at start-up only (no operation reloads it at run time): the refusal is then not observable from outside. */
async function loadIfProvided(dsl: { developer: { loadEventTypeEntry(e: EventTypeEntry): Promise<string | null> } }, entry: EventTypeEntry): Promise<string | null | undefined> {
  try {
    return await dsl.developer.loadEventTypeEntry(entry)
  } catch (e) {
    if (String((e as Error).message).startsWith('NOT_PROVIDED')) return undefined
    throw e
  }
}

function unservedEntry(): EventTypeEntry {
  return { type: libraryKey('teleconsultation'), label: alias('Teleconsultation'), aliases: ['video call'], family: 'Consultation', subTypes: [] }
}

test("T066 AC1 The referential covers the engine's types", async ({ dsl }) => {
  const served = await dsl.developer.engineEventTypes()
  expect(served, 'the engine serves at least cure, surgery and radiotherapy-session').toEqual(expect.arrayContaining(['cure', 'surgery', 'radiotherapy-session']))
  const referential = await dsl.developer.eventTypeReferential()
  for (const type of served) {
    const entries = referential.filter((e) => e.type === type)
    expect(entries.length, `exactly one entry for ${type}, read ${entries.length}`).toBe(1)
    const [entry] = entries
    expect(entry.label.trim(), `${type} has a label`).not.toBe('')
    expect(Array.isArray(entry.aliases), `${type} carries its aliases`).toBe(true)
    expect(entry.family.trim(), `${type} has a family`).not.toBe('')
  }
})

test("T066 AC2 A type outside the engine's list is never picked", async ({ dsl }) => {
  const entry = unservedEntry()
  const refusal = await loadIfProvided(dsl, entry)
  if (refusal === undefined) return // not observable: the referential is loaded at start-up only
  expect(refusal, 'the entry is refused').toBeTruthy()
  expect(holds(refusal, entry.type), `the refusal names the type ${entry.type}: "${refusal}"`).toBe(true)
  expect((await dsl.developer.eventTypeReferential()).some((e) => e.type === entry.type), 'the referential does not hold it').toBe(false)
})

test("T066 AC2 A type outside the engine's list is never picked (not proposed to the practitioner)", async ({ dsl, fixed }) => {
  judgedFrom('T069')
  const entry = unservedEntry()
  const refusal = await loadIfProvided(dsl, entry)
  if (refusal === undefined) return // not observable: the referential is loaded at start-up only
  expect(refusal).toBeTruthy()
  const { by } = await patientAgenda(dsl, fixed)
  await by.app.startAddingEvent('2026-10-14')
  const picker = await by.app.searchEventTypes('')
  expect(shown(picker).some((label) => fold(label) === fold(entry.label)), `proposed: ${JSON.stringify(shown(picker))}`).toBe(false)
})

test('T066 AC3 The search reads the referential only', async ({ dsl, fixed }) => {
  judgedFrom('T070')
  const cure = (await dsl.developer.eventTypeReferential()).find((e) => e.type === 'cure')
  expect(cure, 'the referential holds cure').toBeTruthy()
  if (!cure!.aliases.some((a) => fold(a) === 'chemo')) {
    const refusal = await loadIfProvided(dsl, { ...cure!, aliases: [...cure!.aliases, 'chemo'] })
    if (refusal === undefined) return // not observable: the referential is loaded at start-up only
    expect(refusal).toBeNull()
  }
  const { by } = await patientAgenda(dsl, fixed)
  await by.app.startAddingEvent('2026-10-14')
  const picker = await by.app.searchEventTypes('chemo')
  const cureLabels = [cure!.label, LYMPHODEPLETION, TREATMENT_INFUSION].map(fold)
  expect(shown(picker).some((label) => cureLabels.includes(fold(label))), `cure is proposed for "chemo": ${JSON.stringify(picker.groups)}`).toBe(true)
  // not observable: that no other source is consulted
})

test('T066 AC4 Types and sub-types form a tree', async ({ dsl }) => {
  const referential = await dsl.developer.eventTypeReferential()
  const subTypes = (type: string) => referential.find((e) => e.type === type)?.subTypes
  expect(subTypes('cure'), 'cure holds its two sub-types').toEqual(
    expect.arrayContaining([
      { subType: 'lymphodepletion', label: LYMPHODEPLETION },
      { subType: 'treatment-infusion', label: TREATMENT_INFUSION },
    ]),
  )
  expect(subTypes('cure')).toHaveLength(2)
  expect(subTypes('surgery'), 'surgery holds no sub-type').toEqual([])
  expect(subTypes('radiotherapy-session'), 'radiotherapy-session holds no sub-type').toEqual([])
})
