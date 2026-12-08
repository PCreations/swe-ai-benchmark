import { test, expect, alias } from '../fixed'
import type { Dsl } from '../dsl'
import { activeOrganization, affiliateToTrials, deployedTrial, draftOrganization, fold, newPractitioner, ROLES } from './given'

async function trialsNamed(dsl: Dsl, token: string, suffixes: string[], area = 'Oncology'): Promise<string[]> {
  const names: string[] = []
  for (const suffix of suffixes) {
    const name = `${token} ${suffix}`
    await dsl.developer.provisionCatalogTrial({ name, therapeuticArea: area, dataRegime: 'de-identified data', controlArms: [], status: 'ACTIVE' })
    names.push(name)
  }
  return names
}

async function start(dsl: Dsl, email: string) {
  await dsl.backOffice.openPractitioner(email, 'Associated trials')
  await dsl.backOffice.startTrialAssociation()
}

test('T033 AC1 Associate the practitioner to one or several clinical trials', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const token = alias('Orion')
  const [a, b] = await trialsNamed(dsl, token, ['A', 'B'])
  const org = await draftOrganization(dsl)
  await deployedTrial(dsl, org, a)
  await deployedTrial(dsl, org, b)
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  const dialog = await bo.associationDialog()
  expect(dialog.title).toContain(p.lastName)
  expect(dialog.stepLabel).toBe('Step 1 of 2')
  fixed.text.same(dialog.subLine, 'Select the trials to associate, then configure the roles per trial.')
  await bo.searchAssociation(token)
  await bo.toggleTrialOption(a, org)
  await bo.toggleTrialOption(b, org)
  await bo.continueAssociation()
  expect((await bo.associationDialog()).stepLabel).toBe('Step 2 of 2')
  await bo.setRowRoles({ name: a, organization: org }, ['Prescriber'])
  await bo.setRowRoles({ name: b, organization: org }, ['Admin', 'Telemonitoring operator'])
  expect(await bo.confirmAssociation()).toBeNull()
  expect((await bo.associationDialog()).open).toBe(false)
  expect(await bo.notice()).toBeTruthy()
  const sections = (await bo.practitionerTrials()).sections
  expect(sections.find((s) => s.trial === a)?.rows).toEqual([expect.objectContaining({ organization: org, roles: ['Prescriber'] })])
  expect([...(sections.find((s) => s.trial === b)?.rows[0].roles ?? [])].sort()).toEqual(['Admin', 'Telemonitoring operator'])
})

test('T033 AC2 Rows name the trial, the organization and the status held there', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Orion')
  const [t] = await trialsNamed(dsl, token, ['A'], 'Psychiatry')
  const north = await activeOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  await deployedTrial(dsl, north, t, true)
  await deployedTrial(dsl, lake, t)
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  await bo.searchAssociation(token)
  const options = await bo.trialOptions()
  expect(options.find((o) => o.organization === north)).toMatchObject({ trial: t, therapeuticArea: 'Psychiatry', status: 'ACTIVE', selectable: true })
  expect(options.find((o) => o.organization === lake)).toMatchObject({ trial: t, therapeuticArea: 'Psychiatry', status: 'DRAFT', selectable: true })
})

test('T033 AC3 A trial deployed nowhere is not offered, a deployment not yet open is', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Orion')
  const [nowhere, draft, multi] = await trialsNamed(dsl, token, ['Nowhere', 'Draft', 'Multi'])
  const north = await activeOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  const river = await draftOrganization(dsl, 'Riverside Centre')
  await deployedTrial(dsl, lake, draft)
  for (const org of [north, lake, river]) await deployedTrial(dsl, org, multi)
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  await bo.searchAssociation(token)
  const options = await bo.trialOptions()
  expect(options.some((o) => o.trial === nowhere)).toBe(false)
  expect(options.filter((o) => o.trial === draft)).toEqual([expect.objectContaining({ organization: lake, status: 'DRAFT' })])
  expect(options.filter((o) => o.trial === multi).map((o) => o.organization).sort()).toEqual([north, lake, river].sort())
})

