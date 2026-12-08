import { test, expect, alias } from '../fixed'

test('T001 AC1 Create an organization with a valid unique name', async ({ dsl }) => {
  const bo = dsl.backOffice
  const name = alias('Northfield Hospital')
  await bo.openOrganizationsList()
  await bo.startAddingOrganization()
  const dialog = await bo.organizationCreationDialog()
  expect(dialog.open).toBe(true)
  expect(dialog.fields).toHaveLength(1)
  expect(dialog.fields[0].required).toBe(true)
  await bo.enterOrganizationName(name)
  expect(await bo.confirmOrganizationCreation()).toBeNull()
  // not observable: the creating user and timestamp are persisted but shown nowhere
  const here = await bo.location()
  expect(here.page).toBe('organization')
  expect(here.organization).toBe(name)
  expect(here.section).toBe('General')
  expect(await bo.organizationStatus()).toBe('DRAFT')
  expect((await bo.findOrganizationRow(name))?.status).toBe('DRAFT')
})

test('T001 AC2 Prevent creation when the name is empty', async ({ dsl }) => {
  const bo = dsl.backOffice
  await bo.openOrganizationsList()
  await bo.startAddingOrganization()
  await bo.enterOrganizationName('')
  expect((await bo.organizationCreationDialog()).canConfirm).toBe(false)
  await bo.confirmOrganizationCreation()
  expect((await bo.organizationCreationDialog()).open).toBe(true)
  expect((await bo.location()).page).toBe('organizations list')
})

test('T001 AC3 Prevent creation with a name already used', async ({ dsl }) => {
  const bo = dsl.backOffice
  const name = alias('Northfield Hospital')
  await bo.openOrganizationsList()
  expect(await bo.addOrganization(name)).toBeNull()
  await bo.openOrganizationsList()
  await bo.startAddingOrganization()
  await bo.enterOrganizationName(name.toLowerCase().replace(' ', '  '))
  expect(await bo.confirmOrganizationCreation()).toBeTruthy()
  const dialog = await bo.organizationCreationDialog()
  expect(dialog.open).toBe(true)
  expect(dialog.message).toBeTruthy()
  await bo.confirmOrganizationCreation()
  expect((await bo.organizationCreationDialog()).open).toBe(true)
  const rows = (await bo.allOrganizationRows()).filter((r) => r.name.toLowerCase().replace(/\s+/g, ' ') === name.toLowerCase())
  expect(rows).toHaveLength(1)
  const other = alias('Northfield Annex')
  await bo.openOrganizationsList()
  await bo.startAddingOrganization()
  await bo.enterOrganizationName(name.toLowerCase())
  await bo.confirmOrganizationCreation()
  await bo.enterOrganizationName(other)
  expect(await bo.confirmOrganizationCreation()).toBeNull()
  expect(await bo.findOrganizationRow(other)).not.toBeNull()
})

test('T001 AC4 Cancel the creation', async ({ dsl }) => {
  const bo = dsl.backOffice
  for (const how of ['cancel', 'close'] as const) {
    const name = alias('Cancelled Clinic')
    await bo.openOrganizationsList()
    await bo.startAddingOrganization()
    await bo.enterOrganizationName(name)
    await bo.cancelOrganizationCreation(how)
    expect((await bo.organizationCreationDialog()).open).toBe(false)
    expect(await bo.findOrganizationRow(name)).toBeNull()
  }
})
