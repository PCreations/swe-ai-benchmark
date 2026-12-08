import { test, expect } from '../fixed'
import { draftOrganization, draftStructure, newPractitioner } from './given'

test('T018 AC1 Edit the roles', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const unit = await draftStructure(dsl, org)
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [{ organization: org, structure: unit, roles: ['Prescriber', 'Admin'] }])
  await bo.openPractitioner(p.email, 'Structures')
  const row = { view: 'practitioner structures' as const, organization: org, structure: unit }
  await bo.pickAffiliationRowAction(row, 'Edit roles')
  const dialog = await bo.editRolesDialog()
  expect(dialog?.title).toBe('Edit roles')
  expect(dialog?.subject).toContain(p.firstName)
  expect(dialog?.subject).toContain(p.lastName)
  expect(dialog?.subject).toContain(unit)
  expect([...(dialog?.roles ?? [])].sort()).toEqual(['Admin', 'Prescriber'])
  await bo.setEditedRoles(['Prescriber', 'Clinical research associate'])
  expect(await bo.saveEditedRoles()).toBeNull()
  expect(await bo.notice()).toBeTruthy()
  const shown = (await bo.practitionerStructures()).sections.find((s) => s.organization === org)!.rows.find((r) => r.structure === unit)!
  expect([...shown.roles].sort()).toEqual(['Clinical research associate', 'Prescriber'])
  await bo.reload()
  const reloaded = (await bo.practitionerStructures()).sections.find((s) => s.organization === org)!.rows.find((r) => r.structure === unit)!
  expect([...reloaded.roles].sort()).toEqual(['Clinical research associate', 'Prescriber'])
})

test('T018 AC2 Save needs at least one role', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const unit = await draftStructure(dsl, org)
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [{ organization: org, structure: unit, roles: ['Admin'] }])
  await bo.openPractitioner(p.email, 'Structures')
  await bo.pickAffiliationRowAction({ view: 'practitioner structures', organization: org, structure: unit }, 'Edit roles')
  await bo.setEditedRoles([])
  const dialog = await bo.editRolesDialog()
  expect(dialog?.canSave).toBe(false)
  fixed.text.same(dialog?.message, 'At least one role is required')
})
