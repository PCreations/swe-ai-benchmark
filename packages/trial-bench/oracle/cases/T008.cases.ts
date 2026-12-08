import { test, expect, alias, judgedFrom } from '../fixed'
import { activeOrganization, activeStructure, draftOrganization, draftStructure } from './given'

test('T008 AC1 Activate when all conditions are met', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const day = await draftStructure(dsl, org)
  await bo.openStructure(org, day)
  expect((await bo.structureLifecycle()).find((a) => a.action === 'activate')?.enabled).toBe(true)
  expect(await bo.triggerStructureLifecycle('activate')).not.toBeNull()
  expect(await bo.confirm()).toBeNull()
  // not observable: the acting user and timestamp of the transition are shown nowhere
  expect((await bo.structureGeneral()).status).toBe('ACTIVE')
})

test('T008 AC2 Blocked by a missing required field', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const day = await draftStructure(dsl, org)
  await bo.openStructure(org, day)
  await bo.editStructureGeneral({ name: '' })
  const general = await bo.structureGeneral()
  expect(general.flagged).toContain('Name')
  expect(general.generalTabFlagged).toBe(true)
  expect((await bo.structureLifecycle()).find((a) => a.action === 'activate')?.enabled).toBe(false)
})

test('T008 AC3 Blocked while the parent organization is not ACTIVE', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const day = await draftStructure(dsl, org)
  await bo.openStructure(org, day)
  const activate = (await bo.structureLifecycle()).find((a) => a.action === 'activate')
  expect(activate?.enabled).toBe(false)
  fixed.text.same(activate?.explanation, 'All required fields are filled, but the parent organization must be ACTIVE before this structure can be activated.')
})

test('T008 AC3 Blocked while the parent organization is not ACTIVE (SUSPENDED or ARCHIVED parent)', async ({ dsl, fixed }) => {
  judgedFrom('T010')
  const bo = dsl.backOffice
  for (const action of ['suspend', 'archive'] as const) {
    const org = await activeOrganization(dsl)
    await bo.openOrganization(org)
    expect(await bo.triggerOrganizationLifecycle(action)).not.toBeNull()
    expect(await bo.confirm()).toBeNull()
    const day = await draftStructure(dsl, org)
    await bo.openStructure(org, day)
    expect((await bo.structureGeneral()).status).toBe('DRAFT')
    const activate = (await bo.structureLifecycle()).find((a) => a.action === 'activate')
    expect(activate?.enabled).toBe(false)
    fixed.text.same(activate?.explanation, 'All required fields are filled, but the parent organization must be ACTIVE before this structure can be activated.')
  }
})

test('T008 AC4 Activate saves pending changes atomically', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const day = await draftStructure(dsl, org)
  const renamed = alias('Ambulatory unit')
  await bo.openStructure(org, day)
  await bo.editStructureGeneral({ name: renamed })
  expect((await bo.structureLifecycle()).find((a) => a.action === 'activate')?.label).toBe('Save & Activate')
  expect(await bo.triggerStructureLifecycle('activate')).not.toBeNull()
  expect(await bo.confirm()).toBeNull()
  expect((await bo.structureGeneral()).status).toBe('ACTIVE')
  expect((await bo.leave('back')).prompted).toBe(false)
  await bo.openStructure(org, renamed)
  expect((await bo.structureGeneral()).values.name).toBe(renamed)
})

test('T008 AC5 Cannot revert to DRAFT', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const day = await activeStructure(dsl, org)
  await bo.openStructure(org, day)
  const actions = await bo.structureLifecycle()
  expect(actions.some((a) => a.action === 'activate' || /draft/i.test(a.label))).toBe(false)
  expect(await bo.requestStructureStatus(org, day, 'DRAFT')).toBeTruthy()
  await bo.openStructure(org, day)
  expect((await bo.structureGeneral()).status).toBe('ACTIVE')
})
