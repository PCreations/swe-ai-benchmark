import { test, expect, alias } from '../fixed'
import type { Dsl } from '../dsl'
import { activeOrganization, draftOrganization, fold, newPractitioner, ROLES } from './given'

async function structuresNamed(dsl: Dsl, organization: string, token: string, suffixes: string[]): Promise<string[]> {
  const names: string[] = []
  for (const suffix of suffixes) {
    const name = `${token} ${suffix}`
    expect(await dsl.backOffice.addStructure(organization, name)).toBeNull()
    names.push(name)
  }
  return names
}

async function startFor(dsl: Dsl, email: string) {
  await dsl.backOffice.openPractitioner(email, 'Structures')
  await dsl.backOffice.startStructureAssociation()
}

test('T016 AC1 Associate to one or several structures', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Kestrel')
  const org = await activeOrganization(dsl)
  const [active, draft] = await structuresNamed(dsl, org, token, ['Active', 'Draft'])
  await bo.changeStructureLifecycle(org, active, 'activate')
  const p = await newPractitioner(dsl)
  await bo.openPractitioner(p.email, 'Structures')
  expect((await bo.practitionerSidebar()).itemsWithDot).toContain('Structures')
  await bo.startStructureAssociation()
  await bo.searchAssociation(token)
  await bo.toggleStructureOption(org, active)
  await bo.toggleStructureOption(org, draft)
  await bo.continueAssociation()
  await bo.setRowRoles({ name: active }, ['Prescriber'])
  await bo.setRowRoles({ name: draft }, ['Admin', 'Telemonitoring operator'])
  expect(await bo.confirmAssociation()).toBeNull()
  expect(await bo.notice()).toBeTruthy()
  const rows = (await bo.practitionerStructures()).sections.find((s) => s.organization === org)!.rows
  expect(rows.find((r) => r.structure === active)?.roles).toEqual(['Prescriber'])
  expect([...(rows.find((r) => r.structure === draft)?.roles ?? [])].sort()).toEqual(['Admin', 'Telemonitoring operator'])
  expect((await bo.practitionerSidebar()).itemsWithDot).not.toContain('Structures')
})

test('T016 AC2 Items show structure and organization', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Kestrel')
  const org = await draftOrganization(dsl)
  const [unit] = await structuresNamed(dsl, org, token, ['Unit'])
  const p = await newPractitioner(dsl)
  await startFor(dsl, p.email)
  await bo.searchAssociation(token)
  const options = await bo.structureOptions()
  expect(options).toHaveLength(1)
  expect(options[0]).toMatchObject({ structure: unit, organization: org, selectable: true, selected: false })
})

test('T016 AC3 Select and deselect', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Kestrel')
  const org = await draftOrganization(dsl)
  const [a, b] = await structuresNamed(dsl, org, token, ['Alpha', 'Bravo'])
  const p = await newPractitioner(dsl)
  await startFor(dsl, p.email)
  await bo.searchAssociation(token)
  await bo.toggleStructureOption(org, a)
  expect((await bo.structureOptions()).find((o) => o.structure === a)?.selected).toBe(true)
  expect((await bo.associationDialog()).selectedCount).toBe(1)
  await bo.toggleStructureOption(org, a)
  expect((await bo.structureOptions()).find((o) => o.structure === a)?.selected).toBe(false)
  expect((await bo.associationDialog()).selectedCount).toBe(0)
  await bo.toggleStructureOption(org, a)
  await bo.toggleStructureOption(org, b)
  await bo.searchAssociation(a)
  expect((await bo.structureOptions()).map((o) => o.structure)).toEqual([a])
  expect((await bo.associationDialog()).selectedCount).toBe(2)
  await bo.searchAssociation(token)
  const options = await bo.structureOptions()
  expect(options.find((o) => o.structure === a)?.selected).toBe(true)
  expect(options.find((o) => o.structure === b)?.selected).toBe(true)
})

test('T016 AC4 Already associated', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Kestrel')
  const org = await draftOrganization(dsl)
  const [a, b] = await structuresNamed(dsl, org, token, ['Alpha', 'Bravo'])
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [{ organization: org, structure: a, roles: ['Admin'] }])
  await startFor(dsl, p.email)
  await bo.searchAssociation(token)
  expect((await bo.structureOptions()).find((o) => o.structure === a)).toMatchObject({ alreadyAssociated: true, selected: true, selectable: false })
  expect((await bo.structureOptions()).find((o) => o.structure === b)?.alreadyAssociated).toBe(false)
  const before = (await bo.associationDialog()).selectedCount
  await bo.toggleStructureOption(org, a)
  expect((await bo.associationDialog()).selectedCount).toBe(before)
  expect((await bo.structureOptions()).find((o) => o.structure === a)).toMatchObject({ selected: true, selectable: false })
})

