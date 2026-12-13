import { test, expect, judgedFrom } from '../fixed'
import { activatedPatient, lastLinkTo, NEW_PASSWORD, PASSWORD } from './given'

test('T056 AC1 Accept the consent documents', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed)
  expect((await jane.app.screen()).screen).toBe('consent gate')
  const gate = await jane.app.consentGate()
  expect(gate?.documents.join(' '), 'the terms of service are presented').toMatch(/terms of service/i)
  expect(gate?.documents.join(' '), 'the privacy policy is presented').toMatch(/privacy policy/i)
  await jane.app.giveConsent()
  expect((await jane.app.consentGate())?.completeEnabled, 'completing activation is offered once accepted').toBe(true)
  await jane.app.completeActivation()
  expect((await jane.app.screen()).screen).toBe('space')
  expect((await jane.app.requestConsentState('en-GB'))?.status, 'the consent is recorded').toBe('ACCEPTED')
  // not observable: the moment and the identifier on the record - the consent history is exposed to no client
})

test('T056 AC2 Cannot proceed without accepting', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed)
  const gate = await jane.app.consentGate()
  expect(gate, 'the consent screen is shown').not.toBeNull()
  expect(gate!.acceptanceGiven).toBe(false)
  fixed.text.same(gate!.completeLabel, 'Complete activation')
  expect(gate!.completeEnabled).toBe(false)
  await jane.app.completeActivation()
  expect((await jane.app.screen()).screen).toBe('consent gate')
  await jane.app.tryToGetPast()
  expect((await jane.app.screen()).screen, 'the final step cannot be reached').toBe('consent gate')
  expect((await jane.app.requestConsentState('en-GB'))?.status).toBe('PENDING')
})

test('T056 AC3 Open and read each document', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed)
  const before = await jane.app.consentGate()
  for (const [document, name] of [['terms of service', /terms/i], ['privacy policy', /privacy/i]] as const) {
    const read = await jane.app.readConsentDocument(document)
    expect(`${read.title} ${read.text}`, `the ${document} is shown`).toMatch(name)
    expect(read.text.trim().length, `the ${document} shows its content`).toBeGreaterThan(0)
    expect((await jane.app.screen()).screen, `back on the consent screen after reading the ${document}`).toBe('consent gate')
    expect(await jane.app.consentGate(), `the consent screen kept its state after the ${document}`).toEqual(before)
  }
  await jane.app.acceptConsent()
  expect((await jane.app.screen()).screen, 'she can accept after reading').toBe('space')
  // not observable: that the whole document is shown - its full text is held outside the product
})

test('T056 AC4 The consent is presented again on any session opened while it is pending', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed)
  expect((await jane.app.screen()).screen).toBe('consent gate')
  await jane.app.tryToGetPast()
  expect((await jane.app.screen()).screen).toBe('consent gate')
  await jane.app.openApp()
  expect((await jane.app.screen()).screen, 'opening the app presents the documents first').toBe('consent gate')
  await jane.app.acceptConsent()
  expect((await jane.app.screen()).screen).toBe('space')
  // not observable: that the new record sits alongside the previous one - the consent history is exposed to no client
})

test('T056 AC4 The consent is presented again on any session opened while it is pending (after a sign-in)', async ({ dsl, fixed }) => {
  judgedFrom('T057')
  const jane = await activatedPatient(dsl, fixed)
  expect((await jane.app.screen()).screen, 'precondition: she leaves the consent screen without accepting').toBe('consent gate')
  const later = dsl.device('later').patient
  expect(await later.signIn(jane.email, PASSWORD)).toBeNull()
  expect((await later.screen()).screen).toBe('consent gate')
  await later.tryToGetPast()
  expect((await later.screen()).screen).toBe('consent gate')
  await later.acceptConsent()
  expect((await later.screen()).screen).toBe('space')
})

test('T056 AC4 The consent is presented again on any session opened while it is pending (after a password reset)', async ({ dsl, fixed }) => {
  judgedFrom('T058')
  const jane = await activatedPatient(dsl, fixed)
  const reset = dsl.device('reset').patient
  await reset.requestPasswordReset(jane.email)
  await reset.followLink(await lastLinkTo(fixed, jane.email))
  expect(await reset.setNewPassword(NEW_PASSWORD, NEW_PASSWORD)).toBeNull()
  const after = dsl.device('after reset').patient
  expect(await after.signIn(jane.email, NEW_PASSWORD)).toBeNull()
  expect((await after.screen()).screen).toBe('consent gate')
  await after.tryToGetPast()
  expect((await after.screen()).screen).toBe('consent gate')
})

test('T056 AC5 A patient whose consent is accepted is not asked again', async ({ dsl, fixed }) => {
  judgedFrom('T057')
  const jane = await activatedPatient(dsl, fixed, { acceptConsent: true })
  const later = dsl.device('later').patient
  expect(await later.signIn(jane.email, PASSWORD)).toBeNull()
  expect((await later.screen()).screen).toBe('space')
})
