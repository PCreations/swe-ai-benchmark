import { test, expect, judgedFrom } from '../fixed'
import { activatedPatient, NEW_PASSWORD, PASSWORD } from './given'

const BREAKING: string[] = ['Sh0rt!pw', 'abcdefghijk1!', 'ABCDEFGHIJK1!', 'Abcdefghijk!', 'Abcdefghijk1']

test('T054 AC1 Set a compliant password', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed, { setPassword: false })
  expect((await jane.app.screen()).screen).toBe('set password')
  expect(await jane.app.setPassword(PASSWORD, PASSWORD)).toBeNull()
  expect(['set password', 'sign-in', 'link no longer valid']).not.toContain((await jane.app.screen()).screen)
})

test('T054 AC1 Set a compliant password (she continues to the consent step)', async ({ dsl, fixed }) => {
  judgedFrom('T056')
  const jane = await activatedPatient(dsl, fixed)
  expect((await jane.app.screen()).screen).toBe('consent gate')
})

test('T054 AC1 Set a compliant password (the password is recorded)', async ({ dsl, fixed }) => {
  judgedFrom('T057')
  const jane = await activatedPatient(dsl, fixed)
  expect(await dsl.device('later').patient.signIn(jane.email, PASSWORD)).toBeNull()
})

test('T054 AC2 A non-compliant password is refused', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed, { setPassword: false })
  const attempts: [string, string][] = [...BREAKING.map((p): [string, string] => [p, p]), [PASSWORD, NEW_PASSWORD]]
  for (const [password, confirmation] of attempts) {
    const refusal = await jane.app.setPassword(password, confirmation)
    expect(refusal, `"${password}" / "${confirmation}" is refused and she is told why`).toBeTruthy()
    expect((await jane.app.screen()).screen, `"${password}" / "${confirmation}": still on the password step`).toBe('set password')
  }
  await jane.app.tryToGetPast()
  expect((await jane.app.screen()).screen, 'no way further without a compliant password').toBe('set password')
  expect(await jane.app.setPassword(PASSWORD, PASSWORD)).toBeNull()
})

test('T054 AC3 The password step cannot be bypassed', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed, { setPassword: false })
  await jane.app.tryToGetPast()
  expect((await jane.app.screen()).screen).toBe('set password')
  await jane.app.openApp()
  expect((await jane.app.screen()).screen, 'opening the app brings her back to the password step').toBe('set password')
})

test('T054 AC4 A patient who abandoned the step gets no session from the link again', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed, { setPassword: false })
  const later = dsl.device('later').patient
  await later.followLink(jane.link)
  expect((await later.screen()).screen).toBe('link no longer valid')
})

test('T054 AC5 A patient who set a password is not asked again', async ({ dsl, fixed }) => {
  judgedFrom('T057')
  const jane = await activatedPatient(dsl, fixed)
  const later = dsl.device('later').patient
  expect(await later.signIn(jane.email, PASSWORD)).toBeNull()
  expect((await later.screen()).screen).not.toBe('set password')
})