test('T033 AC4 Select and deselect', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Orion')
  const [a, b] = await trialsNamed(dsl, token, ['A', 'B'], 'Oncology')
  const [c] = await trialsNamed(dsl, token, ['C'], 'Psychiatry')
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  await deployedTrial(dsl, north, a)
  await deployedTrial(dsl, north, b)
  await deployedTrial(dsl, lake, c)
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  await bo.searchAssociation(token)
  await bo.toggleTrialOption(a, north)
  expect((await bo.trialOptions()).find((o) => o.trial === a)?.selected).toBe(true)
  expect((await bo.associationDialog()).counter).toMatch(/1 trials? selected/i)
  await bo.toggleTrialOption(a, north)
  expect((await bo.trialOptions()).find((o) => o.trial === a)?.selected).toBe(false)
  expect((await bo.associationDialog()).counter).toMatch(/0 trials selected/i)
  await bo.toggleTrialOption(a, north)
  await bo.searchAssociation(b)
  await bo.toggleTrialOption(b, north)
  await bo.clearAssociationSearch()
  await bo.filterAssociation('Therapeutic area', ['Psychiatry'])
  await bo.searchAssociation(token)
  await bo.toggleTrialOption(c, lake)
  expect((await bo.associationDialog()).selectedCount).toBe(3)
  await bo.filterAssociation('Therapeutic area', [])
  const options = await bo.trialOptions()
  for (const t of [a, b, c]) expect(options.find((o) => o.trial === t)?.selected).toBe(true)
  expect((await bo.associationDialog()).counter).toMatch(/3 trials selected/i)
})

test('T033 AC5 Already-associated deployments are not selectable', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Orion')
  const [t] = await trialsNamed(dsl, token, ['A'])
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  await deployedTrial(dsl, north, t)
  await deployedTrial(dsl, lake, t)
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [{ trial: t, organization: north, roles: ['Admin'] }])
  await start(dsl, p.email)
  await bo.searchAssociation(token)
  const options = await bo.trialOptions()
  expect(options.find((o) => o.organization === north)).toMatchObject({ alreadyAssociated: true, selected: true, selectable: false })
  expect(options.find((o) => o.organization === lake)).toMatchObject({ alreadyAssociated: false, selectable: true })
  const before = (await bo.associationDialog()).selectedCount
  await bo.toggleTrialOption(t, north)
  expect((await bo.associationDialog()).selectedCount).toBe(before)
})

test('T033 AC6 Filter by organization or by therapeutic area', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Orion')
  const [onco] = await trialsNamed(dsl, token, ['Onco'], 'Oncology')
  const [psy] = await trialsNamed(dsl, token, ['Psy'], 'Psychiatry')
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  for (const org of [north, lake]) {
    await deployedTrial(dsl, org, onco)
    await deployedTrial(dsl, org, psy)
  }
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  await bo.searchAssociation(token)
  await bo.filterAssociation('Organization', [north])
  expect(await bo.associationFilterLabel('Organization')).toMatch(/Organization \(1\)/)
  let options = await bo.trialOptions()
  expect(options.map((o) => `${o.trial}|${o.organization}`).sort()).toEqual([`${onco}|${north}`, `${psy}|${north}`].sort())
  await bo.filterAssociation('Therapeutic area', ['Psychiatry'])
  expect(await bo.associationFilterLabel('Therapeutic area')).toMatch(/Therapeutic area \(1\)/)
  options = await bo.trialOptions()
  expect(options.map((o) => `${o.trial}|${o.organization}`)).toEqual([`${psy}|${north}`])
  await bo.filterAssociation('Organization', [])
  options = await bo.trialOptions()
  expect(options.map((o) => `${o.trial}|${o.organization}`).sort()).toEqual([`${psy}|${north}`, `${psy}|${lake}`].sort())
})

