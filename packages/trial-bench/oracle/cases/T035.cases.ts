import { test, expect } from '../fixed'
import type { Dsl } from '../dsl'
import { activeOrganization, affiliateToTrials, catalogTrial, deployedTrial, draftOrganization, newPractitioner } from './given'

const HELPER = 'Associate the practitioner to at least 1 structure or 1 active clinical trial before sending the invitation.'

async function trialOnlyPractitioner(dsl: Dsl, trialStatus: 'ACTIVE' | 'DRAFT') {
  const org = await activeOrganization(dsl)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial, trialStatus === 'ACTIVE')
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [{ trial, organization: org, roles: ['Prescriber'] }])
  return { ...p, org, trial }
}

test('T035 AC1 A practitioner whose only active affiliation is to a clinical trial is ready to invite', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  for (const status of ['NOT_INVITED', 'INVITATION_PENDING'] as const) {
    const p = await trialOnlyPractitioner(dsl, 'ACTIVE')
    if (status === 'INVITATION_PENDING') await bo.invitePractitioner(p.email)
    await bo.openPractitioner(p.email, 'General')
    expect((await bo.inviteCard())?.enabled).toBe(true)
    await bo.openPractitioner(p.email, 'Structures')
    expect((await bo.structuresHeaderInvitation())?.enabled).toBe(true)
    await bo.openTrialMembers(p.org, p.trial)
    const invite = (await bo.affiliationRowActions({ view: 'trial members', practitioner: p.email })).find((a) => /invite|resend/i.test(a.label))
    expect(invite?.enabled).toBe(true)
    await bo.openPractitioner(p.email, 'General')
    const before = (await fixed.outbox.to(p.email)).length
    await bo.triggerInvitation('invite card')
    expect((await fixed.outbox.to(p.email)).length).toBe(before + 1)
    expect((await bo.practitionerSidebar()).identity.status).toBe('INVITATION_PENDING')
  }
})

test('T035 AC2 A trial not ACTIVE in its organization does not make the practitioner invitable', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const draft = await trialOnlyPractitioner(dsl, 'DRAFT')
  const suspended = await trialOnlyPractitioner(dsl, 'ACTIVE')
  await bo.openOrganization(suspended.org)
  await bo.triggerOrganizationLifecycle('suspend')
  expect(await bo.confirm()).toBeNull()
  const archived = await trialOnlyPractitioner(dsl, 'ACTIVE')
  await bo.openOrganization(archived.org)
  await bo.triggerOrganizationLifecycle('archive')
  expect(await bo.confirm()).toBeNull()
  for (const p of [draft, suspended, archived]) {
    await bo.openPractitioner(p.email, 'General')
    const card = await bo.inviteCard()
    expect(card?.enabled).toBe(false)
    fixed.text.same(card?.helper, HELPER)
    await bo.openPractitioner(p.email, 'Structures')
    const header = await bo.structuresHeaderInvitation()
    expect(header?.enabled).toBe(false)
    fixed.text.same(header?.helper, HELPER)
  }
})

test('T035 AC3 A trial ACTIVE in the catalog but not in this organization does not count', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await trialOnlyPractitioner(dsl, 'DRAFT')
  const elsewhere = await activeOrganization(dsl, 'Elsewhere Hospital')
  await deployedTrial(dsl, elsewhere, p.trial, true)
  expect((await dsl.developer.catalogTrial(p.trial))?.status).toBe('ACTIVE')
  await bo.openPractitioner(p.email, 'General')
  expect((await bo.inviteCard())?.enabled).toBe(false)
  await bo.openPractitioner(p.email, 'Structures')
  expect((await bo.structuresHeaderInvitation())?.enabled).toBe(false)
  await bo.openTrialMembers(p.org, p.trial)
  const invite = (await bo.affiliationRowActions({ view: 'trial members', practitioner: p.email })).find((a) => /invite|resend/i.test(a.label))
  expect(invite?.enabled ?? false).toBe(false)
})

test('T035 AC4 The condition is practitioner-scoped', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await trialOnlyPractitioner(dsl, 'ACTIVE')
  const otherOrg = await draftOrganization(dsl, 'Lakeside Clinic')
  const draftTrial = await catalogTrial(dsl, 'HALCYON-1')
  await deployedTrial(dsl, otherOrg, draftTrial)
  await affiliateToTrials(dsl, p.email, [{ trial: draftTrial, organization: otherOrg, roles: ['Admin'] }])
  await bo.openTrialMembers(otherOrg, draftTrial)
  const invite = (await bo.affiliationRowActions({ view: 'trial members', practitioner: p.email })).find((a) => /invite|resend/i.test(a.label))
  expect(invite?.enabled).toBe(true)
})
