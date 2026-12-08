import { test, expect } from '../fixed'
import { activeOrganization, draftOrganization } from './given'

test('T003 AC1 Activate when all required fields are filled', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'General')
  const confirmation = await bo.triggerOrganizationLifecycle('activate')
  expect(confirmation).not.toBeNull()
  expect(confirmation!.text.trim().length).toBeGreaterThan(0)
  expect(await bo.confirm()).toBeNull()
  // not observable: the acting user and timestamp of the transition are shown nowhere
  expect(await bo.organizationStatus()).toBe('ACTIVE')
  expect((await bo.organizationLifecycle()).some((a) => a.action === 'activate')).toBe(false)
})

test('T003 AC2 Activate an organization with no structure', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'General')
  expect((await bo.organizationLifecycle()).find((a) => a.action === 'activate')?.enabled).toBe(true)
  expect(await bo.triggerOrganizationLifecycle('activate')).not.toBeNull()
  expect(await bo.confirm()).toBeNull()
  expect(await bo.organizationStatus()).toBe('ACTIVE')
})

test('T003 AC3 Activation blocked while a required field is missing', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'General')
  await bo.editOrganizationGeneral({ name: '' })
  const activate = (await bo.organizationLifecycle()).find((a) => a.action === 'activate')
  expect(activate?.enabled).toBe(false)
  const general = await bo.organizationGeneral()
  expect(general.generalTabFlagged).toBe(true)
  expect(general.flagged).toEqual(['Name'])
  expect(activate?.explanation ?? '').toMatch(/name/i)
})

test('T003 AC4 Activate saves pending changes atomically', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'General')
  await bo.editOrganizationGeneral({ timezone: 'Europe/London', establishmentType: 'CLCC' })
  const activate = (await bo.organizationLifecycle()).find((a) => a.action === 'activate')
  expect(activate?.label).toBe('Save & Activate')
  expect(await bo.triggerOrganizationLifecycle('activate')).not.toBeNull()
  expect(await bo.confirm()).toBeNull()
  expect(await bo.organizationStatus()).toBe('ACTIVE')
  expect((await bo.leave('another section')).prompted).toBe(false)
  await bo.openOrganization(org, 'General')
  const general = await bo.organizationGeneral()
  expect(general.values.timezone).toBe('Europe/London')
  expect(general.values.establishmentType).toBe('CLCC')
})

test('T003 AC5 Cannot revert ACTIVE to DRAFT', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  await bo.openOrganization(org, 'General')
  const actions = await bo.organizationLifecycle()
  expect(actions.some((a) => a.action === 'activate' || /draft/i.test(a.label))).toBe(false)
  expect(await bo.requestOrganizationStatus(org, 'DRAFT')).toBeTruthy()
  await bo.openOrganization(org, 'General')
  expect(await bo.organizationStatus()).toBe('ACTIVE')
})
