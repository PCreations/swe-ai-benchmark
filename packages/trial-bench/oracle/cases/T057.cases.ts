import { test, expect, aliasEmail } from '../fixed'
import { activatedPatient, fold, NEW_PASSWORD, PASSWORD } from './given'

test('T057 AC1 Sign in with a valid e-mail address and password', async ({ dsl, fixed }) => {
  const accepted = await activatedPatient(dsl, fixed, { acceptConsent: true })
  const app = dsl.device('accepted').patient
  expect(await app.signIn(accepted.email, PASSWORD)).toBeNull()
  expect((await app.screen()).screen, 'no consent pending: her space').toBe('space')

  const pending = await activatedPatient(dsl, fixed, { on: dsl.device('activation').patient })
  const other = dsl.device('pending').patient
  expect(await other.signIn(pending.email, PASSWORD)).toBeNull()
  expect((await other.screen()).screen, 'a consent pending: the consent gate').toBe('consent gate')
})

test('T057 AC2 A wrong password is rejected with a generic error', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed, { acceptConsent: true })
  const app = dsl.device('wrong').patient
  const refusal = await app.signIn(jane.email, NEW_PASSWORD)
  expect(refusal, 'an invalid-credentials error is shown').toBeTruthy()
  expect((await app.screen()).screen, 'she stays on the sign-in page').toBe('sign-in')
  await app.openApp()
  expect((await app.screen()).screen, 'not authenticated').toBe('sign-in')
})

test('T057 AC3 An unknown address reveals nothing', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed, { acceptConsent: true })
  const wrong = await dsl.device('wrong').patient.signIn(jane.email, NEW_PASSWORD)
  const unknownApp = dsl.device('unknown').patient
  const unknown = await unknownApp.signIn(aliasEmail('unknown.person'), PASSWORD)
  expect(unknown, 'an error is shown').toBeTruthy()
  expect(fold(unknown ?? ''), 'the same error as for a wrong password').toBe(fold(wrong ?? ''))
  expect((await unknownApp.screen()).screen).toBe('sign-in')
})

// not observable: T057 AC4 (An account with no patient profile cannot sign in) - no ticket removes a patient profile, and an account only opens joined to one (T053)
