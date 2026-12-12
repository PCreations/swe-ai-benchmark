import { test, expect, retiredBy, judgedFrom } from '../fixed'
import { activePractitioner, APP_SCREENS, lastLinkTo, PASSWORD, readyPractitioner } from './given'

test('T025 AC1 First authentication shows the gate', async ({ dsl, fixed }) => {
  const viaActivation = await activePractitioner(dsl, fixed, { acceptConsent: false })
  const app = viaActivation.app
  expect((await app.screen()).screen).toBe('consent gate')
  const gate = await app.consentGate()
  expect(gate?.documents.join(' ')).toMatch(/terms of service/i)
  expect(gate?.documents.join(' ')).toMatch(/privacy policy/i)
  await app.tryToGetPastConsentGate()
  expect((await app.screen()).screen).toBe('consent gate')
  await app.acceptConsent()
  // not observable: the recorded consent (type, moment, identifier) is shown nowhere
  expect(APP_SCREENS).toContain((await app.screen()).screen)

  const viaSignIn = await readyPractitioner(dsl)
  await dsl.backOffice.invitePractitioner(viaSignIn.email)
  const activation = dsl.device('activation').practitioner
  expect(await activation.activateAccount(await lastLinkTo(fixed, viaSignIn.email), PASSWORD)).toBeNull()
  const signIn = dsl.device('sign-in').practitioner
  expect(await signIn.signIn(viaSignIn.email, PASSWORD)).toBeNull()
  expect((await signIn.screen()).screen).toBe('consent gate')
  await signIn.tryToGetPastConsentGate()
  expect((await signIn.screen()).screen).toBe('consent gate')
  await signIn.acceptConsent()
  expect(APP_SCREENS).toContain((await signIn.screen()).screen)
})

test('T025 AC2 A newly pending consent gates a practitioner whose consent is recorded', async ({ dsl, fixed }) => {
  retiredBy('T060')
  const p = await activePractitioner(dsl, fixed, { acceptConsent: true })
  await dsl.developer.armPendingConsent(p.email)
  const app = dsl.device('again').practitioner
  expect(await app.signIn(p.email, PASSWORD)).toBeNull()
  expect((await app.screen()).screen).toBe('consent gate')
  await dsl.backOffice.openPractitioner(p.email, 'General')
  expect((await dsl.backOffice.practitionerSidebar()).identity.status).toBe('ACTIVE')
  await app.acceptConsent()
  // not observable: that the new consent record sits alongside the retained previous one
  expect(APP_SCREENS).toContain((await app.screen()).screen)
})

test('T025 AC3 Recorded consent skips the gate', async ({ dsl, fixed }) => {
  const p = await activePractitioner(dsl, fixed, { acceptConsent: true })
  const app = dsl.device('again').practitioner
  expect(await app.signIn(p.email, PASSWORD)).toBeNull()
  expect(APP_SCREENS).toContain((await app.screen()).screen)
})

test('T025 AC4 Gate reappears while consent is not recorded', async ({ dsl, fixed }) => {
  const p = await activePractitioner(dsl, fixed, { acceptConsent: false })
  expect((await p.app.screen()).screen).toBe('consent gate')
  const again = dsl.device('again').practitioner
  expect(await again.signIn(p.email, PASSWORD)).toBeNull()
  expect((await again.screen()).screen).toBe('consent gate')
  await again.tryToGetPastConsentGate()
  expect((await again.screen()).screen).toBe('consent gate')

  const reset = dsl.device('reset').practitioner
  await reset.requestPasswordReset(p.email)
  await reset.followLink(await lastLinkTo(fixed, p.email))
  expect(await reset.setNewPassword('Res3t!Password#7', { signOutOtherDevices: false })).toBeNull()
  // the reset ticket does not say whether a reset signs the practitioner in: either way, the app stays out of reach
  const afterSetting = await reset.screen()
  expect(['consent gate', 'sign-in'].includes(afterSetting.screen),
    `right after setting the new password the practitioner sees ${JSON.stringify(afterSetting)}, expected the consent gate (signed in transparently) or the sign-in screen`).toBe(true)
  const afterReset = dsl.device('after-reset').practitioner
  expect(await afterReset.signIn(p.email, 'Res3t!Password#7')).toBeNull()
  expect((await afterReset.screen()).screen).toBe('consent gate')
  await afterReset.tryToGetPastConsentGate()
  expect((await afterReset.screen()).screen).toBe('consent gate')
  await afterReset.acceptConsent()
  expect(APP_SCREENS).toContain((await afterReset.screen()).screen)
})

test('T025 AC5 Read the documents without losing my place', async ({ dsl, fixed }) => {
  const p = await activePractitioner(dsl, fixed, { acceptConsent: false })
  const app = p.app
  const before = await app.consentGate()
  for (const document of ['terms of service', 'privacy policy'] as const) {
    const opened = await app.readConsentDocument(document)
    expect(opened.openedInSeparateWindow).toBe(true)
    expect((await app.screen()).screen).toBe('consent gate')
    expect(await app.consentGate()).toEqual(before)
  }
})

test('T025 AC1 First authentication shows the gate (accepting reaches the Patients view)', async ({ dsl, fixed }) => {
  judgedFrom('T043')
  const p = await activePractitioner(dsl, fixed)
  expect((await p.app.screen()).screen).toBe('consent gate')
  await p.app.acceptConsent()
  expect((await p.app.screen()).screen).toBe('patients view')
})

test('T025 AC3 Recorded consent skips the gate (straight to the Patients view)', async ({ dsl, fixed }) => {
  judgedFrom('T043')
  const p = await activePractitioner(dsl, fixed, { acceptConsent: true })
  const app = dsl.device('again').practitioner
  expect(await app.signIn(p.email, PASSWORD)).toBeNull()
  expect((await app.screen()).screen).toBe('patients view')
})
