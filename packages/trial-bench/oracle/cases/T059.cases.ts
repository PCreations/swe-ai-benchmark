import { test, expect } from '../fixed'
import { activatedPatient, PASSWORD } from './given'

test('T059 AC1 Sign out removes the session from this browser', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed, { acceptConsent: true })
  const app = dsl.device('browser').patient
  expect(await app.signIn(jane.email, PASSWORD)).toBeNull()
  const credentials = await app.retainSessionCredentials()
  await app.signOut()
  expect(await app.browserHoldsCredentials(credentials), 'the session tokens are deleted from the browser').toBe(false)
  await app.openApp()
  expect((await app.screen()).screen, 'the next entry requires signing in').toBe('sign-in')
  expect(await app.signIn(jane.email, PASSWORD), 'signing in with e-mail address and password lets her in again').toBeNull()
})

test('T059 AC2 Sign-out is per browser only', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed, { acceptConsent: true })
  const first = dsl.device('first').patient
  const second = dsl.device('second').patient
  expect(await first.signIn(jane.email, PASSWORD)).toBeNull()
  expect(await second.signIn(jane.email, PASSWORD)).toBeNull()
  const kept = await second.retainSessionCredentials()
  await first.signOut()
  await second.useApp()
  expect((await second.screen()).screen, 'the second browser stays signed in').toBe('space')
  expect(await second.apiAcceptsCredentials(kept), 'its session is still accepted').toBe(true)
})
