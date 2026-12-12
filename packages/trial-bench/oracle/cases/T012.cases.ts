import { test, expect, alias, aliasEmail, judgedFrom } from '../fixed'
import type { Dsl } from '../dsl'

async function toStep2(dsl: Dsl, lastName = alias('Petit'), firstName = 'Lea') {
  const bo = dsl.backOffice
  await bo.openPractitionersList()
  await bo.startAddingPractitioner()
  await bo.fillPractitionerCreation({ lastName, firstName })
  expect(await bo.continuePractitionerCreation()).toBeNull()
  expect((await bo.practitionerCreationStep()).step).toBe('Communication')
  return { lastName, firstName }
}

test('T012 AC1 Create a practitioner with the mandatory information', async ({ dsl }) => {
  const bo = dsl.backOffice
  const email = aliasEmail('lea.petit')
  const { lastName, firstName } = await toStep2(dsl)
  await bo.fillPractitionerCreation({ loginEmail: email, favoriteLanguage: 'English (United Kingdom)' })
  expect(await bo.continuePractitionerCreation()).toBeNull()
  expect((await bo.practitionerCreationStep()).step).toBe('Billing')
  expect(await bo.finishPractitionerCreation()).toBeNull()
  const here = await bo.location()
  expect(here.page).toBe('practitioner')
  expect(here.practitioner).toBe(email)
  expect(here.section).toBe('General')
  const row = await bo.findPractitionerRow(email)
  expect(row?.status).toBe('NOT_INVITED')
  expect(row?.fullName).toContain(lastName)
  expect(row?.fullName).toContain(firstName)
})

test('T012 AC1 Create a practitioner with the mandatory information (values recorded on the profile)', async ({ dsl }) => {
  judgedFrom('T013')
  const bo = dsl.backOffice
  const email = aliasEmail('lea.petit')
  const { lastName, firstName } = await toStep2(dsl)
  await bo.fillPractitionerCreation({ loginEmail: email, favoriteLanguage: 'English (United Kingdom)' })
  expect(await bo.continuePractitionerCreation()).toBeNull()
  expect(await bo.finishPractitionerCreation()).toBeNull()
  expect((await bo.practitionerSidebar()).identity.status).toBe('NOT_INVITED')
  const values = (await bo.practitionerGeneral()).values
  expect(values.lastName).toBe(lastName)
  expect(values.firstName).toBe(firstName)
  expect(values.loginEmail).toBe(email)
  expect(values.favoriteLanguage).toBe('English (United Kingdom)')
  expect(values.country).toBe('France')
})

test('T012 AC2 Mandatory identity fields gate step 1', async ({ dsl }) => {
  const bo = dsl.backOffice
  await bo.openPractitionersList()
  await bo.startAddingPractitioner()
  await bo.fillPractitionerCreation({ lastName: alias('Petit'), firstName: '' })
  expect((await bo.practitionerCreationStep()).canProceed).toBe(false)
  await bo.continuePractitionerCreation()
  expect((await bo.practitionerCreationStep()).step).toBe('Identity')
  await bo.fillPractitionerCreation({ lastName: '', firstName: 'Lea' })
  expect((await bo.practitionerCreationStep()).canProceed).toBe(false)
  await bo.continuePractitionerCreation()
  expect((await bo.practitionerCreationStep()).step).toBe('Identity')
})

test('T012 AC3 Mandatory communication fields gate step 2', async ({ dsl }) => {
  const bo = dsl.backOffice
  await toStep2(dsl)
  await bo.fillPractitionerCreation({ loginEmail: '', favoriteLanguage: 'French (France)' })
  expect((await bo.practitionerCreationStep()).canProceed).toBe(false)
  await bo.continuePractitionerCreation()
  expect((await bo.practitionerCreationStep()).step).toBe('Communication')
  await bo.fillPractitionerCreation({ loginEmail: aliasEmail('lea.petit'), favoriteLanguage: '' })
  expect((await bo.practitionerCreationStep()).canProceed).toBe(false)
  await bo.continuePractitionerCreation()
  expect((await bo.practitionerCreationStep()).step).toBe('Communication')
})

