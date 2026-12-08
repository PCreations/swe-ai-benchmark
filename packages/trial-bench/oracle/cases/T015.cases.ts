import { test, expect, judgedFrom } from '../fixed'
import { activeOrganization, activeStructure, draftOrganization, draftStructure, newPractitioner } from './given'

test('T015 AC1 Grouped display', async ({ dsl }) => {
  judgedFrom('T016')
  const bo = dsl.backOffice
  const north = await activeOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  const day = await activeStructure(dsl, north, 'Day hospital')
  const consult = await draftStructure(dsl, north, 'Consultation unit')
  const lakeUnit = await draftStructure(dsl, lake, 'Oncology unit')
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [
    { organization: north, structure: day, roles: ['Prescriber', 'Admin'] },
    { organization: north, structure: consult, roles: ['Telemonitoring operator'] },
    { organization: lake, structure: lakeUnit, roles: ['Clinical research associate'] },
  ])
  await bo.openPractitioner(p.email, 'Structures')
  const view = await bo.practitionerStructures()
  expect(view.subtitle).toMatch(/\b3\b/)
  const northSection = view.sections.find((s) => s.organization === north)!
  const lakeSection = view.sections.find((s) => s.organization === lake)!
  expect(view.sections).toHaveLength(2)
  expect(northSection.structureCount).toBe(2)
  expect(northSection.organizationStatus).toBe('ACTIVE')
  expect(lakeSection.structureCount).toBe(1)
  expect(lakeSection.organizationStatus).toBe('DRAFT')
  const dayRow = northSection.rows.find((r) => r.structure === day)!
  expect(dayRow.status).toBe('ACTIVE')
  expect([...dayRow.roles].sort()).toEqual(['Admin', 'Prescriber'])
  expect(dayRow.affiliationDate).toMatch(/^\d{2}\/\d{2}\/\d{4}$/)
  expect(northSection.rows.find((r) => r.structure === consult)?.status).toBe('DRAFT')
  expect(lakeSection.rows[0]).toMatchObject({ structure: lakeUnit, status: 'DRAFT', roles: ['Clinical research associate'] })
  expect((await bo.affiliationRowActions({ view: 'practitioner structures', organization: lake, structure: lakeUnit })).length).toBeGreaterThan(0)
})

test('T015 AC2 Ordering and batches', async ({ dsl }) => {
  judgedFrom('T016')
  test.setTimeout(900_000)
  const bo = dsl.backOffice
  const items: { organization: string; structure: string; roles: ['Admin'] }[] = []
  for (let i = 26; i >= 1; i--) {
    const organization = await draftOrganization(dsl, `Org ${String(i).padStart(2, '0')}`)
    items.push({ organization, structure: await draftStructure(dsl, organization, 'Unit'), roles: ['Admin'] })
  }
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, items)
  const expected = items.map((i) => i.organization).sort()
  await bo.openPractitioner(p.email, 'Structures')
  const first = await bo.practitionerStructures()
  expect(first.sections.map((s) => s.organization)).toEqual(expected.slice(0, 25))
  expect(first.sections.every((s) => s.rows.length <= 10)).toBe(true)
  expect(first.paginationControl).toBe(false)
  const load = await bo.scrollPractitionerStructures()
  expect(load.appended).toBe(1)
  expect(load.loadingIndicatorShown).toBe(true)
  const all = await bo.practitionerStructures()
  expect(all.sections.map((s) => s.organization)).toEqual(expected)
  expect(all.paginationControl).toBe(false)
})

test('T015 AC3 Load more inside a section', async ({ dsl }) => {
  judgedFrom('T016')
  test.setTimeout(900_000)
  const bo = dsl.backOffice
  const big = await draftOrganization(dsl, 'Big Hospital')
  const small = await draftOrganization(dsl, 'Small Clinic')
  const units: string[] = []
  for (let i = 21; i >= 1; i--) units.push(await draftStructure(dsl, big, `Unit ${String(i).padStart(2, '0')}`))
  const lone = await draftStructure(dsl, small, 'Lone unit')
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [
    ...units.map((structure) => ({ organization: big, structure, roles: ['Admin' as const] })),
    { organization: small, structure: lone, roles: ['Admin'] },
  ])
  const sorted = [...units].sort()
  const section = async (org: string) => (await bo.practitionerStructures()).sections.find((s) => s.organization === org)!
  await bo.openPractitioner(p.email, 'Structures')
  let s = await section(big)
  expect(s.rows.map((r) => r.structure)).toEqual(sorted.slice(0, 10))
  expect(s.loadMoreOffered).toBe(true)
  expect(s.structureCount).toBe(21)
  await bo.loadMoreInStructureSection(big)
  s = await section(big)
  expect(s.rows.map((r) => r.structure)).toEqual(sorted.slice(0, 20))
  expect(s.loadMoreOffered).toBe(true)
  expect(s.structureCount).toBe(21)
  expect((await section(small)).rows.map((r) => r.structure)).toEqual([lone])
  await bo.loadMoreInStructureSection(big)
  s = await section(big)
  expect(s.rows.map((r) => r.structure)).toEqual(sorted)
  expect(s.loadMoreOffered).toBe(false)
  expect(s.structureCount).toBe(21)
  expect((await section(small)).rows.map((r) => r.structure)).toEqual([lone])
})

