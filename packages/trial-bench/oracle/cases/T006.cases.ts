import { test, expect, alias, retiredBy } from '../fixed'
import { draftOrganization, draftStructure } from './given'

test('T006 AC1 Add a structure with a unique name', async ({ dsl, fixed }) => {
  retiredBy('T039')
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const name = alias('Day hospital')
  await bo.openOrganization(org)
  await bo.startAddingStructure()
  const dialog = await bo.structureCreationDialog()
  expect(dialog.fields).toEqual([{ label: 'Structure name', required: true }])
  await bo.enterStructureName(name)
  expect(await bo.confirmStructureCreation()).toBeNull()
  // not observable: the creating user and timestamp are shown nowhere
  fixed.text.same(await bo.notice(), 'Structure created')
  const here = await bo.location()
  expect(here.page).toBe('structure')
  expect(here.structure).toBe(name)
  expect((await bo.structureGeneral()).status).toBe('DRAFT')
})

test('T006 AC2 Empty name', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org)
  await bo.startAddingStructure()
  await bo.enterStructureName('')
  expect((await bo.structureCreationDialog()).canConfirm).toBe(false)
  await bo.confirmStructureCreation()
  expect((await bo.structureCreationDialog()).open).toBe(true)
  await bo.cancelStructureCreation('cancel')
  expect((await bo.organizationStructures()).structures).toEqual([])
})

test('T006 AC3 Name already used in the organization', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const day = await draftStructure(dsl, org, 'Day Hospital')
  expect(await bo.addStructure(org, day.toUpperCase().replace(' ', '  '))).toBeTruthy()
  const dialog = await bo.structureCreationDialog()
  expect(dialog.open).toBe(true)
  expect(dialog.message).toBeTruthy()
  await bo.confirmStructureCreation()
  expect((await bo.structureCreationDialog()).open).toBe(true)
  await bo.cancelStructureCreation('cancel')
  expect((await bo.organizationStructures()).structures).toHaveLength(1)
})

test('T006 AC4 Same name in another organization is allowed', async ({ dsl }) => {
  const bo = dsl.backOffice
  const lakeside = await draftOrganization(dsl, 'Lakeside Clinic')
  const northfield = await draftOrganization(dsl, 'Northfield Hospital')
  const day = await draftStructure(dsl, lakeside, 'Day hospital')
  expect(await bo.addStructure(northfield, day)).toBeNull()
  await bo.openOrganization(northfield)
  expect((await bo.organizationStructures()).structures.map((s) => s.name)).toEqual([day])
})
