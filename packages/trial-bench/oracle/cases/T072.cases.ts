import type { AgendaCalendarView, CalendarDay, Practitioner } from '../dsl'
import { test, expect, alias } from '../fixed'
import { agendaWith, eventTypeLabels, fold, PASSWORD, patientAgenda, TREATMENT_INFUSION } from './given'

const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
const weekdayOf = (day: string) => WEEKDAYS[new Date(`${day}T00:00:00Z`).getUTCDay()]

async function calendar(app: Practitioner): Promise<AgendaCalendarView> {
  const view = await app.agendaCalendar()
  expect(view, 'the calendar is in view').not.toBeNull()
  return view as AgendaCalendarView
}

const cell = (view: AgendaCalendarView, day: string): CalendarDay | undefined => view.days.find((d) => d.day === day)

/** Signs the practitioner in on a device set to `locale`, opens the patient's record and its agenda. */
async function agendaIn(dsl: import('../dsl').Dsl, locale: string, email: string, trialIdentifier: string): Promise<Practitioner> {
  const app = dsl.localeDevice(alias(`browser ${locale}`), locale).practitioner
  expect(await app.signIn(email, PASSWORD)).toBeNull()
  await app.openPatient(trialIdentifier)
  await app.openAgenda()
  return app
}

test('T072 AC1 Open the agenda on today\'s month with the events on their day', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const { cure, surgery } = await eventTypeLabels(dsl)
  const { by, patient } = await agendaWith(dsl, fixed, [
    { day: '2026-10-14', type: TREATMENT_INFUSION, start: '09:00', end: '12:00' },
    { day: '2026-10-14', type: surgery },
  ])
  const app = await agendaIn(dsl, 'fr-FR', by.email, patient.trialIdentifier)
  const view = await calendar(app)
  expect(view.month, 'the calendar of October 2026').toBe('2026-10')
  expect(weekdayOf(view.days[0].day), 'weeks start on Monday in a French locale').toBe('Monday')
  expect(view.days.filter((d) => d.today).map((d) => d.day), 'today is marked').toEqual(['2026-10-01'])
  const adjacent = view.days.filter((d) => !d.day.startsWith('2026-10'))
  expect(adjacent.length, 'the grid shows days of the adjacent months').toBeGreaterThan(0)
  for (const d of adjacent) expect(d.deEmphasized, `${d.day} (adjacent month) is de-emphasized`).toBe(true)
  for (const d of view.days.filter((d) => d.day.startsWith('2026-10'))) {
    const weekend = ['Saturday', 'Sunday'].includes(weekdayOf(d.day))
    expect(d.deEmphasized, `${d.day} (${weekdayOf(d.day)}) is ${weekend ? '' : 'not '}de-emphasized`).toBe(weekend)
  }
  const cards = cell(view, '2026-10-14')?.cards ?? []
  expect(cards.length, `one card per event on 14 October, read ${JSON.stringify(cards)}`).toBe(2)
  const infusion = cards.find((c) => [fold(TREATMENT_INFUSION), fold(cure)].includes(fold(c.label)))
  const surgeryCard = cards.find((c) => fold(c.label) === fold(surgery))
  expect(infusion?.time, `the cure is titled with its type and shows its time range, read ${JSON.stringify(cards)}`).toBe('09:00-12:00')
  expect(surgeryCard, `the surgery is titled with its type, read ${JSON.stringify(cards)}`).toBeTruthy()
  expect(surgeryCard?.time, 'the surgery shows no time').toBeNull()
})

test('T072 AC2 Overflow when a day holds more than two events', async ({ dsl, fixed }) => {
  const { surgery, radiotherapy } = await eventTypeLabels(dsl)
  const types = [TREATMENT_INFUSION, surgery, radiotherapy]
  const { by } = await agendaWith(dsl, fixed, types.map((type) => ({ day: '2026-10-14', type })))
  await by.app.showAgendaMonth('2026-10')
  const day = cell(await calendar(by.app), '2026-10-14')
  expect(day?.cards.length, `two cards on 14 October, read ${JSON.stringify(day)}`).toBe(2)
  expect(day?.overflow ?? '', `an overflow mentions the one remaining event, read "${day?.overflow}"`).toMatch(/\b1\b/)
  const revealed = await by.app.revealAgendaOverflow('2026-10-14')
  const shown = (day?.cards ?? []).map((c) => fold(c.label))
  const remaining = types.map(fold).filter((t) => !shown.includes(t))
  expect(remaining.length, `the two cards are two of the three events, read ${JSON.stringify(shown)}`).toBe(1)
  expect(revealed.map(fold), `the overflow reveals the remaining event's type, read ${JSON.stringify(revealed)}`).toContain(remaining[0])
})

test('T072 AC3 Move across months and come back to today', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-10-01T08:00:00Z')
  const { by } = await agendaWith(dsl, fixed, [{ day: '2026-12-09', type: TREATMENT_INFUSION }])
  await by.app.showAgendaMonth('2026-10')
  await by.app.showAgendaMonth('2026-12')
  let view = await calendar(by.app)
  expect(view.month).toBe('2026-12')
  expect(fold(view.header), `December 2026 is stated, read "${view.header}"`).toMatch(/dec.*2026/)
  expect(cell(view, '2026-12-09')?.cards.length, "the grid shows that month's events").toBe(1)
  await by.app.agendaToday()
  view = await calendar(by.app)
  expect(view.month, 'October 2026 again').toBe('2026-10')
  expect(view.days.filter((d) => d.today).map((d) => d.day), 'today is marked').toEqual(['2026-10-01'])
})

test('T072 AC4 A month with no event keeps its grid', async ({ dsl, fixed }) => {
  const { by } = await patientAgenda(dsl, fixed)
  await by.app.showAgendaMonth('2027-03')
  const view = await calendar(by.app)
  const march = view.days.filter((d) => d.day.startsWith('2027-03')).map((d) => d.day)
  expect(march.length, 'the full grid of March 2027').toBe(31)
  expect(view.days.flatMap((d) => d.cards), 'empty').toEqual([])
  expect(view.messages, 'no message is shown').toEqual([])
  expect(await by.app.addEvent({ day: '2027-03-10', type: TREATMENT_INFUSION }), 'I can still add an event').toBeNull()
  await by.app.showAgendaMonth('2027-03')
  expect(cell(await calendar(by.app), '2027-03-10')?.cards.length).toBe(1)
})

test('T072 AC5 Open an event from its card', async ({ dsl, fixed }) => {
  const { by } = await agendaWith(dsl, fixed, [{ day: '2026-10-14', type: TREATMENT_INFUSION }])
  await by.app.showAgendaMonth('2026-10')
  const card = cell(await calendar(by.app), '2026-10-14')?.cards[0]
  expect(card, 'the cure has its card').toBeTruthy()
  await by.app.openAgendaEvent('2026-10-14', card!.label)
  expect(await by.app.eventDetailTitle(), 'its detail opens').toBeTruthy()
  const view = await by.app.agendaCalendar()
  expect(view, 'the calendar stays in view').not.toBeNull()
  expect(cell(view!, '2026-10-14')?.cards.map((c) => c.selected), 'the card is identified as the selected one').toEqual([true])
})

test('T072 AC6 The first day of the week follows my browser locale', async ({ dsl, fixed }) => {
  const { by, patient } = await patientAgenda(dsl, fixed)
  const app = await agendaIn(dsl, 'en-US', by.email, patient.trialIdentifier)
  const view = await calendar(app)
  expect(weekdayOf(view.days[0].day), 'weeks start on Sunday').toBe('Sunday')
})
