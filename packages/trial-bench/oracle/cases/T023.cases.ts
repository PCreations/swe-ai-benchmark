import { test, expect } from '../fixed'
import { activePractitioner, PASSWORD } from './given'

test('T023 AC1 Transparent refresh', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  await fixed.clock.set('2026-06-01T07:00:00Z')
  const p = await activePractitioner(dsl, fixed, { acceptConsent: 'when asked' })
  const app = p.app
  for (let i = 0; i < 36; i++) {
    await fixed.clock.advance(5)
    await app.useApp()
    expect((await app.screen()).screen).not.toBe('sign-in')
  }
  await fixed.clock.advance(23 * 60)
  await app.useApp()
  expect((await app.screen()).screen).not.toBe('sign-in')
})

test('T023 AC2 Idle expiry after 24 hours', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-06-01T07:00:00Z')
  const p = await activePractitioner(dsl, fixed, { acceptConsent: 'when asked' })
  const app = p.app
  await app.useApp()
  await fixed.clock.advance(24 * 60 + 1)
  await app.useApp()
  // not observable: the rejection reason ("idle-expired") of the refresh token is internal
  expect((await app.screen()).screen).toBe('sign-in')
  await app.useApp()
  expect((await app.screen()).screen).toBe('sign-in')
  expect(await app.signIn(p.email, PASSWORD)).toBeNull()
  expect((await app.screen()).screen).not.toBe('sign-in')
})

test('T023 AC3 Hard cap after 7 days', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set('2026-06-01T07:00:00Z')
  const p = await activePractitioner(dsl, fixed, { acceptConsent: 'when asked' })
  const signedInAt = Date.parse(await fixed.clock.now())
  const app = p.app
  for (let elapsed = 0; elapsed + 20 * 60 < 7 * 24 * 60; elapsed += 20 * 60) {
    await fixed.clock.advance(20 * 60)
    await app.useApp()
    expect((await app.screen()).screen).not.toBe('sign-in')
  }
  await fixed.clock.set(new Date(signedInAt + 7 * 24 * 3600_000 + 5 * 60_000).toISOString())
  await app.useApp()
  // not observable: the rejection reason ("max-lifespan-expired") of the refresh token is internal
  expect((await app.screen()).screen).toBe('sign-in')
  expect(await app.signIn(p.email, PASSWORD)).toBeNull()
  expect((await app.screen()).screen).not.toBe('sign-in')
})
