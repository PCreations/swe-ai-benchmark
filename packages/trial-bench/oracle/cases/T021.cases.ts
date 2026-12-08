import { test, expect, aliasEmail, judgedFrom } from '../fixed'
import { activePractitioner, APP_SCREENS, PASSWORD } from './given'

test('T021 AC1 Sign in with email and password', async ({ dsl, fixed }) => {
  const p = await activePractitioner(dsl, fixed, { on: dsl.device('activation').practitioner })
  const app = dsl.device('signin').practitioner
  expect(await app.signIn(p.email, PASSWORD)).toBeNull()
  expect((await app.screen()).screen).not.toBe('sign-in')
})

test('T021 AC1 Sign in with email and password (consent gate while pending, the app otherwise)', async ({ dsl, fixed }) => {
  judgedFrom('T025')
  const pending = await activePractitioner(dsl, fixed, { acceptConsent: false, on: dsl.device('activation-1').practitioner })
  const first = dsl.device('signin-1').practitioner
  expect(await first.signIn(pending.email, PASSWORD)).toBeNull()
  expect((await first.screen()).screen).toBe('consent gate')

  const accepted = await activePractitioner(dsl, fixed, { acceptConsent: true, on: dsl.device('activation-2').practitioner })
  const second = dsl.device('signin-2').practitioner
  expect(await second.signIn(accepted.email, PASSWORD)).toBeNull()
  expect(APP_SCREENS).toContain((await second.screen()).screen)
})

test('T021 AC1 Sign in with email and password (the Patients view)', async ({ dsl, fixed }) => {
  judgedFrom('T043')
  const accepted = await activePractitioner(dsl, fixed, { acceptConsent: true, on: dsl.device('activation').practitioner })
  const app = dsl.device('signin').practitioner
  expect(await app.signIn(accepted.email, PASSWORD)).toBeNull()
  expect((await app.screen()).screen).toBe('patients view')
})

test('T021 AC2 Invalid credentials', async ({ dsl, fixed }) => {
  const p = await activePractitioner(dsl, fixed, { on: dsl.device('activation').practitioner })
  const unknown = dsl.device('unknown').practitioner
  const wrong = dsl.device('wrong').practitioner
  const unknownRefusal = await unknown.signIn(aliasEmail('nobody'), PASSWORD)
  const wrongRefusal = await wrong.signIn(p.email, 'Wr0ng!Password#9')
  expect(unknownRefusal).toBeTruthy()
  expect(wrongRefusal).toBeTruthy()
  expect(unknownRefusal).toBe(wrongRefusal)
  expect((await unknown.screen()).screen).toBe('sign-in')
  expect((await wrong.screen()).screen).toBe('sign-in')
})

test('T021 AC3 Disabled account refused', async ({ dsl, fixed }) => {
  for (const action of ['suspend', 'archive'] as const) {
    const p = await activePractitioner(dsl, fixed, { on: dsl.device(`activation-${action}`).practitioner })
    await dsl.backOffice.changePractitionerLifecycle(p.email, action)
    const app = dsl.device(`signin-${action}`).practitioner
    const refusal = await app.signIn(p.email, PASSWORD)
    expect(refusal ?? '').toMatch(/disabled/i)
    expect(refusal ?? '').toMatch(/administrator/i)
    expect(['patients view', 'consent gate']).not.toContain((await app.screen()).screen)
  }
})
