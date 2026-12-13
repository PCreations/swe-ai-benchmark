import type { AgendaNoteCard, Practitioner } from '../dsl'
import { test, expect, alias } from '../fixed'
import {
  editNoteOn,
  fold,
  holds,
  namedWithProfession,
  notedPatient,
  noteOn,
  parisAt,
  plusDays,
  pose,
  practitionerOnNewDevice,
} from './given'

// Each scenario has a patient of its own (Patient A), enrolled under a trial of its own in the organization of a practitioner of its own
// (profession "Nurse": the strict profession list offers no "Nurse coordinator", T012) who writes the notes from the record (T135), a
// treatment infusion posed on its agenda. A note saved on an earlier day is saved with the test clock on that day; the agenda is then read
// on a device signed in afresh on X (24-hour idle limit, T023).
const X = '2027-01-11'

/** On `app`, opens the patient's agenda at the month of `day` and returns the note cards of `day`. */
async function noteCardsOn(app: Practitioner, id: string, day: string): Promise<AgendaNoteCard[]> {
  await app.openPatient(id)
  await app.openAgenda()
  await app.showAgendaMonth(day.slice(0, 7))
  return ((await app.agendaNoteCards()) ?? []).filter((c) => c.day === day)
}

test('T138 AC1 See a note in the agenda', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const yesterday = plusDays(X, -1)
  await fixed.clock.set(parisAt(yesterday, '10:00'))
  const p = await notedPatient(dsl, fixed)
  await pose(p.me.app, p.id, yesterday)
  const text = alias('Called the patient after the infusion')
  await noteOn(p.me.app, p.id, text)
  await fixed.clock.set(parisAt(X, '09:00'))
  const app = await practitionerOnNewDevice(dsl, p.me.email)
  const cards = await noteCardsOn(app, p.id, yesterday)
  expect(cards.length, `I see the note at yesterday's date, read ${JSON.stringify(cards)}`).toBe(1)
  expect(holds(cards[0].text, namedWithProfession(p.me, 'Nurse')), `signed with its author named with profession, read "${cards[0].text}"`).toBe(true)
  expect((await app.agenda()).cards.filter((c) => c.day === yesterday).length, 'alongside the patient events').toBeGreaterThan(0)
})

test('T138 AC2 Open a note onto its detail', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(parisAt(X, '09:00'))
  const p = await notedPatient(dsl, fixed)
  const first = alias('Fever reported on the phone')
  const edited = `${first}, 38.2 in the evening`
  await noteOn(p.me.app, p.id, first)
  await editNoteOn(p.me.app, p.id, first, edited)
  expect((await noteCardsOn(p.me.app, p.id, X)).length, 'precondition: the note is in the agenda').toBe(1)
  await p.me.app.openAgendaNote(X, first)
  const detail = await p.me.app.agendaNoteDetail()
  expect(detail, 'the note opens onto its detail').not.toBeNull()
  expect(fold(detail!.text), 'I read its full text').toBe(fold(edited))
  expect(holds(detail!.author, namedWithProfession(p.me, 'Nurse')), `its author and profession, read "${detail!.author}"`).toBe(true)
  expect(detail!.edited !== null && holds(detail!.edited.by, p.me.lastName) && detail!.edited.at.trim().length > 0, `that it was edited, by whom and when, read ${JSON.stringify(detail!.edited)}`).toBe(true)
  expect((detail!.previousVersions ?? []).map(fold), 'I can reach its previous version').toContain(fold(first))
})

test('T138 AC3 A retracted note stays in the agenda', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(parisAt(X, '09:00'))
  const p = await notedPatient(dsl, fixed)
  const text = alias('Same call noted twice')
  await noteOn(p.me.app, p.id, text)
  await p.me.app.startRetractingNote(text)
  await p.me.app.chooseRetractionReason('Duplicate')
  expect((await p.me.app.confirmNoteRetraction()).retracted, 'precondition: the note is retracted with the reason Duplicate').toBe(true)
  const cards = await noteCardsOn(p.me.app, p.id, X)
  expect(cards.length, `I see the note in the agenda, read ${JSON.stringify(cards)}`).toBe(1)
  await p.me.app.openAgendaNote(X, text)
  const retraction = (await p.me.app.agendaNoteDetail())?.retracted ?? null
  expect(cards[0].retracted || retraction !== null, 'identified as retracted').toBe(true)
  expect(retraction !== null && holds(retraction.by, p.me.lastName) && retraction.at.trim().length > 0, `with who retracted it and when, read ${JSON.stringify(retraction)}`).toBe(true)
  expect(holds(retraction?.reason, 'Duplicate'), 'and the reason').toBe(true)
})

test('T138 AC4 The notes in the agenda calendar', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  // one note on 7 December 2026, the other on X (11 January 2027), each written on its day
  const earlier = plusDays(X, -35)
  await fixed.clock.set(parisAt(earlier, '09:00'))
  const p = await notedPatient(dsl, fixed)
  const december = alias('Consultation before the treatment')
  await noteOn(p.me.app, p.id, december)
  await fixed.clock.set(parisAt(X, '09:00'))
  const app = await practitionerOnNewDevice(dsl, p.me.email)
  const january = alias('First infusion went well')
  await noteOn(app, p.id, january)
  for (const [day, text] of [[X, january], [earlier, december]] as const) {
    const cards = await noteCardsOn(app, p.id, day)
    expect(cards.length, `moving through the calendar, I find the note of ${day} at its date, read ${JSON.stringify(cards)}`).toBe(1)
    await app.openAgendaNote(day, text)
    expect(fold((await app.agendaNoteDetail())?.text ?? ''), `the card of ${day} is that note`).toBe(fold(text))
  }
})

test('T138 AC5 No note yet', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set(parisAt(X, '09:00'))
  const p = await notedPatient(dsl, fixed)
  await pose(p.me.app, p.id, X)
  await p.me.app.openPatient(p.id)
  await p.me.app.openAgenda()
  await p.me.app.showAgendaMonth(X.slice(0, 7))
  expect((await p.me.app.agenda()).cards.filter((c) => c.day === X).length, 'I see the patient events').toBeGreaterThan(0)
  expect(await p.me.app.agendaNoteCards(), 'and no note').toEqual([])
  const messages = (await p.me.app.agendaCalendar())?.messages ?? []
  expect(messages.filter((m) => /note/i.test(m)), `no empty note placeholder, read ${JSON.stringify(messages)}`).toEqual([])
})