test('T033 AC7 Search inside a filter', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl, 'Ançois Clinic')
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  await bo.openAssociationFilter('Organization')
  await bo.typeInAssociationFilter('ANCOIS')
  const orgOptions = (await bo.associationFilterOptions()).map((o) => o.option)
  expect(orgOptions).toContain(org)
  expect(orgOptions.every((o) => fold(o).includes('ancois'))).toBe(true)
  await bo.cancelAssociationFilter()
  await bo.openAssociationFilter('Therapeutic area')
  await bo.typeInAssociationFilter('psych')
  expect((await bo.associationFilterOptions()).map((o) => o.option)).toEqual(['Psychiatry'])
})

test('T033 AC8 Cancel a pending change on the organization filter', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Orion')
  const [t] = await trialsNamed(dsl, token, ['A'])
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  await deployedTrial(dsl, north, t)
  await deployedTrial(dsl, lake, t)
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  await bo.searchAssociation(token)
  for (const applied of [[] as string[], [north]]) {
    if (applied.length) await bo.filterAssociation('Organization', applied)
    const label = await bo.associationFilterLabel('Organization')
    const listed = (await bo.trialOptions()).map((o) => o.organization)
    await bo.openAssociationFilter('Organization')
    await bo.typeInAssociationFilter(lake)
    await bo.toggleAssociationFilterOption(lake)
    await bo.cancelAssociationFilter()
    expect(await bo.associationFilterLabel('Organization')).toBe(label)
    expect(await bo.activeFilterTags()).toEqual(applied)
    expect((await bo.trialOptions()).map((o) => o.organization)).toEqual(listed)
  }
})

test('T033 AC9 The active organization filter is named explicitly', async ({ dsl }) => {
  const bo = dsl.backOffice
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  await bo.filterAssociation('Organization', [north, lake])
  expect([...(await bo.activeFilterTags())].sort()).toEqual([north, lake].sort())
  expect(await bo.associationFilterLabel('Organization')).toMatch(/Organization \(2\)/)
  await bo.clearActiveFilterTag(lake)
  expect(await bo.activeFilterTags()).toEqual([north])
  expect(await bo.associationFilterLabel('Organization')).toMatch(/Organization \(1\)/)
})

test('T033 AC10 Clear an organization without losing the selection', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Orion')
  const [t] = await trialsNamed(dsl, token, ['A'])
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  const river = await draftOrganization(dsl, 'Riverside Centre')
  for (const org of [north, lake, river]) await deployedTrial(dsl, org, t)
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  await bo.searchAssociation(token)
  await bo.toggleTrialOption(t, river)
  await bo.filterAssociation('Organization', [north, lake])
  expect((await bo.trialOptions()).map((o) => o.organization).sort()).toEqual([north, lake].sort())
  await bo.clearActiveFilterTag(north)
  expect(await bo.activeFilterTags()).toEqual([lake])
  expect((await bo.trialOptions()).map((o) => o.organization)).toEqual([lake])
  expect((await bo.associationDialog()).selectedCount).toBe(1)
  await bo.clearAllActiveFilterTags()
  expect((await bo.trialOptions()).find((o) => o.organization === river)?.selected).toBe(true)
  expect((await bo.associationDialog()).selectedCount).toBe(1)
})

test('T033 AC11 Ordering and batch loading', async ({ dsl }) => {
  test.setTimeout(1_200_000)
  const bo = dsl.backOffice
  const token = alias('Orion')
  const nums = Array.from({ length: 13 }, (_, i) => String(13 - i).padStart(2, '0'))
  const trials = await trialsNamed(dsl, token, nums)
  const zulu = await draftOrganization(dsl, 'Zulu Hospital')
  const alpha = await draftOrganization(dsl, 'Alpha Clinic')
  for (const t of trials) {
    await deployedTrial(dsl, zulu, t)
    await deployedTrial(dsl, alpha, t)
  }
  const expected = [...trials].sort().flatMap((t) => [`${t}|${alpha}`, `${t}|${zulu}`])
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  await bo.searchAssociation(token)
  const first = await bo.trialOptions()
  expect(first.map((o) => `${o.trial}|${o.organization}`)).toEqual(expected.slice(0, 25))
  await bo.toggleTrialOption(first[0].trial, first[0].organization)
  const load = await bo.scrollAssociationList()
  expect(load.appended).toBe(1)
  expect((await bo.trialOptions()).map((o) => `${o.trial}|${o.organization}`)).toEqual(expected)
  expect((await bo.associationDialog()).paginationControl).toBe(false)
  expect((await bo.associationDialog()).selectedCount).toBe(1)
})

