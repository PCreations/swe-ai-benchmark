import { test, expect, alias } from '../fixed'
import {
  enroller,
  holds,
  namedWithProfession,
  namesDay,
  notedPatient,
  noteOf,
  noteOn,
  parisAt,
  reviewOf,
  setFromList,
  signalPatient,
  signalTeam,
  statusOf,
} from './given'

// Each scenario has a patient of its own (Patient A), enrolled under a trial of its own in the organization of a practitioner of its own
// (me, profession "Nurse" by default: the strict profession list offers no "Nurse coordinator", T012), and a colleague of the same structure
// (profession "Physician"), each in a browser of its own. Everything happens on X from 09:00 (Europe/Paris), so sessions stay alive.
// Not observable throughout: the trace of an addition (who, when, which patient, the text) - no screen or developer operation of T135 to
// T140 reads it; T135 AC3 (The save fails) - a failure to save cannot be provoked from outside the product.
const X = '2027-01-11'
const NOW = parisAt(X, '09:00')

/** Whether a note's "saved" statement names the day X (as a date or as today) and a time of day. */
const savedOnX = (savedAt: string) => (namesDay(savedAt, X) || /today/i.test(savedAt)) && /\d{1,2}\s*[:h]\s*\d{2}/.test(savedAt)

test('T135 AC1 Add a note', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const text = alias('Called the patient: nausea eased since Monday')
  expect(await p.me.app.addNote(text), 'the note is saved').toBeNull()
  const note = await noteOf(p.me.app, p.id, text)
  expect(note, 'the note is in the record of Patient A').toBeTruthy()
  expect(holds(note!.author, namedWithProfession(p.me, 'Nurse')), `signed with my name and my profession, read "${note!.author}"`).toBe(true)
  expect(savedOnX(note!.savedAt), `with the day and time it was saved, read "${note!.savedAt}"`).toBe(true)
})

test('T135 AC2 A note needs a text', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  await p.me.app.startAddingNote()
  await p.me.app.writeNote('')
  expect(await p.me.app.saveNote(), 'the note with no text is not saved').not.toBeNull()
  await p.me.app.openPatient(p.id)
  expect(await p.me.app.recordNotes(), 'the record of Patient A holds no note').toEqual([])
})

test('T135 AC4 The author\'s profession says who writes', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const mine = alias('Dressing changed')
  const theirs = alias('Dose kept unchanged')
  await noteOn(p.me.app, p.id, mine)
  await noteOn(p.colleague.app, p.id, theirs)
  await p.me.app.openPatient(p.id)
  const notes = await p.me.app.recordNotes()
  const nurse = notes.find((n) => holds(n.text, mine))
  const physician = notes.find((n) => holds(n.text, theirs))
  expect([nurse !== undefined, physician !== undefined], `both are notes of the record, read ${JSON.stringify(notes)}`).toEqual([true, true])
  expect(holds(nurse!.author, namedWithProfession(p.me, 'Nurse')), `the nurse's note is signed with her name and profession, read "${nurse!.author}"`).toBe(true)
  expect(holds(physician!.author, namedWithProfession(p.colleague, 'Physician')), `the physician's note with his, read "${physician!.author}"`).toBe(true)
})

test('T135 AC5 Saving a note never changes the review status', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  await fixed.clock.set(NOW)
  const g = await signalTeam(dsl, fixed, [0])
  const a = await signalPatient(dsl, fixed, g, null, { signedIn: false })
  await setFromList(g.team.app, a.id, 'NEED_REVIEW')
  expect(statusOf(await reviewOf(g.team.app, a.id)), 'precondition: Patient A is NEED_REVIEW').toBe('NEED_REVIEW')
  await noteOn(g.team.app, a.id, alias('Reviewed the latest answers'))
  expect(statusOf(await reviewOf(g.team.app, a.id)), 'Patient A is still NEED_REVIEW').toBe('NEED_REVIEW')
})

test('T135 AC6 A patient I cannot reach', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  await fixed.clock.set(NOW)
  const p = await notedPatient(dsl, fixed)
  const address = await p.me.app.retainPatientRecordAddress()
  // a practitioner of another organization: Patient D's referring organization is not reached by their active therapeutic area
  const outsider = await enroller(dsl, fixed, { on: dsl.device(alias('outsider')).practitioner })
  await outsider.app.openPatientRecordAt(address)
  expect(await outsider.app.patientRecord(), 'I cannot reach the record').toBeNull()
  const text = alias('Note on a patient out of reach')
  expect(await outsider.app.requestNoteAddition(address, text), 'a note sent for it all the same is refused').toBeTruthy()
  expect(await noteOf(p.me.app, p.id, text), 'no note is added to the record').toBeUndefined()
})
