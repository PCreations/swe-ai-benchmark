import { test, expect, judgedFrom, retiredBy } from '../fixed'
import { enroller, fold, invitedPatient, openTrial, PASSWORD, tampered } from './given'

const SIGNED_OUT = ['sign-in', 'link no longer valid']

test('T053 AC1 Follow the invitation link of an invited patient', async ({ dsl, fixed }) => {
  for (const channel of ['e-mail', 'SMS'] as const) {
    const jane = await invitedPatient(dsl, fixed, { channels: [channel] })
    const app = dsl.device(`followed by ${channel}`).patient
    await app.followLink(jane.link)
    expect(SIGNED_OUT, `link received by ${channel}: signed in`).not.toContain((await app.screen()).screen)
    expect((await jane.by.app.findPatientRow(jane.patient.trialIdentifier))?.accountStatus, `link received by ${channel}`).toBe('ACTIVE')
  }
})

test('T053 AC1 Follow the invitation link of an invited patient (on the password step)', async ({ dsl, fixed }) => {
  judgedFrom('T054')
  const jane = await invitedPatient(dsl, fixed)
  await dsl.patient.followLink(jane.link)
  expect((await dsl.patient.screen()).screen).toBe('set password')
})

test('T053 AC1 Follow the invitation link of an invited patient (the account is identified by the e-mail address)', async ({ dsl, fixed }) => {
  judgedFrom('T057')
  const jane = await invitedPatient(dsl, fixed)
  await dsl.patient.followLink(jane.link)
  expect(await dsl.patient.setPassword(PASSWORD, PASSWORD)).toBeNull()
  expect(await dsl.device('again').patient.signIn(jane.email, PASSWORD)).toBeNull()
})

test('T053 AC2 The link works long after the send', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-03-02T09:00:00Z')
  const jane = await invitedPatient(dsl, fixed)
  await fixed.clock.advance(400 * 24 * 60)
  await dsl.patient.followLink(jane.link)
  expect(SIGNED_OUT).not.toContain((await dsl.patient.screen()).screen)
  const practitioner = dsl.device('later').practitioner
  expect(await practitioner.signIn(jane.by.email, PASSWORD)).toBeNull()
  expect((await practitioner.findPatientRow(jane.patient.trialIdentifier))?.accountStatus).toBe('ACTIVE')
})

test('T053 AC3 A link that already activated an account opens no session', async ({ dsl, fixed }) => {
  const jane = await invitedPatient(dsl, fixed)
  await dsl.patient.followLink(jane.link)
  const again = dsl.device('again').patient
  await again.followLink(jane.link)
  const screen = await again.screen()
  expect(screen.screen).toBe('link no longer valid')
  expect(screen.message, 'told the link can no longer be used').toBeTruthy()
  expect((await jane.by.app.findPatientRow(jane.patient.trialIdentifier))?.accountStatus).toBe('ACTIVE')
  // not observable: that no second account was opened - no screen lists a patient's accounts
})

test('T053 AC3 A link that already activated an account opens no session (led to the sign-in page)', async ({ dsl, fixed }) => {
  judgedFrom('T057')
  const jane = await invitedPatient(dsl, fixed)
  await dsl.patient.followLink(jane.link)
  const again = dsl.device('again').patient
  await again.followLink(jane.link)
  const screen = await again.screen()
  expect(screen.screen).toBe('link no longer valid')
  await again.goOnFromLinkPage()
  expect((await again.screen()).screen, `led on from ${JSON.stringify(screen)}`).toBe('sign-in')
})

test('T053 AC4 An unknown link reveals nothing', async ({ dsl, fixed }) => {
  const jane = await invitedPatient(dsl, fixed)
  await dsl.patient.followLink(jane.link)
  const used = dsl.device('used').patient
  await used.followLink(jane.link)
  const usedScreen = await used.screen()
  const unknown = dsl.device('tampered').patient
  await unknown.followLink(tampered(jane.link))
  const unknownScreen = await unknown.screen()
  expect(unknownScreen.screen).toBe('link no longer valid')
  expect(fold(unknownScreen.message ?? ''), 'the same message as for a link already used').toBe(fold(usedScreen.message ?? ''))
  expect(unknownScreen.message ?? '', 'no e-mail address is named').not.toContain(jane.email)
  expect(usedScreen.message ?? '', 'no e-mail address is named').not.toContain(jane.email)
})

