import { test, expect } from '../fixed'
import { newPractitioner } from './given'

test('T013 AC1 Four sub-sections', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await bo.openPractitioner(p.email, 'General')
  const general = await bo.practitionerGeneral()
  expect(general.subSections).toEqual(['Sign-in credentials', 'Administrative information', 'Contact information', 'Billing information'])
  expect(general.flagged).toEqual([])
  expect((await bo.practitionerSidebar()).itemsWithDot).not.toContain('General')
  await bo.editPractitionerGeneral({ firstName: '' })
  expect((await bo.practitionerGeneral()).flagged).toEqual(['Practice first name'])
  expect((await bo.practitionerSidebar()).itemsWithDot).toContain('General')
})

test('T013 AC2 Filling a mandatory field clears the indicator', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await bo.openPractitioner(p.email, 'General')
  await bo.editPractitionerGeneral({ firstName: '' })
  expect((await bo.practitionerGeneral()).flagged).toContain('Practice first name')
  await bo.editPractitionerGeneral({ firstName: 'Janet' })
  expect(await bo.savePractitionerGeneral()).toBeNull()
  expect((await bo.practitionerGeneral()).flagged).toEqual([])
  expect((await bo.practitionerSidebar()).itemsWithDot).not.toContain('General')
})

test('T013 AC3 Optional fields may stay empty', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await bo.openPractitioner(p.email, 'General')
  const general = await bo.practitionerGeneral()
  expect(general.values.nationalIdentifier).toBe('')
  expect(general.values.secureMessagingEmail).toBe('')
  expect(general.values.billingNumber).toBe('')
  expect(general.flagged).toEqual([])
  expect((await bo.practitionerSidebar()).itemsWithDot).not.toContain('General')
})

test('T013 AC4 Cannot empty a mandatory field', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await bo.openPractitioner(p.email, 'General')
  await bo.editPractitionerGeneral({ lastName: '' })
  expect(await bo.savePractitionerGeneral()).toBeTruthy()
  expect((await bo.practitionerGeneral()).errors.length).toBeGreaterThan(0)
  await bo.reload()
  expect((await bo.practitionerGeneral()).values.lastName).toBe(p.lastName)
})

test('T013 AC5 Save disabled without change', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await bo.openPractitioner(p.email, 'General')
  expect((await bo.practitionerGeneral()).canSave).toBe(false)
  await bo.editPractitionerGeneral({ billingNumber: '100000001' })
  expect((await bo.practitionerGeneral()).canSave).toBe(true)
})

test('T013 AC6 Unsaved-changes warning', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await newPractitioner(dsl, 'Benali', 'Karim')
  for (const means of ['another item', 'reload'] as const) {
    await bo.openPractitioner(p.email, 'General')
    await bo.editPractitionerGeneral({ billingNumber: '100000001' })
    const prompt = await bo.leave(means)
    expect(prompt.prompted).toBe(true)
    if (means === 'another item') expect(prompt.choices).toEqual(expect.arrayContaining(['Discard changes', 'Stay on the page']))
    await bo.answerLeavePrompt('stay')
    expect((await bo.location()).practitioner).toBe(p.email)
    expect((await bo.practitionerGeneral()).values.billingNumber).toBe('100000001')
    await bo.leave(means)
    await bo.answerLeavePrompt('discard')
    if (means === 'another item') expect((await bo.location()).practitioner).not.toBe(p.email)
    await bo.openPractitioner(p.email, 'General')
    expect((await bo.practitionerGeneral()).values.billingNumber).toBe('')
  }
})

test('T013 AC7 Login email format on edit', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await bo.openPractitioner(p.email, 'General')
  await bo.editPractitionerGeneral({ loginEmail: 'jane.doe@example' })
  expect(await bo.savePractitionerGeneral()).toBeTruthy()
  await bo.reload()
  expect((await bo.practitionerGeneral()).values.loginEmail).toBe(p.email)
})

test('T013 AC8 Country defaults the phone prefix on edit', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await bo.openPractitioner(p.email, 'General')
  await bo.editPractitionerGeneral({ country: 'Germany' })
  await bo.editPractitionerGeneral({ country: 'France' })
  const general = await bo.practitionerGeneral()
  expect(general.values.phonePrefix).toBe('+33')
  expect(general.phonePlaceholder.trim().length).toBeGreaterThan(0)
  await bo.editPractitionerGeneral({ phonePrefix: '+32' })
  expect((await bo.practitionerGeneral()).values.phonePrefix).toBe('+32')
})

test('T013 AC9 Phone validation on edit', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await bo.openPractitioner(p.email, 'General')
  await bo.editPractitionerGeneral({ phonePrefix: '+33', phoneNumber: '06 39' })
  expect(await bo.savePractitionerGeneral()).toBeTruthy()
  await bo.reload()
  expect((await bo.practitionerGeneral()).values.phoneNumber).toBe('')
})

test('T013 AC10 National identifier on edit', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await bo.openPractitioner(p.email, 'General')
  await bo.editPractitionerGeneral({ country: 'France', nationalIdentifier: '123456' })
  expect(await bo.savePractitionerGeneral()).toBeTruthy()
  await bo.reload()
  expect((await bo.practitionerGeneral()).values.nationalIdentifier).toBe('')
  await bo.editPractitionerGeneral({ nationalIdentifier: '', billingNumber: '100000001' })
  expect(await bo.savePractitionerGeneral()).toBeNull()
})

test('T013 AC11 Login email stays unique', async ({ dsl }) => {
  const bo = dsl.backOffice
  const karim = await newPractitioner(dsl, 'Benali', 'Karim')
  const p = await newPractitioner(dsl)
  expect(karim.email).toMatch(/^karim\.benali/)
  await bo.openPractitioner(p.email, 'General')
  await bo.editPractitionerGeneral({ loginEmail: karim.email })
  expect(await bo.savePractitionerGeneral()).toBeTruthy()
  await bo.editPractitionerGeneral({ loginEmail: karim.email.replace('karim.benali', 'Karim.Benali').replace('example.org', 'Example.org') })
  expect(await bo.savePractitionerGeneral()).toBeTruthy()
  await bo.reload()
  expect((await bo.practitionerGeneral()).values.loginEmail).toBe(p.email)
})
