import { test, expect, alias, aliasEmail } from '../fixed'
import type { Dsl } from '../dsl'
import { activeOrganization, catalogTrial, deployedTrial, draftOrganization, ROLES } from './given'

async function members(dsl: Dsl, token: string, count: number, nationalIdentifier?: string) {
  const list: { email: string; lastName: string }[] = []
  for (let i = count; i >= 1; i--) {
    const lastName = `${token} ${String(i).padStart(2, '0')}`
    const email = aliasEmail('member')
    await dsl.backOffice.openPractitionersList()
    expect(
      await dsl.backOffice.addPractitioner({ lastName, firstName: 'Ana', loginEmail: email, favoriteLanguage: 'French (France)', ...(nationalIdentifier && i === 1 ? { country: 'France', nationalIdentifier } : {}) }),
    ).toBeNull()
    list.push({ email, lastName })
  }
  return list.reverse()
}

async function trialIn(dsl: Dsl) {
  const org = await draftOrganization(dsl)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial)
  return { org, trial }
}

async function start(dsl: Dsl, org: string, trial: string) {
  await dsl.backOffice.openTrialMembers(org, trial)
  await dsl.backOffice.startPractitionerAssociation()
}

test('T031 AC1 Associate one or several practitioners', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Member')
  const [a, b] = await members(dsl, token, 2)
  const { org, trial } = await trialIn(dsl)
  await start(dsl, org, trial)
  await bo.searchAssociation(token)
  await bo.togglePractitionerOption(a.email)
  await bo.togglePractitionerOption(b.email)
  await bo.continueAssociation()
  await bo.setRowRoles({ name: a.lastName }, ['Prescriber'])
  await bo.setRowRoles({ name: b.lastName }, ['Admin', 'Clinical research associate'])
  expect(await bo.confirmAssociation()).toBeNull()
  expect(await bo.notice()).toBeTruthy()
  const rows = (await bo.trialMembers()).rows
  expect(rows.find((r) => r.email === a.email)?.roles).toEqual(['Prescriber'])
  expect([...(rows.find((r) => r.email === b.email)?.roles ?? [])].sort()).toEqual(['Admin', 'Clinical research associate'])
})

test('T031 AC2 Items show name, email, national identifier', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Member')
  const [withId, without] = await members(dsl, token, 2, '12345678901')
  const { org, trial } = await trialIn(dsl)
  await start(dsl, org, trial)
  await bo.searchAssociation(token)
  const options = await bo.practitionerOptions()
  expect(options.find((o) => o.email === withId.email)).toMatchObject({ nationalIdentifier: '12345678901', selectable: true })
  expect(options.find((o) => o.email === withId.email)?.fullName).toContain(withId.lastName)
  expect(options.find((o) => o.email === without.email)).toMatchObject({ nationalIdentifier: '', selectable: true })
})

test('T031 AC3 Select and deselect', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Member')
  const [a, b] = await members(dsl, token, 2)
  const { org, trial } = await trialIn(dsl)
  await start(dsl, org, trial)
  await bo.searchAssociation(token)
  await bo.togglePractitionerOption(a.email)
  expect((await bo.practitionerOptions()).find((o) => o.email === a.email)?.selected).toBe(true)
  expect((await bo.associationDialog()).selectedCount).toBe(1)
  await bo.togglePractitionerOption(a.email)
  expect((await bo.practitionerOptions()).find((o) => o.email === a.email)?.selected).toBe(false)
  expect((await bo.associationDialog()).selectedCount).toBe(0)
  await bo.togglePractitionerOption(a.email)
  await bo.togglePractitionerOption(b.email)
  expect((await bo.associationDialog()).counter).toMatch(/2 practitioners selected/i)
  await bo.searchAssociation(a.email)
  expect((await bo.practitionerOptions()).map((o) => o.email)).toEqual([a.email])
  expect((await bo.associationDialog()).selectedCount).toBe(2)
  await bo.searchAssociation(token)
  const options = await bo.practitionerOptions()
  expect(options.find((o) => o.email === b.email)?.selected).toBe(true)
  expect(options.find((o) => o.email === a.email)?.selected).toBe(true)
})

test('T031 AC4 Already associated', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Member')
  const [a, b] = await members(dsl, token, 2)
  const { org, trial } = await trialIn(dsl)
  await bo.associatePractitioners(org, trial, [{ email: a.email, roles: ['Admin'] }])
  await start(dsl, org, trial)
  await bo.searchAssociation(token)
  expect((await bo.practitionerOptions()).find((o) => o.email === a.email)).toMatchObject({ alreadyAssociated: true, selected: true, selectable: false })
  expect((await bo.practitionerOptions()).find((o) => o.email === b.email)?.alreadyAssociated).toBe(false)
  const before = (await bo.associationDialog()).selectedCount
  await bo.togglePractitionerOption(a.email)
  expect((await bo.associationDialog()).selectedCount).toBe(before)
})

test('T031 AC5 Ordering and batches', async ({ dsl }) => {
  test.setTimeout(900_000)
  const bo = dsl.backOffice
  const token = alias('Member')
  const list = await members(dsl, token, 26)
  const { org, trial } = await trialIn(dsl)
  await start(dsl, org, trial)
  await bo.searchAssociation(token)
  const first = await bo.practitionerOptions()
  expect(first.map((o) => o.email)).toEqual(list.slice(0, 25).map((m) => m.email))
  await bo.togglePractitionerOption(list[0].email)
  const load = await bo.scrollAssociationList()
  expect(load.appended).toBe(1)
  expect(load.loadingIndicatorShown).toBe(true)
  expect((await bo.practitionerOptions()).map((o) => o.email)).toEqual(list.map((m) => m.email))
  expect((await bo.associationDialog()).paginationControl).toBe(false)
  expect((await bo.associationDialog()).selectedCount).toBe(1)
  await bo.clearAssociationSearch()
  const unfiltered = await bo.practitionerOptions()
  expect(unfiltered.length).toBe(25)
  expect((await bo.associationDialog()).selectedCount).toBe(1)
})

