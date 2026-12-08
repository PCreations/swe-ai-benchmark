import { test, expect, alias } from '../fixed'
import { activeOrganization, activeStructure, draftOrganization, draftStructure } from './given'

const AREAS = ['Oncology', 'Psychiatry', 'Gastroenterology']
const inOrder = (list: string[], expected: string[]) => list.filter((a) => expected.includes(a))

test('T039 AC1 Add a structure with a unique name and a therapeutic area', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const name = alias('Day hospital')
  await bo.openOrganization(org)
  await bo.startAddingStructure()
  const dialog = await bo.structureCreationDialog()
  expect(dialog.fields).toEqual([
    { label: 'Structure name', required: true },
    { label: 'Therapeutic area', required: true },
  ])
  await bo.enterStructureName(name)
  await bo.pickStructureArea('Psychiatry')
  expect(await bo.confirmStructureCreation()).toBeNull()
  // not observable: the creating user and timestamp are shown nowhere
  fixed.text.same(await bo.notice(), 'Structure created')
  const here = await bo.location()
  expect(here.page).toBe('structure')
  expect(here.structure).toBe(name)
  const general = await bo.structureGeneral()
  expect(general.status).toBe('DRAFT')
  expect(general.values.therapeuticArea).toBe('Psychiatry')
  expect(general.areaEditable).toBe(true)
})

test('T039 AC2 A name alone no longer creates a structure', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org)
  await bo.startAddingStructure()
  await bo.enterStructureName(alias('Day hospital'))
  expect((await bo.structureCreationDialog()).canConfirm).toBe(false)
  await bo.confirmStructureCreation()
  expect((await bo.structureCreationDialog()).open).toBe(true)
  await bo.cancelStructureCreation('cancel')
  const noArea = alias('No area unit')
  const outside = alias('Outside unit')
  expect(await bo.requestStructureCreation(org, noArea, null)).toBeTruthy()
  expect(await bo.requestStructureCreation(org, outside, 'Cardiology')).toBeTruthy()
  await bo.openOrganization(org)
  expect((await bo.organizationStructures()).structures).toEqual([])
})

test('T039 AC3 No area preselected', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await draftStructure(dsl, org, 'Day hospital', 'Oncology')
  await draftStructure(dsl, org, 'Consultation unit', 'Oncology')
  await bo.openOrganization(org)
  await bo.startAddingStructure()
  const dialog = await bo.structureCreationDialog()
  expect(dialog.selectedArea).toBeNull()
  expect(inOrder(dialog.areaOptions, AREAS)).toEqual(AREAS)
  for (const area of AREAS) {
    await bo.pickStructureArea(area)
    expect((await bo.structureCreationDialog()).selectedArea).toBe(area)
  }
})

test('T039 AC4 Set the therapeutic area while in DRAFT', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const unit = await draftStructure(dsl, org, 'Day hospital', 'Oncology')
  await bo.openStructure(org, unit)
  await bo.editStructureGeneral({ therapeuticArea: 'Gastroenterology' })
  expect(await bo.saveStructureGeneral()).toBeNull()
  await bo.reload()
  expect((await bo.structureGeneral()).values.therapeuticArea).toBe('Gastroenterology')
})

test('T039 AC5 Therapeutic area frozen after DRAFT', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const active = await activeStructure(dsl, org, 'Active unit', 'Psychiatry')
  const suspended = await activeStructure(dsl, org, 'Suspended unit', 'Psychiatry')
  await bo.changeStructureLifecycle(org, suspended, 'suspend')
  const archived = await activeStructure(dsl, org, 'Archived unit', 'Psychiatry')
  await bo.changeStructureLifecycle(org, archived, 'archive')
  for (const unit of [active, suspended, archived]) {
    await bo.openStructure(org, unit)
    const general = await bo.structureGeneral()
    expect(general.values.therapeuticArea).toBe('Psychiatry')
    expect(general.areaEditable).toBe(false)
    expect(await bo.requestStructureAreaChange(org, unit, 'Oncology')).toBeTruthy()
    await bo.openStructure(org, unit)
    expect((await bo.structureGeneral()).values.therapeuticArea).toBe('Psychiatry')
  }
})

test('T039 AC6 Area outside the offered list', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const unit = await draftStructure(dsl, org, 'Day hospital', 'Oncology')
  expect(await bo.requestStructureAreaChange(org, unit, 'Cardiology')).toBeTruthy()
  await bo.openStructure(org, unit)
  expect((await bo.structureGeneral()).values.therapeuticArea).toBe('Oncology')
})

// not observable: T039 AC7 (No activation without a therapeutic area) - since the change no DRAFT structure can exist without an area; such structures only come from data created before the change

test('T039 AC8 Save & Activate persists an unsaved area', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const unit = await draftStructure(dsl, org, 'Day hospital', 'Oncology')
  await bo.openStructure(org, unit)
  await bo.editStructureGeneral({ therapeuticArea: 'Psychiatry' })
  expect((await bo.structureLifecycle()).find((a) => a.action === 'activate')?.label).toBe('Save & Activate')
  expect(await bo.triggerStructureLifecycle('activate')).not.toBeNull()
  expect(await bo.confirm()).toBeNull()
  // not observable: the acting user and timestamp are shown nowhere
  await bo.reload()
  const general = await bo.structureGeneral()
  expect(general.status).toBe('ACTIVE')
  expect(general.values.therapeuticArea).toBe('Psychiatry')
  expect(general.areaEditable).toBe(false)
})

test('T039 AC9 A new area added by a developer is selectable at once', async ({ dsl }) => {
  const bo = dsl.backOffice
  const areas = await dsl.developer.therapeuticAreas()
  const label = alias('Dermatology')
  const rank = Math.max(...areas.map((a) => a.rank)) + 1
  await dsl.developer.addTherapeuticArea({ label, rank })
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org)
  await bo.startAddingStructure()
  let options = (await bo.structureCreationDialog()).areaOptions
  expect(options).toContain(label)
  expect(options.indexOf(label)).toBeGreaterThan(options.indexOf('Gastroenterology'))
  await bo.cancelStructureCreation('cancel')
  const unit = await draftStructure(dsl, org, 'Day hospital', 'Oncology')
  await bo.openStructure(org, unit)
  options = (await bo.structureGeneral()).areaOptions
  expect(options).toContain(label)
  expect(options.indexOf(label)).toBeGreaterThan(options.indexOf('Gastroenterology'))
  await bo.editStructureGeneral({ therapeuticArea: label })
  expect(await bo.saveStructureGeneral()).toBeNull()
  expect((await bo.structureGeneral()).values.therapeuticArea).toBe(label)
})

// not observable: T039 AC10 (Structures that existed before the change) - it reads data created before the change was delivered, which a scenario cannot build afterwards
