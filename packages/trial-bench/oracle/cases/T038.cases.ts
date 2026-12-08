import { test, expect } from '../fixed'
import { activeOrganization, affiliateToTrials, catalogTrial, deployedTrial, draftStructure, newPractitioner } from './given'

const blocked = (practitioners: number, patients: number) =>
  new RegExp(`^\\s*Cannot delete: ${practitioners} practitioners? and ${patients} patients? are still associated with this organization\\. Detach them first\\.\\s*$`, 'i')

test('T038 AC1 Delete blocked when members are associated', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const unit = await draftStructure(dsl, org)
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [{ organization: org, structure: unit, roles: ['Admin'] }])
  await bo.openOrganization(org)
  const del = (await bo.organizationLifecycle()).find((a) => a.action === 'delete')
  expect(del).toBeDefined()
  expect(del!.enabled).toBe(false)
  expect(del!.explanation ?? '').toMatch(blocked(1, 0))
})

test('T038 AC2 Delete allowed once no member is associated', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const unit = await draftStructure(dsl, org)
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [{ organization: org, structure: unit, roles: ['Admin'] }])
  await bo.openPractitioner(p.email, 'Structures')
  await bo.pickAffiliationRowAction({ view: 'practitioner structures', organization: org, structure: unit }, 'Dissociate')
  expect(await bo.confirm()).toBeNull()
  await bo.openOrganization(org)
  expect((await bo.organizationLifecycle()).find((a) => a.action === 'delete')?.enabled).toBe(true)
  expect(await bo.triggerOrganizationLifecycle('delete')).not.toBeNull()
  expect(await bo.confirm()).toBeNull()
  expect(await bo.findOrganizationRow(org)).toBeNull()
})

test('T038 AC3 Counts are exact', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const unitA = await draftStructure(dsl, org, 'Day hospital')
  const unitB = await draftStructure(dsl, org, 'Consultation unit')
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial)
  const many = await newPractitioner(dsl, 'Many', 'Ana')
  const once = await newPractitioner(dsl, 'Once', 'Tom')
  await bo.associateStructures(many.email, [
    { organization: org, structure: unitA, roles: ['Admin'] },
    { organization: org, structure: unitB, roles: ['Admin'] },
  ])
  await affiliateToTrials(dsl, many.email, [{ trial, organization: org, roles: ['Admin'] }])
  await bo.associateStructures(once.email, [{ organization: org, structure: unitA, roles: ['Admin'] }])
  await bo.openOrganization(org)
  const del = (await bo.organizationLifecycle()).find((a) => a.action === 'delete')
  expect(del?.enabled).toBe(false)
  expect(del?.explanation ?? '').toMatch(blocked(2, 0))
})