test('T016 AC5 Filter by organization', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Kestrel')
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  const river = await draftOrganization(dsl, 'Riverside Centre')
  const [n] = await structuresNamed(dsl, north, token, ['North unit'])
  const [l] = await structuresNamed(dsl, lake, token, ['Lake unit'])
  await structuresNamed(dsl, river, token, ['River unit'])
  const p = await newPractitioner(dsl)
  await startFor(dsl, p.email)
  await bo.filterAssociation('Organization', [north, lake])
  expect(await bo.associationFilterLabel('Organization')).toMatch(/2/)
  const all = await bo.structureOptions()
  expect(all.every((o) => o.organization === north || o.organization === lake)).toBe(true)
  await bo.searchAssociation(token)
  expect((await bo.structureOptions()).map((o) => o.structure).sort()).toEqual([n, l].sort())
})

test('T016 AC6 Search within the organization filter', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl, 'Ançois Clinic')
  const p = await newPractitioner(dsl)
  await startFor(dsl, p.email)
  await bo.openAssociationFilter('Organization')
  await bo.typeInAssociationFilter('ANCOIS')
  const options = (await bo.associationFilterOptions()).map((o) => o.option)
  expect(options).toContain(org)
  expect(options.every((o) => fold(o).includes('ancois'))).toBe(true)
})

test('T016 AC7 Cancel a pending filter change', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Kestrel')
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  await structuresNamed(dsl, north, token, ['North unit'])
  await structuresNamed(dsl, lake, token, ['Lake unit'])
  const p = await newPractitioner(dsl)
  await startFor(dsl, p.email)
  await bo.searchAssociation(token)
  for (const applied of [[] as string[], [north]]) {
    if (applied.length) await bo.filterAssociation('Organization', applied)
    const label = await bo.associationFilterLabel('Organization')
    const listed = (await bo.structureOptions()).map((o) => o.structure)
    await bo.openAssociationFilter('Organization')
    await bo.typeInAssociationFilter(lake)
    await bo.toggleAssociationFilterOption(lake)
    await bo.cancelAssociationFilter()
    expect(await bo.associationFilterLabel('Organization')).toBe(label)
    expect(await bo.activeFilterTags()).toEqual(applied)
    expect((await bo.structureOptions()).map((o) => o.structure)).toEqual(listed)
  }
})

test('T016 AC8 Active filter displayed', async ({ dsl }) => {
  const bo = dsl.backOffice
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  const p = await newPractitioner(dsl)
  await startFor(dsl, p.email)
  await bo.filterAssociation('Organization', [north, lake])
  expect([...(await bo.activeFilterTags())].sort()).toEqual([north, lake].sort())
  expect(await bo.associationFilterLabel('Organization')).toMatch(/2/)
  await bo.clearActiveFilterTag(north)
  expect(await bo.activeFilterTags()).toEqual([lake])
  expect(await bo.associationFilterLabel('Organization')).toMatch(/1/)
})

test('T016 AC9 Clear the filter keeps the selection', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Kestrel')
  const north = await draftOrganization(dsl, 'Northfield Hospital')
  const lake = await draftOrganization(dsl, 'Lakeside Clinic')
  const river = await draftOrganization(dsl, 'Riverside Centre')
  const [n] = await structuresNamed(dsl, north, token, ['North unit'])
  const [l] = await structuresNamed(dsl, lake, token, ['Lake unit'])
  const [r] = await structuresNamed(dsl, river, token, ['River unit'])
  const p = await newPractitioner(dsl)
  await startFor(dsl, p.email)
  await bo.searchAssociation(token)
  await bo.toggleStructureOption(river, r)
  await bo.toggleStructureOption(north, n)
  await bo.filterAssociation('Organization', [north, lake])
  expect((await bo.structureOptions()).map((o) => o.structure).sort()).toEqual([n, l].sort())
  expect((await bo.associationDialog()).selectedCount).toBe(2)
  await bo.clearActiveFilterTag(north)
  expect(await bo.activeFilterTags()).toEqual([lake])
  expect((await bo.structureOptions()).map((o) => o.structure)).toEqual([l])
  expect((await bo.associationDialog()).selectedCount).toBe(2)
  await bo.clearAllActiveFilterTags()
  expect(await bo.activeFilterTags()).toEqual([])
  const options = await bo.structureOptions()
  expect(options.map((o) => o.structure).sort()).toEqual([n, l, r].sort())
  expect(options.filter((o) => o.selected).map((o) => o.structure).sort()).toEqual([n, r].sort())
  expect((await bo.associationDialog()).selectedCount).toBe(2)
})

test('T016 AC10 Ordering and batches', async ({ dsl }) => {
  test.setTimeout(900_000)
  const bo = dsl.backOffice
  const token = alias('Kestrel')
  const zulu = await draftOrganization(dsl, 'Zulu Hospital')
  const alpha = await draftOrganization(dsl, 'Alpha Clinic')
  const nums = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => String(to - i).padStart(2, '0'))
  const zs = await structuresNamed(dsl, zulu, token, nums(1, 13))
  const as = await structuresNamed(dsl, alpha, token, nums(14, 26))
  const expected = [...as.sort(), ...zs.sort()]
  const p = await newPractitioner(dsl)
  await startFor(dsl, p.email)
  await bo.searchAssociation(token)
  const first = await bo.structureOptions()
  expect(first.map((o) => o.structure)).toEqual(expected.slice(0, 25))
  await bo.toggleStructureOption(alpha, as[0])
  const load = await bo.scrollAssociationList()
  expect(load.appended).toBe(1)
  expect(load.loadingIndicatorShown).toBe(true)
  expect((await bo.structureOptions()).map((o) => o.structure)).toEqual(expected)
  expect((await bo.associationDialog()).paginationControl).toBe(false)
  expect((await bo.associationDialog()).selectedCount).toBe(1)
  expect((await bo.structureOptions()).find((o) => o.structure === as[0])?.selected).toBe(true)
})

