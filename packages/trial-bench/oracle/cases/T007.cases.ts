import { test, expect, alias } from '../fixed'
import { draftOrganization, draftStructure } from './given'

test('T007 AC1 Fill the Name with a unique value', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const day = await draftStructure(dsl, org)
  const renamed = alias('Ambulatory unit')
  await bo.openStructure(org, day)
  await bo.editStructureGeneral({ name: '' })
  expect((await bo.structureGeneral()).flagged).toContain('Name')
  await bo.editStructureGeneral({ name: renamed })
  expect(await bo.saveStructureGeneral()).toBeNull()
  await bo.reload()
  expect((await bo.structureGeneral()).values.name).toBe(renamed)
})

test('T007 AC2 Cannot empty a filled Name', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const day = await draftStructure(dsl, org)
  await bo.openStructure(org, day)
  await bo.editStructureGeneral({ name: '' })
  fixed.text.same(await bo.saveStructureGeneral(), 'This field must be filled')
  await bo.reload()
  expect((await bo.structureGeneral()).values.name).toBe(day)
})

test('T007 AC3 Duplicate name rejected', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const day = await draftStructure(dsl, org, 'Day Hospital')
  const consult = await draftStructure(dsl, org, 'Consultation unit')
  await bo.openStructure(org, consult)
  await bo.editStructureGeneral({ name: day.toLowerCase() })
  expect(await bo.saveStructureGeneral()).toBeTruthy()
  await bo.reload()
  expect((await bo.structureGeneral()).values.name).toBe(consult)
})

test('T007 AC4 No auto-save', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const day = await draftStructure(dsl, org)
  await bo.openStructure(org, day)
  await bo.editStructureGeneral({ name: alias('Unsaved unit') })
  await bo.reload()
  expect((await bo.structureGeneral()).values.name).toBe(day)
})

test('T007 AC5 Save disabled without change', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const day = await draftStructure(dsl, org)
  await bo.openStructure(org, day)
  expect((await bo.structureGeneral()).canSave).toBe(false)
  await bo.editStructureGeneral({ name: alias('Renamed unit') })
  expect((await bo.structureGeneral()).canSave).toBe(true)
})

test('T007 AC6 Unsaved-changes warning', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const day = await draftStructure(dsl, org, 'Day hospital')
  await draftStructure(dsl, org, 'Consultation unit')
  for (const means of ['another item', 'back'] as const) {
    await bo.openStructure(org, day)
    const changed = alias('Pending unit')
    await bo.editStructureGeneral({ name: changed })
    const prompt = await bo.leave(means)
    expect(prompt.prompted).toBe(true)
    expect(prompt.choices).toEqual(expect.arrayContaining(['Discard changes', 'Keep editing']))
    await bo.answerLeavePrompt('stay')
    expect((await bo.location()).structure).toBe(day)
    expect((await bo.structureGeneral()).values.name).toBe(changed)
    await bo.leave(means)
    await bo.answerLeavePrompt('discard')
    expect((await bo.location()).structure).not.toBe(day)
    await bo.openStructure(org, day)
    expect((await bo.structureGeneral()).values.name).toBe(day)
  }
})