test('T053 AC5 A link followed where another patient is signed in opens no session', async ({ dsl, fixed }) => {
  const by = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, by.organizations, 'AURORA-2')
  const other = await invitedPatient(dsl, fixed, { by: { practitioner: by, trial } })
  const jane = await invitedPatient(dsl, fixed, { by: { practitioner: by, trial } })
  const browser = dsl.patient
  await browser.followLink(other.link)
  const otherSession = await browser.retainSessionCredentials()
  await browser.followLink(jane.link)
  expect((await by.app.findPatientRow(jane.patient.trialIdentifier))?.accountStatus, 'no account is opened for Jane').toBe('INVITATION_PENDING')
  expect(await browser.apiAcceptsCredentials(otherSession), "the other patient's session is untouched").toBe(true)
  expect(await browser.browserHoldsCredentials(otherSession), "the browser still holds the other patient's session").toBe(true)
})

test('T053 AC5 A link followed where another patient is signed in opens no session (followed again once that session is closed)', async ({ dsl, fixed }) => {
  judgedFrom('T059')
  const by = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, by.organizations, 'AURORA-2')
  const other = await invitedPatient(dsl, fixed, { by: { practitioner: by, trial } })
  const jane = await invitedPatient(dsl, fixed, { by: { practitioner: by, trial } })
  const browser = dsl.patient
  await browser.followLink(other.link)
  expect(await browser.setPassword(PASSWORD, PASSWORD)).toBeNull()
  await browser.acceptConsent()
  await browser.followLink(jane.link)
  expect((await by.app.findPatientRow(jane.patient.trialIdentifier))?.accountStatus).toBe('INVITATION_PENDING')
  await browser.openApp()
  await browser.signOut()
  await browser.followLink(jane.link)
  expect(SIGNED_OUT).not.toContain((await browser.screen()).screen)
  expect((await by.app.findPatientRow(jane.patient.trialIdentifier))?.accountStatus).toBe('ACTIVE')
})

test('T053 AC6 The practitioner reads an activated account', async ({ dsl, fixed }) => {
  retiredBy('T122')
  const jane = await invitedPatient(dsl, fixed)
  await dsl.patient.followLink(jane.link)
  await jane.by.app.openPatient(jane.patient.trialIdentifier)
  const closed = await jane.by.app.accountStatus()
  expect(closed, `reads active: ${closed}`).toMatch(/\bactive\b/i)
  expect(fold(closed), `reads how recently it was used: ${closed}`).not.toBe('active')
  const opened = await jane.by.app.openAccountStatus()
  expect(opened.text, `states when the account was activated: ${opened.text}`).toMatch(/activat/i)
  expect(opened.actions, 'no action').toEqual([])
})

test('T053 AC7 An activated patient is past inviting', async ({ dsl, fixed }) => {
  const jane = await invitedPatient(dsl, fixed)
  await dsl.patient.followLink(jane.link)
  const app = jane.by.app
  await app.openPatient(jane.patient.trialIdentifier)
  const record = (await app.patientRecord())!
  expect(record.actions.filter((a) => /invit/i.test(a)), `actions on the record: ${JSON.stringify(record.actions)}`).toEqual([])
  const sent = (await fixed.outbox.to(jane.email)).length
  expect(await app.requestPatientInvitation(jane.patient.trialIdentifier, { email: jane.email, phoneNumber: jane.phone.national }, ['e-mail']), 'a send reaching the system is refused').toBeTruthy()
  expect(await fixed.outbox.to(jane.email), 'nothing is dispatched').toHaveLength(sent)
})

test('T053 AC7 An activated patient is past inviting (no send from the account status)', async ({ dsl, fixed }) => {
  retiredBy('T122')
  const jane = await invitedPatient(dsl, fixed)
  await dsl.patient.followLink(jane.link)
  await jane.by.app.openPatient(jane.patient.trialIdentifier)
  expect((await jane.by.app.openAccountStatus()).actions, 'no send is offered from the account status').toEqual([])
})
