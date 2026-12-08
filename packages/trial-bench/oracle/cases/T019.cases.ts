import { test, expect } from '../fixed'
import { activeOrganization, activeStructure, newPractitioner } from './given'

test('T019 AC1 Regular dissociation', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const day = await activeStructure(dsl, org, 'Day hospital')
  const consult = await activeStructure(dsl, org, 'Consultation unit')
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [
    { organization: org, structure: day, roles: ['Admin'] },
    { organization: org, structure: consult, roles: ['Admin'] },
  ])
  await bo.openPractitioner(p.email, 'Structures')
  await bo.pickAffiliationRowAction({ view: 'practitioner structures', organization: org, structure: day }, 'Dissociate')
  const confirmation = await bo.confirmation()
  expect(confirmation?.title).toBe('Remove an association')
  expect(confirmation?.warnings).toEqual([])
  expect(await bo.confirm()).toBeNull()
  expect(await bo.notice()).toBeTruthy()
  const rows = (await bo.practitionerStructures()).sections.flatMap((s) => s.rows.map((r) => r.structure))
  expect(rows).toEqual([consult])
})

test('T019 AC2 Warning: no active structure left', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const day = await activeStructure(dsl, org, 'Day hospital')
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [{ organization: org, structure: day, roles: ['Admin'] }])
  await bo.openPractitioner(p.email, 'Structures')
  expect((await bo.practitionerSidebar()).itemsWithDot).not.toContain('Structures')
  await bo.pickAffiliationRowAction({ view: 'practitioner structures', organization: org, structure: day }, 'Dissociate')
  const confirmation = await bo.confirmation()
  expect(confirmation?.warnings).toHaveLength(1)
  expect(confirmation!.warnings[0]).toMatch(/active structure/i)
  expect(await bo.confirm()).toBeNull()
  expect((await bo.practitionerStructures()).sections).toEqual([])
  expect((await bo.practitionerSidebar()).itemsWithDot).toContain('Structures')
})

test('T019 AC3 Warning: last Prescriber of the structure', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const day = await activeStructure(dsl, org, 'Day hospital')
  const consult = await activeStructure(dsl, org, 'Consultation unit')
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [
    { organization: org, structure: day, roles: ['Prescriber'] },
    { organization: org, structure: consult, roles: ['Admin'] },
  ])
  await bo.openPractitioner(p.email, 'Structures')
  await bo.pickAffiliationRowAction({ view: 'practitioner structures', organization: org, structure: day }, 'Dissociate')
  const confirmation = await bo.confirmation()
  expect(confirmation?.warnings).toHaveLength(1)
  expect(confirmation!.warnings[0]).toMatch(/prescriber/i)
  expect(await bo.confirm()).toBeNull()
  const rows = (await bo.practitionerStructures()).sections.flatMap((s) => s.rows.map((r) => r.structure))
  expect(rows).toEqual([consult])
})