test('T033 AC12 Continue needs a selection', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  expect((await bo.associationDialog()).canContinue).toBe(false)
  await bo.continueAssociation()
  expect((await bo.associationDialog()).step).toBe(1)
})

test('T033 AC13 Configure roles per trial', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Orion')
  const [a, b] = await trialsNamed(dsl, token, ['A', 'B'])
  const org = await draftOrganization(dsl)
  await deployedTrial(dsl, org, a)
  await deployedTrial(dsl, org, b)
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  await bo.searchAssociation(token)
  await bo.toggleTrialOption(a, org)
  await bo.toggleTrialOption(b, org)
  await bo.continueAssociation()
  const rows = await bo.roleRows()
  expect(rows.map((r) => r.name).sort()).toEqual([a, b].sort())
  for (const row of rows) {
    expect(row.organization).toBe(org)
    expect([...row.roleOptions].sort()).toEqual([...ROLES].sort())
  }
  await bo.setRowRoles({ name: a }, ['Prescriber', 'Clinical research associate'])
  const after = await bo.roleRows()
  expect([...after.find((r) => r.name === a)!.roles].sort()).toEqual(['Clinical research associate', 'Prescriber'])
  expect(after.find((r) => r.name === b)!.roles).toEqual([])
})

test('T033 AC14 Apply the roles of one trial to all', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Orion')
  const [a, b, c] = await trialsNamed(dsl, token, ['A', 'B', 'C'])
  const org = await draftOrganization(dsl)
  for (const t of [a, b, c]) await deployedTrial(dsl, org, t)
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  await bo.searchAssociation(token)
  for (const t of [a, b, c]) await bo.toggleTrialOption(t, org)
  await bo.continueAssociation()
  await bo.setRowRoles({ name: c }, ['Clinical research associate'])
  await bo.setRowRoles({ name: a }, ['Prescriber', 'Admin'])
  await bo.applyRolesToAll({ name: a })
  let rows = await bo.roleRows()
  for (const t of [b, c]) expect([...rows.find((r) => r.name === t)!.roles].sort()).toEqual(['Admin', 'Prescriber'])
  await bo.setRowRoles({ name: b }, ['Telemonitoring operator'])
  rows = await bo.roleRows()
  expect(rows.find((r) => r.name === b)!.roles).toEqual(['Telemonitoring operator'])
  expect([...rows.find((r) => r.name === a)!.roles].sort()).toEqual(['Admin', 'Prescriber'])
})

test('T033 AC15 Confirm needs a role per trial', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Orion')
  const [a, b] = await trialsNamed(dsl, token, ['A', 'B'])
  const org = await draftOrganization(dsl)
  await deployedTrial(dsl, org, a)
  await deployedTrial(dsl, org, b)
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  await bo.searchAssociation(token)
  await bo.toggleTrialOption(a, org)
  await bo.toggleTrialOption(b, org)
  await bo.continueAssociation()
  await bo.setRowRoles({ name: a }, ['Admin'])
  const dialog = await bo.associationDialog()
  expect(dialog.canConfirm).toBe(false)
  expect(dialog.missingRoleMessage ?? '').toMatch(/1 trial without a role/i)
  const rows = await bo.roleRows()
  expect(rows.find((r) => r.name === b)?.missingRole).toBe(true)
  expect(rows.find((r) => r.name === a)?.missingRole).toBe(false)
})

test('T033 AC16 Empty state', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await start(dsl, p.email)
  await bo.searchAssociation(alias('Nothing zzqx'))
  expect(await bo.trialOptions()).toEqual([])
  fixed.text.same((await bo.associationDialog()).emptyMessage, 'No clinical trial found for this search.')
})
