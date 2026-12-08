import { test, expect } from '../fixed'
import type { AffiliationRowRef, Dsl } from '../dsl'
import { affiliateToTrials, catalogTrial, deployedTrial, draftOrganization, draftStructure, newPractitioner } from './given'

async function setup(dsl: Dsl) {
  const org = await draftOrganization(dsl)
  const trial = await catalogTrial(dsl, 'AURORA-X')
  await deployedTrial(dsl, org, trial)
  const unit = await draftStructure(dsl, org)
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [{ trial, organization: org, roles: ['Prescriber', 'Admin'] }])
  await dsl.backOffice.associateStructures(p.email, [{ organization: org, structure: unit, roles: ['Admin'] }])
  return { org, trial, unit, p }
}

async function trialRolesEverywhere(dsl: Dsl, org: string, trial: string, email: string) {
  await dsl.backOffice.openPractitioner(email, 'Associated trials')
  const fromPractitioner = (await dsl.backOffice.practitionerTrials()).sections.find((s) => s.trial === trial)!.rows.find((r) => r.organization === org)!.roles
  await dsl.backOffice.openTrialMembers(org, trial)
  const fromMembers = (await dsl.backOffice.trialMembers()).rows.find((r) => r.email === email)!.roles
  return { fromPractitioner: [...fromPractitioner].sort(), fromMembers: [...fromMembers].sort() }
}

test('T034 AC1 Edit the roles of an existing practitioner-trial affiliation', async ({ dsl }) => {
  const bo = dsl.backOffice
  const { org, trial, p } = await setup(dsl)
  await bo.openPractitioner(p.email, 'Associated trials')
  await bo.pickAffiliationRowAction({ view: 'practitioner trials', trial, organization: org }, 'Edit roles')
  const dialog = await bo.editRolesDialog()
  expect(dialog?.title).toBe('Edit roles')
  expect(dialog?.subject).toContain(p.lastName)
  expect(dialog?.subject).toContain(trial)
  expect([...(dialog?.roles ?? [])].sort()).toEqual(['Admin', 'Prescriber'])
  await bo.setEditedRoles(['Admin', 'Telemonitoring operator'])
  expect(await bo.saveEditedRoles()).toBeNull()
  expect(await bo.notice()).toBeTruthy()
  const row = (await bo.practitionerTrials()).sections.find((s) => s.trial === trial)!.rows.find((r) => r.organization === org)!
  expect([...row.roles].sort()).toEqual(['Admin', 'Telemonitoring operator'])
})

test('T034 AC2 Save needs at least one role', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const { org, trial, p } = await setup(dsl)
  await bo.openTrialMembers(org, trial)
  await bo.pickAffiliationRowAction({ view: 'trial members', practitioner: p.email }, 'Edit roles')
  await bo.setEditedRoles([])
  const dialog = await bo.editRolesDialog()
  expect(dialog?.canSave).toBe(false)
  fixed.text.same(dialog?.message, 'At least one role is required')
})

test('T034 AC3 Same flow from any entry point and for either target', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const { org, trial, unit, p } = await setup(dsl)
  const entries: { open: () => Promise<void>; row: AffiliationRowRef; subject: string; roles: ('Admin' | 'Prescriber' | 'Clinical research associate' | 'Telemonitoring operator')[] }[] = [
    { open: () => bo.openPractitioner(p.email, 'Associated trials'), row: { view: 'practitioner trials', trial, organization: org }, subject: trial, roles: ['Clinical research associate'] },
    { open: () => bo.openTrialMembers(org, trial), row: { view: 'trial members', practitioner: p.email }, subject: trial, roles: ['Telemonitoring operator', 'Prescriber'] },
    { open: () => bo.openPractitioner(p.email, 'Structures'), row: { view: 'practitioner structures', organization: org, structure: unit }, subject: unit, roles: ['Prescriber'] },
  ]
  for (const entry of entries) {
    await entry.open()
    await bo.pickAffiliationRowAction(entry.row, 'Edit roles')
    const dialog = await bo.editRolesDialog()
    expect(dialog?.title).toBe('Edit roles')
    expect(dialog?.subject).toContain(entry.subject)
    expect(dialog?.roles.length).toBeGreaterThan(0)
    await bo.setEditedRoles([])
    expect((await bo.editRolesDialog())?.canSave).toBe(false)
    fixed.text.same((await bo.editRolesDialog())?.message, 'At least one role is required')
    await bo.setEditedRoles(entry.roles)
    expect(await bo.saveEditedRoles()).toBeNull()
    expect(await bo.notice()).toBeTruthy()
    if (entry.row.view !== 'practitioner structures') {
      const everywhere = await trialRolesEverywhere(dsl, org, trial, p.email)
      expect(everywhere.fromPractitioner).toEqual([...entry.roles].sort())
      expect(everywhere.fromMembers).toEqual([...entry.roles].sort())
    } else {
      await bo.openPractitioner(p.email, 'Structures')
      expect((await bo.practitionerStructures()).sections[0].rows.find((r) => r.structure === unit)?.roles).toEqual(entry.roles)
    }
  }
})
