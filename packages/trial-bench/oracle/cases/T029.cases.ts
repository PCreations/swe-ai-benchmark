import { test, expect } from '../fixed'
import { catalogTrial, deployedTrial, draftOrganization } from './given'

test('T029 AC1 Characteristics and control arms', async ({ dsl }) => {
  const bo = dsl.backOffice
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  await deployedTrial(dsl, north, 'AURORA-2')
  await bo.openDeployedTrial(north, 'AURORA-2', 'General')
  const general = await bo.deployedTrialGeneral()
  expect(general.name).toBe('AURORA-2')
  expect(general.therapeuticArea).toBe('Oncology')
  expect(general.dataRegime).toBe('de-identified data')
  expect(general.controlArms).toEqual(['Cohort 1', 'Cohort 2', 'Cohort 3', 'Cohort 4'])
  expect(general.definedInStatements.join(' ')).toMatch(/defined in the clinical trials catalog/i)
})

test('T029 AC2 Nothing can be changed', async ({ dsl }) => {
  const bo = dsl.backOffice
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  await deployedTrial(dsl, north, 'BOREAL-1')
  await bo.openDeployedTrial(north, 'BOREAL-1', 'General')
  const general = await bo.deployedTrialGeneral()
  expect(general.actions.some((a) => /\barm\b|name|area|regime|edit|change|rename|add/i.test(a))).toBe(false)
  expect(general.definedInStatements.join(' ')).toMatch(/defined in the clinical trials catalog/i)
})

test('T029 AC3 No control arm', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const trial = await catalogTrial(dsl, 'ZENITH-4', { controlArms: [] })
  await deployedTrial(dsl, org, trial)
  await bo.openDeployedTrial(org, trial, 'General')
  const general = await bo.deployedTrialGeneral()
  expect(general.controlArms).toEqual([])
  expect(general.noArmMessage ?? '').toMatch(/no arm/i)
  expect(general.armsTableShown).toBe(false)
})
