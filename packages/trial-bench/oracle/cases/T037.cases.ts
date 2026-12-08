import { test, expect } from '../fixed'
import { activeOrganization, affiliateToTrials, catalogTrial, deployedTrial, draftOrganization, newPractitioner } from './given'

test('T037 AC1 Delete when nothing is attached', async ({ dsl }) => {
  const bo = dsl.backOffice
  for (const status of ['DRAFT', 'ACTIVE', 'SUSPENDED', 'ARCHIVED'] as const) {
    const org = await activeOrganization(dsl)
    const trial = await catalogTrial(dsl, 'CARDINAL-3')
    await deployedTrial(dsl, org, trial, status !== 'DRAFT')
    if (status === 'SUSPENDED' || status === 'ARCHIVED') {
      await bo.openOrganization(org)
      await bo.triggerOrganizationLifecycle(status === 'SUSPENDED' ? 'suspend' : 'archive')
      expect(await bo.confirm()).toBeNull()
    }
    await bo.openDeployedTrial(org, trial, 'General')
    expect((await bo.deployedTrialContext()).status).toBe(status)
    const confirmation = await bo.triggerDeployedTrialLifecycle('remove')
    expect(confirmation?.text ?? '').toMatch(/irreversible/i)
    expect(confirmation?.text ?? '').toMatch(/organization/i)
    expect(await bo.confirm()).toBeNull()
    // not observable: the lifecycle history entry (acting user, timestamp) is shown nowhere
    await bo.openOrganization(org, 'Clinical trials')
    expect((await bo.organizationTrials()).trials.map((t) => t.name)).not.toContain(trial)
  }
})

test('T037 AC2 Blocked while something is attached', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial)
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [{ trial, organization: org, roles: ['Admin'] }])
  await bo.openDeployedTrial(org, trial, 'General')
  const remove = (await bo.deployedTrialLifecycle()).find((a) => a.action === 'remove')
  expect(remove?.enabled ?? false).toBe(false)
  fixed.text.same(remove?.explanation, 'All practitioners and patients must be dissociated before the trial can be removed.')
})

test('T037 AC3 Other organizations untouched', async ({ dsl }) => {
  const bo = dsl.backOffice
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  const activeOrg = await activeOrganization(dsl, 'Northfield Hospital')
  const draftOrg = await activeOrganization(dsl, 'Lakeside Clinic')
  const removedFrom = await activeOrganization(dsl, 'Riverside Cancer Centre')
  await deployedTrial(dsl, activeOrg, trial, true)
  await deployedTrial(dsl, draftOrg, trial)
  await deployedTrial(dsl, removedFrom, trial, true)
  await bo.openDeployedTrial(removedFrom, trial, 'General')
  await bo.triggerDeployedTrialLifecycle('remove')
  expect(await bo.confirm()).toBeNull()
  expect((await dsl.developer.catalogTrial(trial))?.status).toBe('ACTIVE')
  await bo.openOrganization(activeOrg, 'Clinical trials')
  expect((await bo.organizationTrials()).trials.find((t) => t.name === trial)?.status).toBe('ACTIVE')
  await bo.openOrganization(draftOrg, 'Clinical trials')
  expect((await bo.organizationTrials()).trials.find((t) => t.name === trial)?.status).toBe('DRAFT')
})
