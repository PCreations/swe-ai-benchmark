import { test, expect, aliasEmail, judgedFrom } from '../fixed'
import { activePractitioner, lastLinkTo, PASSWORD, readyPractitioner } from './given'

test('T020 AC1 Set my password in one step', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const app = dsl.practitioner
  const p = await readyPractitioner(dsl)
  await bo.invitePractitioner(p.email)
  await app.followLink(await lastLinkTo(fixed, p.email))
  expect(['activation welcome', 'set password']).toContain((await app.screen()).screen)
  if ((await app.screen()).screen === 'activation welcome') await app.continueActivation()
  expect((await app.screen()).screen).toBe('set password')
  await app.typePassword(PASSWORD, PASSWORD)
  expect(await app.submitPassword()).toBeNull()
  expect(['sign-in', 'activation welcome', 'set password', 'link no longer valid']).not.toContain((await app.screen()).screen)
})

test('T020 AC1 Set my password in one step (persisted, consent gate takes over)', async ({ dsl, fixed }) => {
  judgedFrom('T025')
  const p = await readyPractitioner(dsl)
  await dsl.backOffice.invitePractitioner(p.email)
  expect(await dsl.practitioner.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
  expect((await dsl.practitioner.screen()).screen).toBe('consent gate')
  expect(await dsl.device('other').practitioner.signIn(p.email, PASSWORD)).toBeNull()
})

test('T020 AC2 Unmet rules block submission', async ({ dsl, fixed }) => {
  const app = dsl.practitioner
  const p = await readyPractitioner(dsl)
  await dsl.backOffice.invitePractitioner(p.email)
  await app.followLink(await lastLinkTo(fixed, p.email))
  if ((await app.screen()).screen === 'activation welcome') await app.continueActivation()
  const weak: [string, number][] = [
    ['Sh0rt!pw', 1],
    ['abcdefghijkl', 3],
    ['ABCDEFGHIJK1!', 1],
    ['Abcdefghijk!', 1],
    ['Abcdefghijk1', 1],
  ]
  for (const [password, unmet] of weak) {
    await app.typePassword(password, password)
    const form = await app.passwordForm()
    expect(form.rules).toHaveLength(5)
    expect(form.rules.filter((r) => !r.met)).toHaveLength(unmet)
    expect(form.canSubmit).toBe(false)
  }
  await app.typePassword(PASSWORD, PASSWORD)
  const form = await app.passwordForm()
  expect(form.rules.every((r) => r.met)).toBe(true)
  expect(form.canSubmit).toBe(true)
})

test('T020 AC3 Expired or used link', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  await fixed.clock.set('2026-04-01T09:00:00Z')
  const expired = await readyPractitioner(dsl)
  await bo.invitePractitioner(expired.email)
  const oldLink = await lastLinkTo(fixed, expired.email)
  await fixed.clock.advance(10 * 24 * 60 + 1)
  const app = dsl.device('expired').practitioner
  await app.followLink(oldLink)
  let screen = await app.screen()
  expect(screen.screen).toBe('link no longer valid')
  expect(screen.message ?? '').toMatch(/administrator/i)
  await bo.openPractitioner(expired.email, 'General')
  expect((await bo.practitionerSidebar()).identity.status).toBe('INVITATION_PENDING')
  await bo.triggerInvitation('invite card')
  expect(await app.activateAccount(await lastLinkTo(fixed, expired.email), PASSWORD)).toBeNull()

  const used = await activePractitioner(dsl, fixed, { acceptConsent: false })
  const usedLink = await lastLinkTo(fixed, used.email)
  const again = dsl.device('used').practitioner
  await again.followLink(usedLink)
  screen = await again.screen()
  expect(screen.screen).toBe('link no longer valid')
  expect(screen.message ?? '').toMatch(/administrator/i)
})

test('T020 AC4 Login email change reaches the account', async ({ dsl, fixed }) => {
  judgedFrom('T021')
  const bo = dsl.backOffice
  const p = await activePractitioner(dsl, fixed)
  const newEmail = aliasEmail('jane.doe.new')
  await bo.openPractitioner(p.email, 'General')
  await bo.editPractitionerGeneral({ loginEmail: newEmail })
  expect(await bo.savePractitionerGeneral()).toBeNull()
  await bo.reload()
  expect((await bo.practitionerGeneral()).values.loginEmail).toBe(newEmail)
  expect(await dsl.device('new').practitioner.signIn(newEmail, PASSWORD)).toBeNull()
  expect(await dsl.device('old').practitioner.signIn(p.email, PASSWORD)).toBeTruthy()
})
