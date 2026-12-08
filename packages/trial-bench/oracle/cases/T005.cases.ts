import { test, expect } from '../fixed'
import { draftOrganization, draftStructure } from './given'

test('T005 AC1 List the structures', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const day = await draftStructure(dsl, org, 'Day hospital')
  const consult = await draftStructure(dsl, org, 'Consultation unit')
  await bo.openOrganization(org)
  const panel = await bo.organizationStructures()
  expect(panel.structures).toHaveLength(2)
  expect(panel.structures).toEqual(expect.arrayContaining([{ name: day, status: 'DRAFT' }, { name: consult, status: 'DRAFT' }]))
})

test('T005 AC2 Empty state', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org)
  const panel = await bo.organizationStructures()
  expect(panel.structures).toEqual([])
  fixed.text.same(panel.emptyMessage, 'No structure yet')
  expect(panel.canAdd).toBe(true)
})

test('T005 AC3 Open a structure', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const day = await draftStructure(dsl, org, 'Day hospital')
  await bo.openOrganization(org)
  await bo.openStructureFromPanel(day)
  const here = await bo.location()
  expect(here.page).toBe('structure')
  expect(here.organization).toBe(org)
  expect(here.structure).toBe(day)
})