test('T031 AC6 Continue gated', async ({ dsl }) => {
  const bo = dsl.backOffice
  const { org, trial } = await trialIn(dsl)
  await start(dsl, org, trial)
  expect((await bo.associationDialog()).canContinue).toBe(false)
  await bo.continueAssociation()
  expect((await bo.associationDialog()).step).toBe(1)
})

test('T031 AC7 Roles per practitioner', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Member')
  const [a, b] = await members(dsl, token, 2)
  const { org, trial } = await trialIn(dsl)
  await start(dsl, org, trial)
  await bo.searchAssociation(token)
  await bo.togglePractitionerOption(a.email)
  await bo.togglePractitionerOption(b.email)
  await bo.continueAssociation()
  const rows = await bo.roleRows()
  expect(rows).toHaveLength(2)
  expect(rows.some((r) => r.name.includes(a.lastName))).toBe(true)
  expect(rows.some((r) => r.name.includes(b.lastName))).toBe(true)
  for (const row of rows) expect([...row.roleOptions].sort()).toEqual([...ROLES].sort())
  await bo.setRowRoles({ name: a.lastName }, ['Prescriber', 'Admin'])
  let after = await bo.roleRows()
  expect([...after.find((r) => r.name.includes(a.lastName))!.roles].sort()).toEqual(['Admin', 'Prescriber'])
  expect(after.find((r) => r.name.includes(b.lastName))!.roles).toEqual([])
  await bo.setRowRoles({ name: a.lastName }, ['Admin'])
  after = await bo.roleRows()
  expect(after.find((r) => r.name.includes(a.lastName))!.roles).toEqual(['Admin'])
})

test('T031 AC8 Apply to all', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Member')
  const [a, b, c] = await members(dsl, token, 3)
  const { org, trial } = await trialIn(dsl)
  await start(dsl, org, trial)
  await bo.searchAssociation(token)
  for (const m of [a, b, c]) await bo.togglePractitionerOption(m.email)
  await bo.continueAssociation()
  await bo.setRowRoles({ name: b.lastName }, ['Clinical research associate'])
  await bo.setRowRoles({ name: a.lastName }, ['Prescriber', 'Telemonitoring operator'])
  await bo.applyRolesToAll({ name: a.lastName })
  let rows = await bo.roleRows()
  for (const m of [b, c]) expect([...rows.find((r) => r.name.includes(m.lastName))!.roles].sort()).toEqual(['Prescriber', 'Telemonitoring operator'])
  await bo.setRowRoles({ name: c.lastName }, ['Admin'])
  rows = await bo.roleRows()
  expect(rows.find((r) => r.name.includes(c.lastName))!.roles).toEqual(['Admin'])
  expect([...rows.find((r) => r.name.includes(a.lastName))!.roles].sort()).toEqual(['Prescriber', 'Telemonitoring operator'])
})

test('T031 AC9 Confirm gated by a role per practitioner', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Member')
  const [a, b] = await members(dsl, token, 2)
  const { org, trial } = await trialIn(dsl)
  await start(dsl, org, trial)
  await bo.searchAssociation(token)
  await bo.togglePractitionerOption(a.email)
  await bo.togglePractitionerOption(b.email)
  await bo.continueAssociation()
  await bo.setRowRoles({ name: a.lastName }, ['Admin'])
  const dialog = await bo.associationDialog()
  expect(dialog.canConfirm).toBe(false)
  const rows = await bo.roleRows()
  expect(rows.find((r) => r.name.includes(b.lastName))?.missingRole).toBe(true)
  expect(rows.find((r) => r.name.includes(a.lastName))?.missingRole).toBe(false)
  expect(dialog.missingRoleMessage ?? '').toMatch(/1 practitioners? without a role/i)
})

test('T031 AC10 Empty search', async ({ dsl }) => {
  const bo = dsl.backOffice
  const { org, trial } = await trialIn(dsl)
  await start(dsl, org, trial)
  await bo.searchAssociation(alias('Nobody zzqx'))
  expect(await bo.practitionerOptions()).toEqual([])
  expect((await bo.associationDialog()).emptyMessage).toBeTruthy()
})

test('T031 AC11 A DRAFT trial can be staffed', async ({ dsl }) => {
  const bo = dsl.backOffice
  const token = alias('Member')
  const [a] = await members(dsl, token, 1)
  const org = await activeOrganization(dsl)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial)
  await bo.openDeployedTrial(org, trial)
  expect((await bo.deployedTrialContext()).status).toBe('DRAFT')
  await bo.openTrialMembers(org, trial)
  expect((await bo.trialMembers()).canAssociate).toBe(true)
  await bo.startPractitionerAssociation()
  await bo.searchAssociation(token)
  await bo.togglePractitionerOption(a.email)
  await bo.continueAssociation()
  await bo.setRowRoles({ name: a.lastName }, ['Prescriber'])
  expect(await bo.confirmAssociation()).toBeNull()
  expect((await bo.trialMembers()).rows.find((r) => r.email === a.email)?.roles).toEqual(['Prescriber'])
  await bo.openPractitioner(a.email, 'General')
  const card = await bo.inviteCard()
  expect(card?.enabled).toBe(false)
})
