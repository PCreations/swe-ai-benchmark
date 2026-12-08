import { test, expect, alias, judgedFrom } from '../fixed'
import { activeOrganization, affiliateToTrials, catalogTrial, deployedTrial, draftOrganization, draftStructure, newPractitioner } from './given'

test('T032 AC1 Grouped by trial, each listing its organizations', async ({ dsl }) => {
  const bo = dsl.backOffice
  const north = await activeOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  const multi = await catalogTrial(dsl, 'CARDINAL-3', { therapeuticArea: 'Psychiatry' })
  const single = await catalogTrial(dsl, 'HALCYON-1')
  await deployedTrial(dsl, north, multi, true)
  await deployedTrial(dsl, lake, multi)
  await deployedTrial(dsl, north, single)
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [
    { trial: multi, organization: north, roles: ['Prescriber'] },
    { trial: multi, organization: lake, roles: ['Admin'] },
    { trial: single, organization: north, roles: ['Telemonitoring operator'] },
  ])
  await bo.openPractitioner(p.email, 'Associated trials')
  const view = await bo.practitionerTrials()
  expect(view.subtitle).toMatch(/\b2\b/)
  expect(view.sections).toHaveLength(2)
  const m = view.sections.find((s) => s.trial === multi)!
  expect(m).toMatchObject({ therapeuticArea: 'Psychiatry', catalogStatus: 'ACTIVE', organizationCount: 2, expanded: true })
  expect(m.rows.find((r) => r.organization === north)).toMatchObject({ status: 'ACTIVE', roles: ['Prescriber'] })
  expect(m.rows.find((r) => r.organization === lake)).toMatchObject({ status: 'DRAFT', roles: ['Admin'] })
  expect(m.rows.every((r) => /^\d{2}\/\d{2}\/\d{4}$/.test(r.affiliationDate))).toBe(true)
  const s = view.sections.find((x) => x.trial === single)!
  expect(s.organizationCount).toBe(1)
  expect(s.rows).toHaveLength(1)
  expect(s.rows[0]).toMatchObject({ organization: north, status: 'DRAFT', roles: ['Telemonitoring operator'] })
  expect((await bo.affiliationRowActions({ view: 'practitioner trials', trial: single, organization: north })).length).toBeGreaterThan(0)
})

test('T032 AC2 The same trial reads differently per organization', async ({ dsl }) => {
  const bo = dsl.backOffice
  const north = await activeOrganization(dsl, 'Northfield Hospital')
  const lake = await activeOrganization(dsl, 'Lakeside Clinic')
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, north, trial, true)
  await deployedTrial(dsl, lake, trial)
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [
    { trial, organization: north, roles: ['Prescriber', 'Admin'] },
    { trial, organization: lake, roles: ['Clinical research associate'] },
  ])
  await bo.openPractitioner(p.email, 'Associated trials')
  const sections = (await bo.practitionerTrials()).sections.filter((s) => s.trial === trial)
  expect(sections).toHaveLength(1)
  expect(sections[0].rows).toHaveLength(2)
  const northRow = sections[0].rows.find((r) => r.organization === north)!
  expect(northRow.status).toBe('ACTIVE')
  expect([...northRow.roles].sort()).toEqual(['Admin', 'Prescriber'])
  expect(sections[0].rows.find((r) => r.organization === lake)).toMatchObject({ status: 'DRAFT', roles: ['Clinical research associate'] })
})

test('T032 AC3 Trials beside structures, never merged', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const unitA = await draftStructure(dsl, org, 'Day hospital')
  const unitB = await draftStructure(dsl, org, 'Consultation unit')
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial)
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [
    { organization: org, structure: unitA, roles: ['Admin'] },
    { organization: org, structure: unitB, roles: ['Admin'] },
  ])
  await affiliateToTrials(dsl, p.email, [{ trial, organization: org, roles: ['Admin'] }])
  await bo.openPractitioner(p.email, 'Associated trials')
  const trials = await bo.practitionerTrials()
  expect((await bo.practitionerSidebar()).items).toEqual(expect.arrayContaining(['Structures', 'Associated trials']))
  expect(trials.subtitle).toMatch(/\b1\b/)
  expect(trials.sections.map((s) => s.trial)).toEqual([trial])
  await bo.openPractitioner(p.email, 'Structures')
  const structures = await bo.practitionerStructures()
  expect(structures.subtitle).toMatch(/\b2\b/)
  expect(structures.sections.map((s) => s.organization)).toEqual([org])
  expect(structures.sections[0].rows.map((r) => r.structure).sort()).toEqual([unitA, unitB].sort())
})

test('T032 AC4 Ordering and batches', async ({ dsl }) => {
  test.setTimeout(1_200_000)
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const token = alias('Trial')
  const trials: string[] = []
  for (let i = 26; i >= 1; i--) {
    const name = `${token} ${String(i).padStart(2, '0')}`
    await dsl.developer.provisionCatalogTrial({ name, therapeuticArea: 'Oncology', dataRegime: 'de-identified data', controlArms: [], status: 'ACTIVE' })
    await deployedTrial(dsl, org, name)
    trials.push(name)
  }
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, trials.map((trial) => ({ trial, organization: org, roles: ['Admin' as const] })))
  const expected = [...trials].sort()
  await bo.openPractitioner(p.email, 'Associated trials')
  const first = await bo.practitionerTrials()
  expect(first.sections.map((s) => s.trial)).toEqual(expected.slice(0, 25))
  expect(first.sections.every((s) => s.rows.length <= 10)).toBe(true)
  expect(first.paginationControl).toBe(false)
  const load = await bo.scrollPractitionerTrials()
  expect(load.appended).toBe(1)
  expect(load.loadingIndicatorShown).toBe(true)
  expect((await bo.practitionerTrials()).sections.map((s) => s.trial)).toEqual(expected)
  expect((await bo.practitionerTrials()).paginationControl).toBe(false)
})

