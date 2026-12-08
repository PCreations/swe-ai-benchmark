import { test, expect, judgedFrom } from '../fixed'
import { activeOrganization, activeStructure, catalogTrial, deployedTrial, draftOrganization, draftStructure } from './given'

test('T026 AC1 List the clinical trials an organization runs', async ({ dsl }) => {
  judgedFrom('T027')
  const bo = dsl.backOffice
  const north = await activeOrganization(dsl, 'Northfield Hospital')
  await draftStructure(dsl, north)
  const trialA = await catalogTrial(dsl, 'CARDINAL-3')
  const trialB = await catalogTrial(dsl, 'HALCYON-1')
  await deployedTrial(dsl, north, trialA)
  await deployedTrial(dsl, north, trialB)
  await bo.openOrganization(north, 'Clinical trials')
  const view = await bo.organizationTrials()
  expect(view.trials).toEqual(expect.arrayContaining([{ name: trialA, status: 'DRAFT' }, { name: trialB, status: 'DRAFT' }]))
  expect(view.trials).toHaveLength(2)
  const titles = (await bo.organizationNavigation()).sections.map((s) => s.title)
  expect(titles).toEqual(expect.arrayContaining(['Structures', 'Clinical trials']))
})

test('T026 AC2 The status shown is the organization\'s, not the catalog\'s', async ({ dsl }) => {
  judgedFrom('T028')
  const bo = dsl.backOffice
  const cardinal = await catalogTrial(dsl, 'CARDINAL-3')
  const riverside = await activeOrganization(dsl, 'Riverside Cancer Centre')
  const north = await activeOrganization(dsl, 'Northfield Hospital')
  await deployedTrial(dsl, riverside, cardinal)
  await deployedTrial(dsl, north, cardinal, true)
  await bo.openOrganization(riverside, 'Clinical trials')
  expect((await bo.organizationTrials()).trials.find((t) => t.name === cardinal)?.status).toBe('DRAFT')
  await bo.openOrganization(north, 'Clinical trials')
  expect((await bo.organizationTrials()).trials.find((t) => t.name === cardinal)?.status).toBe('ACTIVE')
  expect((await dsl.developer.catalogTrial(cardinal))?.status).toBe('ACTIVE')
})

test('T026 AC3 Open a trial and get its own context', async ({ dsl }) => {
  judgedFrom('T027')
  const bo = dsl.backOffice
  const north = await activeOrganization(dsl, 'Northfield Hospital')
  const unit = await draftStructure(dsl, north, 'Day hospital')
  const other = await catalogTrial(dsl, 'HALCYON-1')
  await deployedTrial(dsl, north, 'AURORA-2')
  await deployedTrial(dsl, north, other)
  await bo.openOrganization(north, 'Clinical trials')
  await bo.goToOrganizationEntry('Clinical trials', 'AURORA-2')
  const context = await bo.deployedTrialContext()
  expect(context.trial).toBe('AURORA-2')
  expect(context.organization).toBe(north)
  expect(context.status).toBe('DRAFT')
  const nav = await bo.organizationNavigation()
  expect(nav.sections.find((s) => s.title === 'Clinical trials')?.entries).toContain(other)
  expect(nav.sections.find((s) => s.title === 'Structures')?.entries).toContain(unit)
  await bo.goToOrganizationEntry('Clinical trials', other)
  expect((await bo.deployedTrialContext()).trial).toBe(other)
  expect((await bo.location()).organization).toBe(north)
  await bo.goToOrganizationEntry('Structures', unit)
  const here = await bo.location()
  expect(here.page).toBe('structure')
  expect(here.structure).toBe(unit)
  expect(here.organization).toBe(north)
})

test('T026 AC4 No clinical trial deployed', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  await bo.openOrganization(lake, 'Clinical trials')
  const view = await bo.organizationTrials()
  expect(view.trials).toEqual([])
  fixed.text.same(view.emptyMessage, 'No clinical trial yet')
})

test('T026 AC4 No clinical trial deployed (addition still offered)', async ({ dsl }) => {
  judgedFrom('T027')
  const bo = dsl.backOffice
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  await bo.openOrganization(lake, 'Clinical trials')
  const view = await bo.organizationTrials()
  expect(view.trials).toEqual([])
  expect(view.canAdd).toBe(true)
})

test('T026 AC3 Open a trial and get its own context (its sections)', async ({ dsl }) => {
  judgedFrom('T078')
  const bo = dsl.backOffice
  const north = await activeOrganization(dsl, 'Northfield Hospital')
  await deployedTrial(dsl, north, 'AURORA-2')
  await bo.openOrganization(north, 'Clinical trials')
  await bo.goToOrganizationEntry('Clinical trials', 'AURORA-2')
  expect((await bo.deployedTrialContext()).sections).toEqual(['General', 'Members', 'Programs', 'Modules'])
})

test('T026 AC5 Organization lifecycle reaches the deployed trials', async ({ dsl }) => {
  judgedFrom('T028')
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const unit = await activeStructure(dsl, org)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial, true)
  await bo.openOrganization(org)
  await bo.triggerOrganizationLifecycle('suspend')
  expect(await bo.confirm()).toBeNull()
  // not observable: the acting user and timestamp recorded on each entity are shown nowhere
  await bo.openOrganization(org, 'Clinical trials')
  expect((await bo.organizationStructures()).structures.find((s) => s.name === unit)?.status).toBe('SUSPENDED')
  expect((await bo.organizationTrials()).trials.find((t) => t.name === trial)?.status).toBe('SUSPENDED')
  expect((await dsl.developer.catalogTrial(trial))?.status).toBe('ACTIVE')
  await bo.openOrganization(org)
  await bo.triggerOrganizationLifecycle('reactivate')
  expect(await bo.confirm()).toBeNull()
  await bo.openOrganization(org, 'Clinical trials')
  expect(await bo.organizationStatus()).toBe('ACTIVE')
  expect((await bo.organizationStructures()).structures.find((s) => s.name === unit)?.status).toBe('SUSPENDED')
  expect((await bo.organizationTrials()).trials.find((t) => t.name === trial)?.status).toBe('SUSPENDED')
})
