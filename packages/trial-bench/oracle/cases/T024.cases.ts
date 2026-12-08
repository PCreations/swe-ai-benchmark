import { test, expect } from '../fixed'
import { activePractitioner } from './given'

test('T024 AC1 Confirmed log-out ends the session', async ({ dsl, fixed }) => {
  const p = await activePractitioner(dsl, fixed, { acceptConsent: 'when asked' })
  const app = p.app
  const credentials = await app.retainSessionCredentials()
  expect(await app.startLogOut()).toBe(true)
  await app.confirmLogOut()
  expect((await app.screen()).screen).toBe('sign-in')
  expect(await app.apiAcceptsCredentials(credentials)).toBe(false)
  expect(await app.refreshAcceptsCredentials(credentials)).toBe(false)
  await app.useApp()
  expect((await app.screen()).screen).toBe('sign-in')
})

test('T024 AC2 Cancelled log-out keeps me signed in', async ({ dsl, fixed }) => {
  const p = await activePractitioner(dsl, fixed, { acceptConsent: 'when asked' })
  const app = p.app
  const before = await app.screen()
  const credentials = await app.retainSessionCredentials()
  expect(await app.startLogOut()).toBe(true)
  await app.cancelLogOut()
  expect((await app.screen()).screen).toBe(before.screen)
  expect(await app.retainSessionCredentials()).toBe(credentials)
  expect(await app.apiAcceptsCredentials(credentials)).toBe(true)
  await app.useApp()
  expect((await app.screen()).screen).not.toBe('sign-in')
})

test('T024 AC3 Stale token rejected', async ({ dsl, fixed }) => {
  const p = await activePractitioner(dsl, fixed, { acceptConsent: 'when asked' })
  const app = p.app
  const credentials = await app.retainSessionCredentials()
  expect(await app.apiAcceptsCredentials(credentials)).toBe(true)
  await app.startLogOut()
  await app.confirmLogOut()
  expect(await app.apiAcceptsCredentials(credentials)).toBe(false)
  expect(await app.refreshAcceptsCredentials(credentials)).toBe(false)
})
