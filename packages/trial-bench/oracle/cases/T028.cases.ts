import { test, expect, judgedFrom } from '../fixed'
import { activeOrganization, catalogTrial, deployedTrial, draftOrganization, enroller } from './given'

test('T028 AC1 Activate when both conditions are met', async ({ dsl }) => {
  const bo = dsl.backOffice
  const riverside = await activeOrganization(dsl, 'Riverside Cancer Centre')
  const cardinal = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, riverside, cardinal)
  await bo.openDeployedTrial(riverside, cardinal)
  const activate = (await bo.deployedTrialLifecycle()).find((a) => a.action === 'activate')
  expect(activate?.enabled).toBe(true)
  expect(await bo.triggerDeployedTrialLifecycle('activate')).not.toBeNull()
  expect(await bo.confirm()).toBeNull()
  // not observable: enrollment (T041 onward) and the acting user and timestamp have no screen up to T040
  expect((await bo.deployedTrialContext()).status).toBe('ACTIVE')
})

test('T028 AC2 Blocked while the trial is not active in the catalog', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const trial = await catalogTrial(dsl, 'SOLSTICE-1')
  await deployedTrial(dsl, org, trial)
  await dsl.developer.setCatalogTrialStatus(trial, 'ARCHIVED')
  await bo.openDeployedTrial(org, trial)
  const activate = (await bo.deployedTrialLifecycle()).find((a) => a.action === 'activate')
  expect(activate?.enabled).toBe(false)
  fixed.text.same(activate?.explanation, 'The trial must be active in the catalog before it can be opened here.')
})

test('T028 AC3 Blocked while the organization is not active', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial)
  await bo.openDeployedTrial(org, trial)
  const activate = (await bo.deployedTrialLifecycle()).find((a) => a.action === 'activate')
  expect(activate?.enabled).toBe(false)
  fixed.text.same(activate?.explanation, 'The organization must be active before a trial can be opened in it.')
})

test('T028 AC4 No return to DRAFT', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial, true)
  await bo.openDeployedTrial(org, trial)
  const actions = await bo.deployedTrialLifecycle()
  expect(actions.some((a) => a.action === 'activate' || /draft/i.test(a.label))).toBe(false)
  expect(await bo.requestDeployedTrialStatus(org, trial, 'DRAFT')).toBeTruthy()
  await bo.openDeployedTrial(org, trial)
  expect((await bo.deployedTrialContext()).status).toBe('ACTIVE')
})

test('T028 AC1 Activate when both conditions are met (its patients become enrollable)', async ({ dsl, fixed }) => {
  judgedFrom('T041')
  const bo = dsl.backOffice
  const riverside = await activeOrganization(dsl, 'Riverside Cancer Centre')
  const p = await enroller(dsl, fixed, { organizations: [riverside] })
  const cardinal = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, riverside, cardinal)
  await bo.openDeployedTrial(riverside, cardinal)
  expect(await bo.triggerDeployedTrialLifecycle('activate')).not.toBeNull()
  expect(await bo.confirm()).toBeNull()
  await p.app.useApp()
  await p.app.startAddingPatient()
  expect((await p.app.additionContext()).trialOptions).toEqual([cardinal])
})
