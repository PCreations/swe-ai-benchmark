import { test, expect, alias, judgedFrom } from '../fixed'
import { activeOrganization, catalogTrial, deployedTrial, draftOrganization, enroller, fold, openTrial } from './given'

test('T027 AC1 Add a trial, which lands in DRAFT', async ({ dsl }) => {
  const bo = dsl.backOffice
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  const halcyon = await catalogTrial(dsl, 'HALCYON-1')
  await bo.openOrganization(lake, 'Clinical trials')
  await bo.startAddingClinicalTrial()
  await bo.searchTrialChoice(halcyon)
  await bo.chooseTrial(halcyon)
  expect(await bo.confirmTrialAddition()).toBeNull()
  await bo.openOrganization(lake, 'Clinical trials')
  expect((await bo.organizationTrials()).trials).toEqual([{ name: halcyon, status: 'DRAFT' }])
  expect((await dsl.developer.catalogTrial(halcyon))?.status).toBe('ACTIVE')
  // not observable: enrollment (T041 onward) and the adding user and timestamp have no screen up to T040
})

test('T027 AC2 Only catalog-active trials offered', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const meridian = await catalogTrial(dsl, 'MERIDIAN-2', { status: 'DRAFT' })
  const solstice = await catalogTrial(dsl, 'SOLSTICE-1', { status: 'ARCHIVED' })
  await bo.openOrganization(org, 'Clinical trials')
  await bo.startAddingClinicalTrial()
  const names = (await bo.trialChoice()).options.map((o) => o.name)
  expect(names).not.toContain(meridian)
  expect(names).not.toContain(solstice)
  fixed.text.same((await bo.trialChoice()).hint, 'Only active trials are offered. It will be added as a draft.')
})

test('T027 AC3 No double deployment', async ({ dsl }) => {
  const bo = dsl.backOffice
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  await deployedTrial(dsl, north, 'AURORA-2')
  await bo.openOrganization(north, 'Clinical trials')
  await bo.startAddingClinicalTrial()
  const options = (await bo.trialChoice()).options
  expect(options.find((o) => o.name === 'AURORA-2')).toMatchObject({ alreadyAdded: true, choosable: false })
  expect(options.find((o) => o.name === 'BOREAL-1')).toMatchObject({ alreadyAdded: false, choosable: true })
})

test('T027 AC4 Search by name', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Halcyon')
  const first = `${token}-1`
  const second = `${token}-2`
  await dsl.developer.provisionCatalogTrial({ name: first, therapeuticArea: 'Oncology', dataRegime: 'de-identified data', controlArms: ['Cohort 1'], status: 'ACTIVE' })
  await dsl.developer.provisionCatalogTrial({ name: second, therapeuticArea: 'Psychiatry', dataRegime: 'de-identified data', controlArms: [], status: 'ACTIVE' })
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'Clinical trials')
  await bo.startAddingClinicalTrial()
  await bo.searchTrialChoice(token.toLowerCase())
  const options = (await bo.trialChoice()).options
  expect(options.every((o) => fold(o.name).includes(fold(token)))).toBe(true)
  expect(options.find((o) => o.name === first)).toMatchObject({ therapeuticArea: 'Oncology', controlArms: ['Cohort 1'] })
  expect(options.find((o) => o.name === second)).toMatchObject({ therapeuticArea: 'Psychiatry', controlArms: ['No arm'] })
  expect(options.map((o) => o.name)).not.toContain('BOREAL-1')
  await bo.clearTrialChoiceSearch()
  const all = (await bo.trialChoice()).options.map((o) => o.name)
  expect(all).toEqual(expect.arrayContaining([first, second, 'AURORA-2', 'BOREAL-1']))
})

test('T027 AC5 Therapeutic-area filter never restricts', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  await deployedTrial(dsl, org, 'AURORA-2')
  const psy = await catalogTrial(dsl, 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
  const gastro = await catalogTrial(dsl, 'COLON-2', { therapeuticArea: 'Gastroenterology' })
  await bo.openOrganization(org, 'Clinical trials')
  await bo.startAddingClinicalTrial()
  const all = (await bo.trialChoice()).options
  expect(all.map((o) => o.name)).toEqual(expect.arrayContaining([psy, gastro, 'BOREAL-1']))
  await bo.filterTrialChoiceByArea(['Psychiatry'])
  const filtered = await bo.trialChoice()
  expect(filtered.options.length).toBeGreaterThan(0)
  expect(filtered.options.every((o) => o.therapeuticArea === 'Psychiatry')).toBe(true)
  expect(filtered.options.map((o) => o.name)).toContain(psy)
  expect(filtered.areaFilterLabel).toMatch(/1/)
  await bo.clearTrialChoiceFilter()
  expect((await bo.trialChoice()).options.map((o) => o.name)).toEqual(expect.arrayContaining([psy, gastro, 'BOREAL-1']))
})

test('T027 AC6 No match', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'Clinical trials')
  await bo.startAddingClinicalTrial()
  await bo.searchTrialChoice('BOREAL')
  await bo.filterTrialChoiceByArea(['Psychiatry'])
  const dialog = await bo.trialChoice()
  expect(dialog.options).toEqual([])
  fixed.text.same(dialog.emptyMessage, 'No clinical trial found for these criteria')
})

test('T027 AC1 Add a trial, which lands in DRAFT (nothing open to enrollment)', async ({ dsl, fixed }) => {
  judgedFrom('T041')
  const lake = await activeOrganization(dsl, 'Lakeside Clinic')
  const north = await activeOrganization(dsl, 'Northfield Hospital')
  const p = await enroller(dsl, fixed, { organizations: [lake, north] })
  await openTrial(dsl, [north], 'AURORA-2')
  const halcyon = await catalogTrial(dsl, 'HALCYON-1')
  await deployedTrial(dsl, lake, halcyon)
  await p.app.useApp()
  await p.app.startAddingPatient()
  const step = await p.app.additionContext()
  expect(step.organizationOptions).not.toContain(lake)
  expect(step.trialOptions).not.toContain(halcyon)
})