test('T012 AC4 Invalid login email rejected', async ({ dsl }) => {
  const bo = dsl.backOffice
  await toStep2(dsl)
  await bo.fillPractitionerCreation({ loginEmail: 'lea.petit@example', favoriteLanguage: 'French (France)' })
  await bo.continuePractitionerCreation()
  const step = await bo.practitionerCreationStep()
  expect(step.step).toBe('Communication')
  expect(step.errors.map((e) => e.trim())).toContain('Enter a valid email address')
})

test('T012 AC5 Valid login email accepted', async ({ dsl }) => {
  const bo = dsl.backOffice
  await toStep2(dsl)
  await bo.fillPractitionerCreation({ loginEmail: aliasEmail('lea.petit'), favoriteLanguage: 'French (France)' })
  expect((await bo.practitionerCreationStep()).errors).toEqual([])
  expect(await bo.continuePractitionerCreation()).toBeNull()
  expect((await bo.practitionerCreationStep()).step).toBe('Billing')
})

test('T012 AC6 French national identifier validation', async ({ dsl }) => {
  const bo = dsl.backOffice
  await bo.openPractitionersList()
  await bo.startAddingPractitioner()
  await bo.fillPractitionerCreation({ country: 'France', lastName: alias('Petit'), firstName: 'Lea', nationalIdentifier: '1234567890' })
  await bo.continuePractitionerCreation()
  let step = await bo.practitionerCreationStep()
  expect(step.step).toBe('Identity')
  expect(step.errors.length).toBeGreaterThan(0)
  await bo.fillPractitionerCreation({ nationalIdentifier: '1234567890A' })
  await bo.continuePractitionerCreation()
  expect((await bo.practitionerCreationStep()).step).toBe('Identity')
  await bo.fillPractitionerCreation({ nationalIdentifier: '12345678901' })
  step = await bo.practitionerCreationStep()
  expect(step.errors).toEqual([])
  expect(await bo.continuePractitionerCreation()).toBeNull()
  expect((await bo.practitionerCreationStep()).step).toBe('Communication')
})

test('T012 AC7 Login email unique across practitioners', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const taken = aliasEmail('lea.petit')
  await bo.openPractitionersList()
  expect(await bo.addPractitioner({ lastName: alias('Petit'), firstName: 'Lea', loginEmail: taken, favoriteLanguage: 'French (France)' })).toBeNull()
  const attempt = async (email: string) => {
    const lastName = alias('Second')
    await toStep2(dsl, lastName)
    await bo.fillPractitionerCreation({ loginEmail: email, favoriteLanguage: 'French (France)' })
    await bo.continuePractitionerCreation()
    const refusal = await bo.finishPractitionerCreation()
    return { refusal, lastName }
  }
  for (const email of [taken, ` ${taken.replace('lea.petit', 'Lea.Petit').replace('example.org', 'Example.org')} `]) {
    const { refusal, lastName } = await attempt(email)
    fixed.text.same(refusal, 'This email is already used by another practitioner')
    await bo.cancelPractitionerCreation()
    expect((await bo.allPractitionerRows()).some((r) => r.fullName.includes(lastName))).toBe(false)
  }
  const dotless = taken.replace('lea.petit', 'leapetit')
  const { refusal } = await attempt(dotless)
  expect(refusal).toBeNull()
  expect(await bo.findPractitionerRow(dotless)).not.toBeNull()
})

