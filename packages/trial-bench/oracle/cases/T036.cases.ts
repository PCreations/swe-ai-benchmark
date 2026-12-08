import { test, expect } from '../fixed'
import type { Dsl, Role } from '../dsl'
import { activeOrganization, activeStructure, affiliateToTrials, catalogTrial, deployedTrial, newPractitioner } from './given'

const LAST_TRIAL = 'After removal, this practitioner will no longer conduct any active clinical trial.'
const LAST_PRESCRIBER = 'After removal, the trial will have no Prescriber left.'

async function activeTrial(dsl: Dsl, label = 'CARDINAL-3') {
  const org = await activeOrganization(dsl)
  const trial = await catalogTrial(dsl, label)
  await deployedTrial(dsl, org, trial, true)
  return { org, trial }
}

test('T036 AC1 Confirm a regular dissociation', async ({ dsl }) => {
  const bo = dsl.backOffice
  const one = await activeTrial(dsl, 'CARDINAL-3')
  const two = await activeTrial(dsl, 'HALCYON-1')
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [
    { trial: one.trial, organization: one.org, roles: ['Admin'] },
    { trial: two.trial, organization: two.org, roles: ['Admin'] },
  ])
  await bo.openTrialMembers(one.org, one.trial)
  await bo.pickAffiliationRowAction({ view: 'trial members', practitioner: p.email }, 'Dissociate')
  const confirmation = await bo.confirmation()
  expect(confirmation?.title).toContain(one.trial)
  expect(confirmation?.title).toContain(p.lastName)
  expect(confirmation?.warnings).toEqual([])
  expect(await bo.confirm()).toBeNull()
  expect(await bo.notice()).toBeTruthy()
  expect((await bo.trialMembers()).rows.map((r) => r.email)).not.toContain(p.email)
})

test('T036 AC2 Warning on the last active trial affiliation', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const one = await activeTrial(dsl)
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [{ trial: one.trial, organization: one.org, roles: ['Admin'] }])
  await bo.openPractitioner(p.email, 'Associated trials')
  await bo.pickAffiliationRowAction({ view: 'practitioner trials', trial: one.trial, organization: one.org }, 'Dissociate')
  const confirmation = await bo.confirmation()
  expect(confirmation?.warnings).toHaveLength(1)
  fixed.text.same(confirmation?.warnings[0], LAST_TRIAL)
  expect(await bo.confirm()).toBeNull()
  expect((await bo.practitionerTrials()).sections).toEqual([])
  expect((await bo.practitionerSidebar()).itemsWithDot).toContain('Structures')
})

test('T036 AC3 No warning while another active trial remains', async ({ dsl }) => {
  const bo = dsl.backOffice
  const one = await activeTrial(dsl, 'CARDINAL-3')
  const two = await activeTrial(dsl, 'HALCYON-1')
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [
    { trial: one.trial, organization: one.org, roles: ['Admin'] },
    { trial: two.trial, organization: two.org, roles: ['Admin'] },
  ])
  await bo.openPractitioner(p.email, 'Associated trials')
  await bo.pickAffiliationRowAction({ view: 'practitioner trials', trial: one.trial, organization: one.org }, 'Dissociate')
  const confirmation = await bo.confirmation()
  expect((confirmation?.warnings ?? []).some((w) => /no longer conduct any active clinical trial/i.test(w))).toBe(false)
})

test('T036 AC4 Warning on the last Prescriber of the trial', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const one = await activeTrial(dsl, 'CARDINAL-3')
  const two = await activeTrial(dsl, 'HALCYON-1')
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [
    { trial: one.trial, organization: one.org, roles: ['Prescriber'] },
    { trial: two.trial, organization: two.org, roles: ['Admin'] },
  ])
  await bo.openTrialMembers(one.org, one.trial)
  await bo.pickAffiliationRowAction({ view: 'trial members', practitioner: p.email }, 'Dissociate')
  const confirmation = await bo.confirmation()
  expect(confirmation?.warnings).toHaveLength(1)
  fixed.text.same(confirmation?.warnings[0], LAST_PRESCRIBER)
  expect(await bo.confirm()).toBeNull()
  expect((await bo.trialMembers()).rows.map((r) => r.email)).not.toContain(p.email)
})

test('T036 AC5 Same flow from any entry point and for either target', async ({ dsl }) => {
  const bo = dsl.backOffice
  const one = await activeTrial(dsl, 'CARDINAL-3')
  const p = await newPractitioner(dsl)
  const roles: Role[] = ['Prescriber']
  await affiliateToTrials(dsl, p.email, [{ trial: one.trial, organization: one.org, roles }])
  await bo.openPractitioner(p.email, 'Associated trials')
  await bo.pickAffiliationRowAction({ view: 'practitioner trials', trial: one.trial, organization: one.org }, 'Dissociate')
  const fromPractitioner = await bo.confirmation()
  await bo.abandon()
  await bo.openTrialMembers(one.org, one.trial)
  await bo.pickAffiliationRowAction({ view: 'trial members', practitioner: p.email }, 'Dissociate')
  const fromMembers = await bo.confirmation()
  expect([...(fromPractitioner?.warnings ?? [])].sort()).toEqual([...(fromMembers?.warnings ?? [])].sort())
  expect(fromPractitioner?.title).toBe(fromMembers?.title)
  expect(fromMembers?.warnings).toHaveLength(2)
  expect(fromMembers?.warnings.some((w) => /no longer conduct any active clinical trial/i.test(w))).toBe(true)
  expect(fromMembers?.warnings.some((w) => /no prescriber left/i.test(w))).toBe(true)
  expect(await bo.confirm()).toBeNull()
  await bo.openPractitioner(p.email, 'Associated trials')
  expect((await bo.practitionerTrials()).sections).toEqual([])

  const org = await activeOrganization(dsl, 'Structure Hospital')
  const unit = await activeStructure(dsl, org)
  const q = await newPractitioner(dsl)
  await bo.associateStructures(q.email, [{ organization: org, structure: unit, roles: ['Prescriber'] }])
  await bo.openPractitioner(q.email, 'Structures')
  await bo.pickAffiliationRowAction({ view: 'practitioner structures', organization: org, structure: unit }, 'Dissociate')
  const fromStructure = await bo.confirmation()
  expect(fromStructure?.warnings).toHaveLength(2)
  expect(await bo.confirm()).toBeNull()
  await bo.reload()
  expect((await bo.practitionerStructures()).sections).toEqual([])
})

test('T036 AC6 The needs-attention dot reads both kinds of affiliation', async ({ dsl }) => {
  const bo = dsl.backOffice
  const one = await activeTrial(dsl)
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [{ trial: one.trial, organization: one.org, roles: ['Admin'] }])
  await bo.openPractitioner(p.email, 'Structures')
  expect((await bo.practitionerSidebar()).itemsWithDot).not.toContain('Structures')
  await bo.openTrialMembers(one.org, one.trial)
  await bo.pickAffiliationRowAction({ view: 'trial members', practitioner: p.email }, 'Dissociate')
  expect(await bo.confirm()).toBeNull()
  await bo.openPractitioner(p.email, 'Structures')
  expect((await bo.practitionerSidebar()).itemsWithDot).toContain('Structures')
})