test('T015 AC4 Empty state', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await bo.openPractitioner(p.email, 'Structures')
  const view = await bo.practitionerStructures()
  expect(view.sections).toEqual([])
  expect(view.emptyMessage ?? '').toMatch(/associat/i)
})

test('T015 AC5 Open a structure from a row', async ({ dsl }) => {
  judgedFrom('T016')
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const unit = await draftStructure(dsl, org)
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [{ organization: org, structure: unit, roles: ['Admin'] }])
  await bo.openPractitioner(p.email, 'Structures')
  await bo.openAffiliationRow({ view: 'practitioner structures', organization: org, structure: unit })
  const here = await bo.location()
  expect(here.page).toBe('structure')
  expect(here.organization).toBe(org)
  expect(here.structure).toBe(unit)
  expect(here.section).toBe('General')
})

test('T015 AC6 Per-row menu', async ({ dsl }) => {
  judgedFrom('T019')
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const unit = await draftStructure(dsl, org)
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [{ organization: org, structure: unit, roles: ['Admin'] }])
  await bo.openPractitioner(p.email, 'Structures')
  const labels = (await bo.affiliationRowActions({ view: 'practitioner structures', organization: org, structure: unit })).map((a) => a.label)
  expect(labels).toEqual(['View the structure', 'Edit roles', 'Dissociate'])
  expect(labels.some((l) => /invit|resend/i.test(l))).toBe(false)
})

test('T015 AC7 Collapse and expand', async ({ dsl }) => {
  judgedFrom('T016')
  const bo = dsl.backOffice
  const a = await draftOrganization(dsl, 'Alder Clinic')
  const b = await draftOrganization(dsl, 'Birch Clinic')
  const ua = await draftStructure(dsl, a)
  const ub = await draftStructure(dsl, b)
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [
    { organization: a, structure: ua, roles: ['Admin'] },
    { organization: b, structure: ub, roles: ['Admin'] },
  ])
  await bo.openPractitioner(p.email, 'Structures')
  const expanded = async () => Object.fromEntries((await bo.practitionerStructures()).sections.map((s) => [s.organization, s.expanded]))
  expect(await expanded()).toEqual({ [a]: true, [b]: true })
  await bo.toggleStructureSection(a)
  expect(await expanded()).toEqual({ [a]: false, [b]: true })
  expect((await bo.location()).section).toBe('Structures')
  expect((await bo.location()).practitioner).toBe(p.email)
  await bo.toggleStructureSection(a)
  expect(await expanded()).toEqual({ [a]: true, [b]: true })
  expect((await bo.location()).section).toBe('Structures')
})

test('T015 AC8 Open the organization', async ({ dsl }) => {
  judgedFrom('T016')
  const bo = dsl.backOffice
  const a = await draftOrganization(dsl, 'Alder Clinic')
  const b = await draftOrganization(dsl, 'Birch Clinic')
  const ua = await draftStructure(dsl, a)
  const ub = await draftStructure(dsl, b)
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [
    { organization: a, structure: ua, roles: ['Admin'] },
    { organization: b, structure: ub, roles: ['Admin'] },
  ])
  await bo.openPractitioner(p.email, 'Structures')
  await bo.openOrganizationFromSection(b)
  const here = await bo.location()
  expect(here.page).toBe('organization')
  expect(here.organization).toBe(b)
  expect(here.section).toBe('General')
  await bo.leave('back')
  expect((await bo.practitionerStructures()).sections.find((s) => s.organization === b)?.expanded).toBe(true)
})
