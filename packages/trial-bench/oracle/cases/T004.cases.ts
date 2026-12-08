import { test, expect, alias } from '../fixed'

test('T004 AC1 List with default sorting', async ({ dsl }) => {
  const bo = dsl.backOffice
  const zephyr = alias('Zephyr Clinic')
  const alder = alias('Alder Clinic')
  const maple = alias('Maple Clinic')
  for (const name of [zephyr, alder, maple]) {
    await bo.openOrganizationsList()
    expect(await bo.addOrganization(name)).toBeNull()
  }
  await bo.openOrganizationsList()
  const view = await bo.organizationsList()
  expect(view.columns).toEqual(['Name', 'Status', 'Country', 'Group'])
  expect(view.canAdd).toBe(true)
  const rows = await bo.allOrganizationRows()
  const mine = rows.filter((r) => [zephyr, alder, maple].includes(r.name))
  expect(mine.map((r) => r.name)).toEqual([alder, maple, zephyr])
  expect(mine.every((r) => r.status === 'DRAFT' && r.country === 'France' && r.group === '')).toBe(true)
})

test('T004 AC2 Open an organization', async ({ dsl }) => {
  const bo = dsl.backOffice
  const name = alias('Northfield Hospital')
  await bo.openOrganizationsList()
  expect(await bo.addOrganization(name)).toBeNull()
  await bo.findOrganizationRow(name)
  await bo.openOrganizationFromList(name)
  const here = await bo.location()
  expect(here.page).toBe('organization')
  expect(here.organization).toBe(name)
  expect(here.section).toBe('General')
})

// not observable: T004 AC3 (Empty state) - it needs a platform with no organization, while scenarios share one platform

test('T004 AC4 Load more on scroll', async ({ dsl }) => {
  test.setTimeout(600_000)
  const bo = dsl.backOffice
  const names: string[] = []
  for (let i = 0; i < 26; i++) {
    const name = alias('Batch Clinic')
    names.push(name)
    await bo.openOrganizationsList()
    expect(await bo.addOrganization(name)).toBeNull()
  }
  await bo.openOrganizationsList()
  const first = await bo.organizationsList()
  expect(first.rows).toHaveLength(25)
  expect(first.paginationControl).toBe(false)
  const load = await bo.scrollOrganizationsList()
  expect(load.appended).toBeGreaterThan(0)
  expect(load.appended).toBeLessThanOrEqual(25)
  expect(load.loadingIndicatorShown).toBe(true)
  let done = load.allLoaded
  while (!done) done = (await bo.scrollOrganizationsList()).allLoaded
  const all = await bo.organizationsList()
  expect(all.paginationControl).toBe(false)
  for (const name of names) expect(all.rows.map((r) => r.name)).toContain(name)
})
