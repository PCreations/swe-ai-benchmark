import { test, expect, aliasEmail } from '../fixed'
import { activatedPatient, lastLinkTo, NEW_PASSWORD, PASSWORD } from './given'

const THIRD_PASSWORD = 'Th1rd!Secret#3x'
const BREAKING: string[] = ['Sh0rt!pw', 'abcdefghijk1!', 'ABCDEFGHIJK1!', 'Abcdefghijk!', 'Abcdefghijk1']

test('T058 AC1 Reset the password through the e-mailed link', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-05-04T08:00:00Z')
  const jane = await activatedPatient(dsl, fixed, { acceptConsent: true })
  const app = dsl.device('reset').patient
  const sent = (await fixed.outbox.to(jane.email)).length
  const confirmation = await app.requestPasswordReset(jane.email)
  expect(confirmation, `the confirmation names e-mail as the channel: ${confirmation}`).toMatch(/e-?mail/i)
  expect(await fixed.outbox.to(jane.email), 'a reset link is e-mailed').toHaveLength(sent + 1)
  await fixed.clock.advance(4)
  await app.followLink(await lastLinkTo(fixed, jane.email))
  expect((await app.screen()).screen).toBe('reset password')
  expect(await app.setNewPassword(NEW_PASSWORD, NEW_PASSWORD)).toBeNull()
  expect(await dsl.device('new password').patient.signIn(jane.email, NEW_PASSWORD)).toBeNull()
  expect(await dsl.device('former password').patient.signIn(jane.email, PASSWORD), 'the former password no longer signs her in').toBeTruthy()
})

test('T058 AC2 A new password breaking the policy is refused', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed, { acceptConsent: true })
  const app = dsl.device('reset').patient
  await app.requestPasswordReset(jane.email)
  await app.followLink(await lastLinkTo(fixed, jane.email))
  const attempts: [string, string][] = [...BREAKING.map((p): [string, string] => [p, p]), [NEW_PASSWORD, THIRD_PASSWORD]]
  for (const [password, confirmation] of attempts) {
    expect(await app.setNewPassword(password, confirmation), `"${password}" / "${confirmation}" is refused and she is told why`).toBeTruthy()
  }
  expect(await dsl.device('former password').patient.signIn(jane.email, PASSWORD), 'the former password still signs her in').toBeNull()
})

test('T058 AC3 An address that identifies no account gets the same answer', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed, { acceptConsent: true })
  const known = await dsl.device('known').patient.requestPasswordReset(jane.email)
  const nobody = aliasEmail('unknown.person')
  const unknown = await dsl.device('unknown').patient.requestPasswordReset(nobody)
  expect(unknown, 'the same confirmation').toBe(known)
  expect(await fixed.outbox.to(nobody), 'no link is sent').toEqual([])
})

test('T058 AC4 An expired or already-used link resets nothing', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-05-04T08:00:00Z')
  const jane = await activatedPatient(dsl, fixed, { acceptConsent: true })
  const cannotSet = async (device: string, link: string, password: string) => {
    const app = dsl.device(device).patient
    await app.followLink(link)
    const screen = await app.screen()
    if (screen.screen === 'reset password') expect(await app.setNewPassword(password, password), `${device}: the new password is refused`).toBeTruthy()
    expect(await dsl.device(`${device} check`).patient.signIn(jane.email, password), `${device}: the password was not changed`).toBeTruthy()
  }
  await dsl.device('request').patient.requestPasswordReset(jane.email)
  const expired = await lastLinkTo(fixed, jane.email)
  await fixed.clock.advance(6)
  await cannotSet('expired', expired, NEW_PASSWORD)
  expect(await dsl.device('current after expired').patient.signIn(jane.email, PASSWORD), 'her current password is unchanged').toBeNull()

  await dsl.device('request again').patient.requestPasswordReset(jane.email)
  const once = await lastLinkTo(fixed, jane.email)
  const first = dsl.device('first use').patient
  await first.followLink(once)
  expect(await first.setNewPassword(NEW_PASSWORD, NEW_PASSWORD)).toBeNull()
  await cannotSet('used', once, THIRD_PASSWORD)
  expect(await dsl.device('current after used').patient.signIn(jane.email, NEW_PASSWORD), 'her current password is unchanged').toBeNull()
})

test('T058 AC5 Start the reset again to get a new link', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed, { acceptConsent: true })
  const app = dsl.device('reset').patient
  const first = await app.requestPasswordReset(jane.email)
  const firstLink = await lastLinkTo(fixed, jane.email)
  const sent = (await fixed.outbox.to(jane.email)).length
  const again = await dsl.device('again').patient.requestPasswordReset(jane.email)
  expect(again, 'the same confirmation').toBe(first)
  expect(await fixed.outbox.to(jane.email), 'a new link is e-mailed').toHaveLength(sent + 1)
  const secondLink = await lastLinkTo(fixed, jane.email)
  expect(secondLink, 'a new link').not.toBe(firstLink)
  const opener = dsl.device('opener').patient
  await opener.followLink(secondLink)
  expect((await opener.screen()).screen).toBe('reset password')
})

test('T058 AC6 A patient who never set a password sets one through the reset', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed, { setPassword: false })
  const app = dsl.device('reset').patient
  await app.requestPasswordReset(jane.email)
  await app.followLink(await lastLinkTo(fixed, jane.email))
  expect(await app.setNewPassword(PASSWORD, PASSWORD)).toBeNull()
  expect(await dsl.device('sign-in').patient.signIn(jane.email, PASSWORD)).toBeNull()
})