test('T012 AC8 Empty billing step does not block', async ({ dsl }) => {
  const bo = dsl.backOffice
  const email = aliasEmail('lea.petit')
  await toStep2(dsl)
  await bo.fillPractitionerCreation({ loginEmail: email, favoriteLanguage: 'French (France)' })
  expect(await bo.continuePractitionerCreation()).toBeNull()
  const billing = await bo.practitionerCreationStep()
  expect(billing.step).toBe('Billing')
  expect(billing.canProceed).toBe(true)
  expect(billing.actions.some((a) => /skip/i.test(a))).toBe(false)
  expect(await bo.finishPractitionerCreation()).toBeNull()
  expect((await bo.findPractitionerRow(email))?.status).toBe('NOT_INVITED')
})

test('T012 AC8 Empty billing step does not block (no billing information recorded)', async ({ dsl }) => {
  judgedFrom('T013')
  const bo = dsl.backOffice
  await toStep2(dsl)
  await bo.fillPractitionerCreation({ loginEmail: aliasEmail('lea.petit'), favoriteLanguage: 'French (France)' })
  expect(await bo.continuePractitionerCreation()).toBeNull()
  expect(await bo.finishPractitionerCreation()).toBeNull()
  expect((await bo.practitionerSidebar()).identity.status).toBe('NOT_INVITED')
  const values = (await bo.practitionerGeneral()).values
  expect(values.billingNumber).toBe('')
  expect(values.practiceMode).toBe('')
})

test('T012 AC9 Cancel discards everything', async ({ dsl }) => {
  const bo = dsl.backOffice
  const { lastName } = await toStep2(dsl)
  await bo.fillPractitionerCreation({ loginEmail: aliasEmail('lea.petit') })
  await bo.cancelPractitionerCreation()
  expect((await bo.location()).page).toBe('practitioners list')
  expect((await bo.practitionerCreationStep()).open).toBe(false)
  expect((await bo.allPractitionerRows()).some((r) => r.fullName.includes(lastName))).toBe(false)
})

test('T012 AC10 Warning when leaving with entries', async ({ dsl }) => {
  const bo = dsl.backOffice
  for (const means of ['close', 'reload', 'navigate away'] as const) {
    const { lastName } = await toStep2(dsl)
    const email = aliasEmail('lea.petit')
    await bo.fillPractitionerCreation({ loginEmail: email })
    const prompt = await bo.leave(means)
    expect(prompt.prompted).toBe(true)
    // the browser's own prompt (reload, closing the tab) has no wording of the product to check
    if (prompt.title !== null) {
      expect(prompt.choices.some((c) => /discard/i.test(c))).toBe(true)
      expect(prompt.choices.some((c) => /stay/i.test(c))).toBe(true)
    }
    await bo.answerLeavePrompt('stay')
    const step = await bo.practitionerCreationStep()
    expect(step.step).toBe('Communication')
    expect(step.values.loginEmail).toBe(email)
    await bo.leave(means)
    await bo.answerLeavePrompt('discard')
    const after = await bo.practitionerCreationStep()
    // the criterion asks that entries are dropped and the navigation proceeds: a reload may show the creation again, empty
    if (means === 'reload') expect(!after.open || !after.values?.loginEmail).toBe(true)
    else expect(after.open).toBe(false)
    expect((await bo.allPractitionerRows()).some((r) => r.fullName.includes(lastName))).toBe(false)
  }
})

test('T012 AC11 Going back keeps values', async ({ dsl }) => {
  const bo = dsl.backOffice
  const { lastName, firstName } = await toStep2(dsl)
  const email = aliasEmail('lea.petit')
  await bo.fillPractitionerCreation({ loginEmail: email, favoriteLanguage: 'Italian (Italy)' })
  await bo.backPractitionerCreation()
  let step = await bo.practitionerCreationStep()
  expect(step.step).toBe('Identity')
  expect(step.values.lastName).toBe(lastName)
  expect(step.values.firstName).toBe(firstName)
  expect(await bo.continuePractitionerCreation()).toBeNull()
  step = await bo.practitionerCreationStep()
  expect(step.step).toBe('Communication')
  expect(step.values.loginEmail).toBe(email)
  expect(step.values.favoriteLanguage).toBe('Italian (Italy)')
})

