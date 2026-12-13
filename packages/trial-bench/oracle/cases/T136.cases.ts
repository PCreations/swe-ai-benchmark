import { test, expect, alias } from '../fixed'
import { editNoteOn, fold, holds, namesDay, notedPatient, noteOf, noteOn, parisAt } from './given'

// Each scenario has a patient of its own (Patient A), enrolled under a trial of its own in the organization of a practitioner of its own
// (me, profession "Nurse"), and a colleague of the same structure (profession "Physician"), each in a browser of its own; the colleague
// writes the note first. Everything happens on X from 09:00 (Europe/Paris), so sessions stay alive.
// Not observable throughout: the trace of an edit (who, when, which patient, the previous and the new version) - no screen or developer
// operation of T136 to T140 reads it; T136 AC5 (The edit fails) - a failure to save cannot be provoked from outside the product.
const X = '2027-01-11'
const NOW = parisAt(X, '09:00')

/** Whether a statement names the day X (as a date or as today) and a time of day. */
const onX = (at: string | null | undefined) => !!at && (namesDay(at, X) || /today/i.test(at)) && /\d{1,2}\s*[:h]\s*\d{2}/.test(at)

test('T136 AC1 Edit a note', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const before = alias('Blood test planned for Friday')
  const after = `${before}, then moved to Monday`
  await noteOn(p.colleague.app, p.id, before)
  await editNoteOn(p.me.app, p.id, before, after)
  const note = await noteOf(p.me.app, p.id, after)
  expect(note, 'the note shows the new text').toBeTruthy()
  expect(note!.edited !== null && holds(note!.edited.by, p.me.lastName) && holds(note!.edited.by, p.me.firstName), `marked as edited by me, read ${JSON.stringify(note!.edited)}`).toBe(true)
  expect(onX(note!.edited!.at), `with the date and time, read "${note!.edited!.at}"`).toBe(true)
})

test('T136 AC2 Read the previous versions', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const stem = alias('Patient called about')
  const [v1, v2, v3] = [`${stem} mild nausea`, `${stem} severe nausea`, `${stem} severe nausea at night`]
  await noteOn(p.colleague.app, p.id, v1)
  await editNoteOn(p.me.app, p.id, v1, v2)
  await editNoteOn(p.me.app, p.id, v2, v3)
  await p.me.app.openPatient(p.id)
  const versions = (await p.me.app.noteHistory(v3)) ?? []
  const version = (text: string) => versions.find((v) => fold(v.text) === fold(text))
  expect([v1, v2, v3].map((t) => version(t) !== undefined), `I read its three versions, read ${JSON.stringify(versions)}`).toEqual([true, true, true])
  expect(holds(version(v1)!.author, p.colleague.lastName) && holds(version(v2)!.author, p.me.lastName) && holds(version(v3)!.author, p.me.lastName), 'each with its author').toBe(true)
  expect(versions.every((v) => v.at.trim().length > 0), 'and its moment').toBe(true)
  const words = (list: string[] | undefined) => (list ?? []).map(fold)
  expect([words(version(v2)!.changes?.added), words(version(v2)!.changes?.removed)], `what changed from the first version to the second, read ${JSON.stringify(version(v2))}`).toEqual([['severe'], ['mild']])
  expect(words(version(v3)!.changes?.added), `what changed from the second to the third, read ${JSON.stringify(version(v3))}`).toEqual(expect.arrayContaining(['night']))
})

test('T136 AC3 A save that changes nothing records nothing', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const text = alias('Appointment confirmed by phone')
  await noteOn(p.colleague.app, p.id, text)
  await p.me.app.openPatient(p.id)
  await p.me.app.startEditingNote(text)
  await p.me.app.saveNoteEdit()
  const note = await noteOf(p.me.app, p.id, text)
  expect(note?.edited ?? null, `the note does not read as edited, read ${JSON.stringify(note)}`).toBeNull()
  const versions = await p.me.app.noteHistory(text)
  expect((versions ?? [note]).length, `no version is added, read ${JSON.stringify(versions)}`).toBe(1)
})

test('T136 AC4 Someone edited the note in the meantime', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const original = alias('Wound checked')
  const theirs = `${original}, healing well`
  const mine = `${original}, slight redness`
  await noteOn(p.colleague.app, p.id, original)
  await p.me.app.openPatient(p.id)
  await p.me.app.startEditingNote(original)
  await p.me.app.writeNote(mine)
  await editNoteOn(p.colleague.app, p.id, original, theirs)
  const outcome = await p.me.app.saveNoteEdit()
  expect(outcome.refusal, 'my edit is refused and I am told the note changed').not.toBeNull()
  expect(holds(outcome.latestShown, theirs), `I see the colleague's version, read "${outcome.latestShown}"`).toBe(true)
  expect(holds(outcome.keptText, mine), `with my own text kept so I can carry it over, read "${outcome.keptText}"`).toBe(true)
  expect(fold((await noteOf(p.me.app, p.id, original))?.text ?? ''), "the note reads the colleague's version").toBe(fold(theirs))
  expect(await noteOf(p.me.app, p.id, mine), 'my text was not saved').toBeUndefined()
})

test('T136 AC6 A note cannot be emptied', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const text = alias('Prescription renewed')
  await noteOn(p.colleague.app, p.id, text)
  await p.me.app.openPatient(p.id)
  await p.me.app.startEditingNote(text)
  await p.me.app.writeNote('')
  expect((await p.me.app.saveNoteEdit()).refusal, 'the note emptied is not saved').not.toBeNull()
  const note = await noteOf(p.me.app, p.id, text)
  expect([note !== undefined, note?.edited ?? null], `it keeps its previous text, read ${JSON.stringify(note)}`).toEqual([true, null])
})
