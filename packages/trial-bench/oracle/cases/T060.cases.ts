import { test, expect } from '../fixed'
import { activatedPatient, activePractitioner, APP_SCREENS, lastLinkTo, NEW_PASSWORD, PASSWORD } from './given'

test('T060 AC1 Nothing is written at patient profile creation', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed)
  const consent = await jane.app.requestConsentState('en-GB')
  expect(consent?.type).toBe('TERMS_AND_PRIVACY')
  expect(consent?.status).toBe('PENDING')
  // not observable: that no record was written - the consent trail is exposed to no client
})

test('T060 AC2 Pending is derived from the absence of an acceptance', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed)
  expect((await jane.app.requestConsentState('en-GB'))?.status).toBe('PENDING')
  expect((await jane.app.requestConsentState('en-GB'))?.status, 'read again: still PENDING').toBe('PENDING')
  expect((await jane.app.requestConsentAcceptance()).error).toBeNull()
  expect((await jane.app.requestConsentState('en-GB'))?.status).toBe('ACCEPTED')

  const p = await activePractitioner(dsl, fixed, { on: dsl.device('practitioner').practitioner })
  expect((await p.app.screen()).screen, 'no acceptance: the practitioner consent is pending').toBe('consent gate')
  await p.app.acceptConsent()
  const again = dsl.device('practitioner again').practitioner
  expect(await again.signIn(p.email, PASSWORD)).toBeNull()
  expect(APP_SCREENS, 'accepted: the gate is not shown').toContain((await again.screen()).screen)
  // not observable: that reading writes nothing and that the trail holds the acceptance only - the trail is exposed to no client
})

test('T060 AC3 An accepted consent is not asked again', async ({ dsl, fixed }) => {
  const p = await activePractitioner(dsl, fixed, { acceptConsent: true })
  // the developer operation arming a pending consent is withdrawn: whether the call fails or goes through, it must not gate the practitioner
  await dsl.developer.armPendingConsent(p.email).catch(() => undefined)
  const app = dsl.device('again').practitioner
  expect(await app.signIn(p.email, PASSWORD)).toBeNull()
  expect(APP_SCREENS, 'the gate is not shown').toContain((await app.screen()).screen)
})

test('T060 AC4 The gate still holds while no acceptance is recorded', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed)
  expect((await jane.app.screen()).screen, 'precondition: she leaves the consent screen without accepting').toBe('consent gate')
  const later = dsl.device('sign-in').patient
  expect(await later.signIn(jane.email, PASSWORD)).toBeNull()
  expect((await later.screen()).screen).toBe('consent gate')
  await later.tryToGetPast()
  expect((await later.screen()).screen).toBe('consent gate')

  const reset = dsl.device('reset').patient
  await reset.requestPasswordReset(jane.email)
  await reset.followLink(await lastLinkTo(fixed, jane.email))
  expect(await reset.setNewPassword(NEW_PASSWORD, NEW_PASSWORD)).toBeNull()
  const afterReset = dsl.device('after reset').patient
  expect(await afterReset.signIn(jane.email, NEW_PASSWORD)).toBeNull()
  expect((await afterReset.screen()).screen).toBe('consent gate')
  await afterReset.tryToGetPast()
  expect((await afterReset.screen()).screen).toBe('consent gate')
})

test('T060 AC5 One trail per audience', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed, { acceptConsent: true })
  expect((await jane.app.requestConsentState('en-GB'))?.status, 'precondition: a patient account holds an acceptance').toBe('ACCEPTED')
  const p = await activePractitioner(dsl, fixed, { on: dsl.device('activation').practitioner })
  const app = dsl.device('practitioner').practitioner
  expect(await app.signIn(p.email, PASSWORD)).toBeNull()
  expect((await app.screen()).screen, 'the practitioner gate is shown').toBe('consent gate')
})

// not observable: T060 AC6 (Accounts recorded under the earlier model) - records written under the earlier model cannot be built once the change is delivered
