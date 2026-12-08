import { test, expect, aliasEmail } from '../fixed'
import { activePractitioner, lastLinkTo, NEW_PASSWORD, PASSWORD } from './given'

test('T022 AC1 Registered e-mail receives a one-time link', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-05-04T08:00:00Z')
  const p = await activePractitioner(dsl, fixed, { on: dsl.device('activation').practitioner })
  const before = (await fixed.outbox.to(p.email)).length
  const confirmation = await dsl.practitioner.requestPasswordReset(p.email)
  expect(confirmation).toBeTruthy()
  const unknownConfirmation = await dsl.device('unknown').practitioner.requestPasswordReset(aliasEmail('nobody'))
  expect(unknownConfirmation).toBe(confirmation)
  expect((await fixed.outbox.to(p.email)).length).toBe(before + 1)
  const link = await lastLinkTo(fixed, p.email)

  const late = dsl.device('late').practitioner
  await fixed.clock.advance(11)
  await late.followLink(link)
  expect((await late.screen()).screen).toBe('link no longer valid')

  await dsl.device('fresh').practitioner.requestPasswordReset(p.email)
  const fresh = await lastLinkTo(fixed, p.email)
  await fixed.clock.advance(9)
  const within = dsl.device('within').practitioner
  await within.followLink(fresh)
  expect((await within.screen()).screen).toBe('reset password')
  expect(await within.setNewPassword(NEW_PASSWORD, { signOutOtherDevices: false })).toBeNull()
  const reuse = dsl.device('reuse').practitioner
  await reuse.followLink(fresh)
  expect((await reuse.screen()).screen).toBe('link no longer valid')
})

test('T022 AC2 Unknown e-mail is silent', async ({ dsl, fixed }) => {
  const p = await activePractitioner(dsl, fixed, { on: dsl.device('activation').practitioner })
  const registered = await dsl.device('registered').practitioner.requestPasswordReset(p.email)
  const nobody = aliasEmail('nobody')
  const unknown = await dsl.practitioner.requestPasswordReset(nobody)
  expect(await fixed.outbox.to(nobody)).toEqual([])
  expect(unknown).toBe(registered)
  expect((await dsl.practitioner.screen()).screen).toBe('reset requested')
  // not observable: the ticket states no tolerance for "response time consistent with the registered case"
})

test('T022 AC3 New password, other devices signed out', async ({ dsl, fixed }) => {
  const p = await activePractitioner(dsl, fixed, { on: dsl.device('b').practitioner })
  const b = dsl.device('b').practitioner
  const c = dsl.device('c').practitioner
  expect(await c.signIn(p.email, PASSWORD)).toBeNull()
  const a = dsl.practitioner
  await a.requestPasswordReset(p.email)
  await a.followLink(await lastLinkTo(fixed, p.email))
  expect(await a.setNewPassword(NEW_PASSWORD, { signOutOtherDevices: true })).toBeNull()
  await fixed.clock.advance(15)
  for (const other of [b, c]) {
    await other.useApp()
    expect((await other.screen()).screen).toBe('sign-in')
  }
  expect(await dsl.device('d').practitioner.signIn(p.email, NEW_PASSWORD)).toBeNull()
  expect(await dsl.device('e').practitioner.signIn(p.email, PASSWORD)).toBeTruthy()
})

test('T022 AC4 New password, other devices kept', async ({ dsl, fixed }) => {
  const p = await activePractitioner(dsl, fixed, { on: dsl.device('b').practitioner })
  const b = dsl.device('b').practitioner
  const c = dsl.device('c').practitioner
  expect(await c.signIn(p.email, PASSWORD)).toBeNull()
  const a = dsl.practitioner
  await a.requestPasswordReset(p.email)
  await a.followLink(await lastLinkTo(fixed, p.email))
  expect(await a.setNewPassword(NEW_PASSWORD, { signOutOtherDevices: false })).toBeNull()
  await fixed.clock.advance(15)
  for (const other of [b, c]) {
    await other.useApp()
    expect((await other.screen()).screen).toBe('patients view')
  }
  expect(await dsl.device('d').practitioner.signIn(p.email, NEW_PASSWORD)).toBeNull()
})

test('T022 AC5 Expired or used link', async ({ dsl, fixed }) => {
  const p = await activePractitioner(dsl, fixed, { on: dsl.device('activation').practitioner })
  await dsl.practitioner.requestPasswordReset(p.email)
  const expired = await lastLinkTo(fixed, p.email)
  await fixed.clock.advance(11)
  const late = dsl.device('late').practitioner
  await late.followLink(expired)
  const screen = await late.screen()
  expect(screen.screen).toBe('link no longer valid')
  expect(screen.actions.some((a) => /reset|request|forgot/i.test(a))).toBe(true)
  expect(await dsl.device('old-pw').practitioner.signIn(p.email, PASSWORD)).toBeNull()

  await dsl.practitioner.requestPasswordReset(p.email)
  const used = await lastLinkTo(fixed, p.email)
  const first = dsl.device('first').practitioner
  await first.followLink(used)
  expect(await first.setNewPassword(NEW_PASSWORD, { signOutOtherDevices: false })).toBeNull()
  const second = dsl.device('second').practitioner
  await second.followLink(used)
  const again = await second.screen()
  expect(again.screen).toBe('link no longer valid')
  expect(again.actions.some((a) => /reset|request|forgot/i.test(a))).toBe(true)
  expect(await dsl.device('new-pw').practitioner.signIn(p.email, NEW_PASSWORD)).toBeNull()
})