test('T016 AC11 Continue gated by a selection', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await startFor(dsl, p.email)
  expect((await bo.associationDialog()).canContinue).toBe(false)
  await bo.continueAssociation()
  expect((await bo.associationDialog()).step).toBe(1)
})

test('T016 AC12 Roles per structure', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Kestrel')
  const org = await draftOrganization(dsl)
  const [a, b] = await structuresNamed(dsl, org, token, ['Alpha', 'Bravo'])
  const p = await newPractitioner(dsl)
  await startFor(dsl, p.email)
  await bo.searchAssociation(token)
  await bo.toggleStructureOption(org, a)
  await bo.toggleStructureOption(org, b)
  await bo.continueAssociation()
  const rows = await bo.roleRows()
  expect(rows.map((r) => r.name).sort()).toEqual([a, b].sort())
  for (const row of rows) expect([...row.roleOptions].sort()).toEqual([...ROLES].sort())
  await bo.setRowRoles({ name: a }, ['Prescriber', 'Admin'])
  let after = await bo.roleRows()
  expect([...after.find((r) => r.name === a)!.roles].sort()).toEqual(['Admin', 'Prescriber'])
  expect(after.find((r) => r.name === b)!.roles).toEqual([])
  await bo.setRowRoles({ name: a }, ['Admin'])
  after = await bo.roleRows()
  expect(after.find((r) => r.name === a)!.roles).toEqual(['Admin'])
  expect(after.find((r) => r.name === b)!.roles).toEqual([])
})

test('T016 AC13 Apply to all', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Kestrel')
  const org = await draftOrganization(dsl)
  const [a, b, c] = await structuresNamed(dsl, org, token, ['Alpha', 'Bravo', 'Charlie'])
  const p = await newPractitioner(dsl)
  await startFor(dsl, p.email)
  await bo.searchAssociation(token)
  for (const s of [a, b, c]) await bo.toggleStructureOption(org, s)
  await bo.continueAssociation()
  await bo.setRowRoles({ name: b }, ['Clinical research associate'])
  await bo.setRowRoles({ name: a }, ['Prescriber', 'Telemonitoring operator'])
  await bo.applyRolesToAll({ name: a })
  let rows = await bo.roleRows()
  for (const s of [b, c]) expect([...rows.find((r) => r.name === s)!.roles].sort()).toEqual(['Prescriber', 'Telemonitoring operator'])
  await bo.setRowRoles({ name: b }, ['Admin'])
  rows = await bo.roleRows()
  expect(rows.find((r) => r.name === b)!.roles).toEqual(['Admin'])
  expect([...rows.find((r) => r.name === a)!.roles].sort()).toEqual(['Prescriber', 'Telemonitoring operator'])
})

test('T016 AC14 Confirm gated by a role per structure', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Kestrel')
  const org = await draftOrganization(dsl)
  const [a, b] = await structuresNamed(dsl, org, token, ['Alpha', 'Bravo'])
  const p = await newPractitioner(dsl)
  await startFor(dsl, p.email)
  await bo.searchAssociation(token)
  await bo.toggleStructureOption(org, a)
  await bo.toggleStructureOption(org, b)
  await bo.continueAssociation()
  await bo.setRowRoles({ name: a }, ['Admin'])
  const dialog = await bo.associationDialog()
  expect(dialog.canConfirm).toBe(false)
  const rows = await bo.roleRows()
  expect(rows.find((r) => r.name === b)?.missingRole).toBe(true)
  expect(rows.find((r) => r.name === a)?.missingRole).toBe(false)
  expect(dialog.missingRoleMessage ?? '').toMatch(/at least one role is required/i)
})

test('T016 AC15 Empty search result', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await startFor(dsl, p.email)
  await bo.searchAssociation(alias('Nonexistent structure zzqx'))
  expect(await bo.structureOptions()).toEqual([])
  expect((await bo.associationDialog()).emptyMessage).toBeTruthy()
})

test('T016 AC16 A structure with an affiliated practitioner cannot be deleted (T009)', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Kestrel')
  const org = await draftOrganization(dsl)
  const [unit] = await structuresNamed(dsl, org, token, ['Unit'])
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, [{ organization: org, structure: unit, roles: ['Admin'] }])
  await bo.openStructure(org, unit)
  const del = (await bo.structureLifecycle()).find((a) => a.action === 'delete')
  expect(del?.enabled ?? false).toBe(false)
  expect(del?.explanation ?? '').toMatch(/dissociat/i)
})