test('T032 AC5 Load more organizations inside a trial section', async ({ dsl }) => {
  test.setTimeout(1_200_000)
  const bo = dsl.backOffice
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  const orgs: string[] = []
  for (let i = 21; i >= 1; i--) {
    const org = await draftOrganization(dsl, `Site ${String(i).padStart(2, '0')}`)
    await deployedTrial(dsl, org, trial)
    orgs.push(org)
  }
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, orgs.map((organization) => ({ trial, organization, roles: ['Admin' as const] })))
  const sorted = [...orgs].sort()
  const section = async () => (await bo.practitionerTrials()).sections.find((s) => s.trial === trial)!
  await bo.openPractitioner(p.email, 'Associated trials')
  let s = await section()
  expect(s.rows.map((r) => r.organization)).toEqual(sorted.slice(0, 10))
  expect(s.loadMoreOffered).toBe(true)
  expect(s.organizationCount).toBe(21)
  await bo.loadMoreInTrialSection(trial)
  s = await section()
  expect(s.rows.map((r) => r.organization)).toEqual(sorted.slice(0, 20))
  expect(s.loadMoreOffered).toBe(true)
  expect(s.organizationCount).toBe(21)
  await bo.loadMoreInTrialSection(trial)
  s = await section()
  expect(s.rows.map((r) => r.organization)).toEqual(sorted)
  expect(s.loadMoreOffered).toBe(false)
  expect(s.organizationCount).toBe(21)
})

test('T032 AC6 Empty state', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await bo.openPractitioner(p.email, 'Associated trials')
  const view = await bo.practitionerTrials()
  expect(view.sections).toEqual([])
  fixed.text.same(view.emptyMessage, 'No trial associated. No clinical trial is yet associated with this practitioner. Associate the first one from the button above.')
})

test('T032 AC7 Open a row', async ({ dsl }) => {
  const bo = dsl.backOffice
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, north, trial)
  await deployedTrial(dsl, lake, trial)
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [
    { trial, organization: north, roles: ['Admin'] },
    { trial, organization: lake, roles: ['Admin'] },
  ])
  await bo.openPractitioner(p.email, 'Associated trials')
  await bo.openAffiliationRow({ view: 'practitioner trials', trial, organization: lake })
  const context = await bo.deployedTrialContext()
  expect(context.trial).toBe(trial)
  expect(context.organization).toBe(lake)
  expect((await bo.location()).page).toBe('deployed trial')
})

test('T032 AC8 Row actions', async ({ dsl }) => {
  judgedFrom('T036')
  const bo = dsl.backOffice
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, north, trial)
  await deployedTrial(dsl, lake, trial)
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [
    { trial, organization: north, roles: ['Admin'] },
    { trial, organization: lake, roles: ['Admin'] },
  ])
  await bo.openPractitioner(p.email, 'Associated trials')
  const lakeRow = { view: 'practitioner trials' as const, trial, organization: lake }
  const labels = (await bo.affiliationRowActions(lakeRow)).map((a) => a.label)
  expect(labels).toEqual(['View the trial', 'Edit roles', 'Dissociate'])
  expect(labels.some((l) => /invit|resend/i.test(l))).toBe(false)
  await bo.pickAffiliationRowAction(lakeRow, 'Edit roles')
  await bo.setEditedRoles(['Prescriber'])
  expect(await bo.saveEditedRoles()).toBeNull()
  const rows = (await bo.practitionerTrials()).sections.find((s) => s.trial === trial)!.rows
  expect(rows.find((r) => r.organization === lake)?.roles).toEqual(['Prescriber'])
  expect(rows.find((r) => r.organization === north)?.roles).toEqual(['Admin'])
  await bo.pickAffiliationRowAction(lakeRow, 'View the trial')
  expect((await bo.deployedTrialContext()).organization).toBe(lake)
})

test('T032 AC9 Collapse and expand independently', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const a = await catalogTrial(dsl, 'ALPHA-1')
  const b = await catalogTrial(dsl, 'BRAVO-2')
  await deployedTrial(dsl, org, a)
  await deployedTrial(dsl, org, b)
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, [
    { trial: a, organization: org, roles: ['Admin'] },
    { trial: b, organization: org, roles: ['Admin'] },
  ])
  await bo.openPractitioner(p.email, 'Associated trials')
  const expanded = async () => Object.fromEntries((await bo.practitionerTrials()).sections.map((s) => [s.trial, s.expanded]))
  expect(await expanded()).toEqual({ [a]: true, [b]: true })
  await bo.toggleTrialSection(a)
  expect(await expanded()).toEqual({ [a]: false, [b]: true })
  expect((await bo.location()).section).toBe('Associated trials')
  await bo.toggleTrialSection(a)
  expect(await expanded()).toEqual({ [a]: true, [b]: true })
  expect((await bo.location()).section).toBe('Associated trials')
})
