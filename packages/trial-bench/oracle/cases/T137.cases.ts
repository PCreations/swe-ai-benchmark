import { test, expect, alias } from '../fixed'
import { editNoteOn, fold, holds, namesDay, notedPatient, noteOf, noteOn, parisAt, reviewOf, signalPatient, signalTeam, statusOf } from './given'

// Each scenario has a patient of its own (Patient A), enrolled under a trial of its own in the organization of a practitioner of its own
// (me, profession "Nurse"), and a colleague of the same structure (profession "Physician"), each in a browser of its own; the colleague
// writes the note. Everything happens on X from 09:00 (Europe/Paris), so sessions stay alive.
// Not observable throughout: the trace of a retraction (who, when, which patient, the note, the reason) - no screen or developer operation
// of T137 to T140 reads it; T137 AC4 (The retraction fails) - a failure to retract cannot be provoked from outside the product.
const X = '2027-01-11'
const NOW = parisAt(X, '09:00')

test('T137 AC1 Retract a note written on the wrong patient', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const text = alias('Chemotherapy postponed')
  await noteOn(p.colleague.app, p.id, text)
  await p.me.app.openPatient(p.id)
  await p.me.app.startRetractingNote(text)
  await p.me.app.chooseRetractionReason('Patient error')
  expect((await p.me.app.confirmNoteRetraction()).retracted, 'the note is retracted with the reason PATIENT_ERROR').toBe(true)
  const note = await noteOf(p.me.app, p.id, text)
  expect(note, 'the note stays in the record of Patient A').toBeTruthy()
  expect(note!.retracted !== null && holds(note!.retracted.by, p.me.lastName), `identified as retracted, with my name, read ${JSON.stringify(note!.retracted)}`).toBe(true)
  expect(namesDay(note!.retracted!.at, X) || /today/i.test(note!.retracted!.at), `the date, read "${note!.retracted!.at}"`).toBe(true)
  fixed.text.same(note!.retracted!.reason, 'Patient error')
})

test('T137 AC2 A reason is required', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const text = alias('Diet advice given')
  await noteOn(p.colleague.app, p.id, text)
  await p.me.app.openPatient(p.id)
  await p.me.app.startRetractingNote(text)
  await p.me.app.chooseRetractionReason(null)
  expect((await p.me.app.confirmNoteRetraction()).retracted, 'without a reason chosen, the retraction does not go through').toBe(false)
  expect((await noteOf(p.me.app, p.id, text))?.retracted ?? null, 'the note is not retracted').toBeNull()
})

test('T137 AC3 Another reason must be written', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const text = alias('Visit report attached')
  const written = alias('Written in the wrong section')
  await noteOn(p.colleague.app, p.id, text)
  await p.me.app.openPatient(p.id)
  await p.me.app.startRetractingNote(text)
  await p.me.app.chooseRetractionReason('Other')
  expect((await p.me.app.confirmNoteRetraction()).retracted, '"Other" without a written reason: the retraction does not go through').toBe(false)
  expect((await noteOf(p.me.app, p.id, text))?.retracted ?? null, 'the note is not retracted').toBeNull()
  await p.me.app.openPatient(p.id)
  await p.me.app.startRetractingNote(text)
  await p.me.app.chooseRetractionReason('Other', written)
  expect((await p.me.app.confirmNoteRetraction()).retracted, 'once the reason is written, the note is retracted').toBe(true)
  const note = await noteOf(p.me.app, p.id, text)
  expect(holds(note?.retracted?.reason, written), `with my written reason, read ${JSON.stringify(note?.retracted)}`).toBe(true)
})

test('T137 AC5 The note was edited while I was retracting it', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const original = alias('Scan booked')
  const theirs = `${original} for Thursday`
  await noteOn(p.colleague.app, p.id, original)
  await p.me.app.openPatient(p.id)
  await p.me.app.startRetractingNote(original)
  await p.me.app.chooseRetractionReason('Duplicate')
  await editNoteOn(p.colleague.app, p.id, original, theirs)
  const first = await p.me.app.confirmNoteRetraction()
  expect([first.retracted, holds(first.versionShown, theirs)], `I am shown the colleague's version first, read ${JSON.stringify(first)}`).toEqual([false, true])
  expect((await p.me.app.confirmNoteRetraction()).retracted, 'confirming again retracts the note').toBe(true)
  const note = await noteOf(p.me.app, p.id, original)
  expect([fold(note?.text ?? ''), note?.retracted !== null], `in its latest version, read ${JSON.stringify(note)}`).toEqual([fold(theirs), true])
})

test('T137 AC6 A note is never deleted', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const text = alias('Pain diary handed over')
  await noteOn(p.colleague.app, p.id, text)
  const note = await noteOf(p.me.app, p.id, text)
  expect(note?.actions ?? [], `the record offers no way to delete it, read ${JSON.stringify(note?.actions)}`).not.toContain('delete')
  expect(note?.actions ?? [], 'retracting it is the way to withdraw it').toContain('retract')
})

test('T137 AC7 A retracted note stays retracted', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const text = alias('Duplicate of the morning call')
  await noteOn(p.colleague.app, p.id, text)
  await p.me.app.openPatient(p.id)
  await p.me.app.startRetractingNote(text)
  await p.me.app.chooseRetractionReason('Duplicate')
  expect((await p.me.app.confirmNoteRetraction()).retracted, 'precondition: the note is retracted').toBe(true)
  const note = await noteOf(p.me.app, p.id, text)
  expect((note?.actions ?? []).filter((a) => ['retract', 'restore', 'edit', 'delete'].includes(a)), `the note offers no way to retract it again, to restore it or to edit it, read ${JSON.stringify(note?.actions)}`).toEqual([])
})

test('T137 AC8 Retracting a note does not change the review status', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  await fixed.clock.set(NOW)
  const g = await signalTeam(dsl, fixed, [0])
  const a = await signalPatient(dsl, fixed, g, null, { signedIn: false })
  expect(statusOf(await reviewOf(g.team.app, a.id)), 'precondition: Patient A is UP_TO_DATE').toBe('UP_TO_DATE')
  const text = alias('Message left on the answering machine')
  await noteOn(g.team.app, a.id, text)
  await g.team.app.startRetractingNote(text)
  await g.team.app.chooseRetractionReason('Duplicate')
  expect((await g.team.app.confirmNoteRetraction()).retracted, 'the note of Patient A is retracted').toBe(true)
  expect(statusOf(await reviewOf(g.team.app, a.id)), 'Patient A is still UP_TO_DATE').toBe('UP_TO_DATE')
})