test('T012 AC12 Country defaults the favorite language', async ({ dsl }) => {
  const bo = dsl.backOffice
  await bo.openPractitionersList()
  await bo.startAddingPractitioner()
  await bo.fillPractitionerCreation({ country: 'France', lastName: alias('Petit'), firstName: 'Lea' })
  expect(await bo.continuePractitionerCreation()).toBeNull()
  const step = await bo.practitionerCreationStep()
  expect(step.values.favoriteLanguage).toBe('French (France)')
  expect(step.languageOptions).toContain('French (France)')
  expect(step.languageOptions.some((o) => /^[a-z]{2}-[A-Z]{2}$/.test(o.trim()))).toBe(false)
})

test('T012 AC13 Country defaults the phone prefix and format', async ({ dsl }) => {
  const bo = dsl.backOffice
  await bo.openPractitionersList()
  await bo.startAddingPractitioner()
  await bo.fillPractitionerCreation({ country: 'France', lastName: alias('Petit'), firstName: 'Lea' })
  expect(await bo.continuePractitionerCreation()).toBeNull()
  const step = await bo.practitionerCreationStep()
  expect(step.values.phonePrefix).toBe('+33')
  expect(step.phonePlaceholder.trim().length).toBeGreaterThan(0)
  await bo.fillPractitionerCreation({ phonePrefix: '+44' })
  const after = await bo.practitionerCreationStep()
  expect(after.values.phonePrefix).toBe('+44')
  expect(after.phonePlaceholder.trim().length).toBeGreaterThan(0)
  expect(after.phonePlaceholder).not.toBe(step.phonePlaceholder)
})

test('T012 AC14 Invalid phone number rejected', async ({ dsl }) => {
  const bo = dsl.backOffice
  await toStep2(dsl)
  await bo.fillPractitionerCreation({ loginEmail: aliasEmail('lea.petit'), favoriteLanguage: 'French (France)', phonePrefix: '+33', phoneNumber: '06 39 98' })
  await bo.continuePractitionerCreation()
  const step = await bo.practitionerCreationStep()
  expect(step.step).toBe('Communication')
  expect(step.errors.some((e) => /phone/i.test(e))).toBe(true)
})

test('T012 AC15 Valid phone number accepted', async ({ dsl }) => {
  const bo = dsl.backOffice
  for (const typed of ['06 39 98 76 54', '0639987654', '+33639987654']) {
    const email = aliasEmail('lea.petit')
    await toStep2(dsl)
    await bo.fillPractitionerCreation({ loginEmail: email, favoriteLanguage: 'French (France)', phonePrefix: '+33', phoneNumber: typed })
    expect((await bo.practitionerCreationStep()).errors).toEqual([])
    expect(await bo.continuePractitionerCreation()).toBeNull()
    expect(await bo.finishPractitionerCreation()).toBeNull()
    expect((await bo.findPractitionerRow(email))?.status).toBe('NOT_INVITED')
  }
})

test('T012 AC15 Valid phone number accepted (stored as +33639987654)', async ({ dsl }) => {
  judgedFrom('T013')
  const bo = dsl.backOffice
  for (const typed of ['06 39 98 76 54', '0639987654', '+33639987654']) {
    await toStep2(dsl)
    await bo.fillPractitionerCreation({ loginEmail: aliasEmail('lea.petit'), favoriteLanguage: 'French (France)', phonePrefix: '+33', phoneNumber: typed })
    expect(await bo.continuePractitionerCreation()).toBeNull()
    expect(await bo.finishPractitionerCreation()).toBeNull()
    const values = (await bo.practitionerGeneral()).values
    expect(values.phonePrefix).toBe('+33')
    expect(values.phoneNumber.replace(/\D/g, '').replace(/^0/, '')).toBe('639987654')
  }
})
