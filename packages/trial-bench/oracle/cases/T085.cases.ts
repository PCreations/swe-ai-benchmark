import { test, expect, judgedFrom } from '../fixed'
import { laAt, messagesToPatient, plusDays, pose, qolJournalPatient, QOL_PROGRAM, zonedInstant } from './given'

const NOW = '2026-12-01T12:00:00Z'
const DAY0 = '2027-01-11'

test('T085 AC1 The program\'s time zone', async ({ dsl }) => {
  const program = await dsl.developer.programTemplate(QOL_PROGRAM)
  expect(program, 'the reference program is in the library').not.toBeNull()
  expect(program!.timeZone, 'its time zone is America/Los_Angeles').toBe('America/Los_Angeles')
})

test('T085 AC2 An opening time of day in the program\'s time zone', async ({ dsl, fixed }) => {
  judgedFrom('T086')
  test.setTimeout(150_000)
  await fixed.clock.set(NOW)
  // the patient's organization keeps the default Timezone Europe/Paris, which its care pathway takes at activation
  const g = await qolJournalPatient(dsl, fixed)
  await pose(g.by.app, g.patient.trialIdentifier, DAY0)
  // the clock first passes the windows opened before day 0 (the milestones baseline), so that only day 0's openings remain to come
  let previous = laAt(plusDays(DAY0, -1), '12:00')
  await fixed.clock.set(previous)
  const sentAt = async (instant: string) => {
    await fixed.clock.set(instant)
    const sent = await messagesToPatient(fixed, g, previous, instant)
    previous = instant
    return sent.length
  }
  expect(await sentAt(zonedInstant(DAY0, '10:05', 'Europe/Paris')), 'nothing opens at 10:00 in Europe/Paris').toBe(0)
  expect(await sentAt(zonedInstant(DAY0, '10:05', 'UTC')), 'nothing opens at 10:00 UTC').toBe(0)
  expect(await sentAt(laAt(DAY0, '09:55')), 'nothing has opened yet just before 10:00 in America/Los_Angeles').toBe(0)
  expect(await sentAt(laAt(DAY0, '10:05')), '"Daily Symptom A" of day 0 opened at 10:00 in America/Los_Angeles: the patient is notified').toBeGreaterThan(0)
})

// not observable: T085 AC3 (No closing time of day) - a closing that is a day rather than a time of day only shows in when a questionnaire
// leaves the Journal, at a day boundary no ticket fixes (start or end of the closing day)
