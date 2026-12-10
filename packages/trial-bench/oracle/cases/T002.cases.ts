import { test, expect, alias, judgedFrom } from '../fixed'
import { draftOrganization } from './given'

test('T002 AC1 See all fields with mandatory indicators', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'General')
  let general = await bo.organizationGeneral()
  expect(general.fieldOrder).toEqual(['Name', 'National ID', 'Country', 'Timezone', 'Establishment Type', 'Group'])
  expect(general.flagged).toEqual([])
  expect(general.generalTabFlagged).toBe(false)
  await bo.editOrganizationGeneral({ name: '' })
  general = await bo.organizationGeneral()
  expect(general.flagged).toEqual(['Name'])
  expect(general.generalTabFlagged).toBe(true)
  await bo.editOrganizationGeneral({ name: org })
  general = await bo.organizationGeneral()
  expect(general.flagged).toEqual([])
  expect(general.generalTabFlagged).toBe(false)
})

test('T002 AC2 Filling a mandatory field clears its indicator', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const renamed = alias('Northfield General Hospital')
  await bo.openOrganization(org, 'General')
  await bo.editOrganizationGeneral({ name: '' })
  expect((await bo.organizationGeneral()).flagged).toContain('Name')
  await bo.editOrganizationGeneral({ name: renamed })
  expect(await bo.saveOrganizationGeneral()).toBeNull()
  const general = await bo.organizationGeneral()
  expect(general.flagged).not.toContain('Name')
  expect(general.generalTabFlagged).toBe(false)
})

test('T002 AC3 Optional fields can stay empty', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'General')
  await bo.editOrganizationGeneral({ timezone: 'Europe/London' })
  expect(await bo.saveOrganizationGeneral()).toBeNull()
  const general = await bo.organizationGeneral()
  expect(general.values.establishmentType).toBe('')
  expect(general.values.group).toBe('')
  expect(general.flagged).toEqual([])
  expect(general.generalTabFlagged).toBe(false)
})

test('T002 AC3 Optional fields can stay empty (complete for activation)', async ({ dsl }) => {
  judgedFrom('T003')
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'General')
  await bo.editOrganizationGeneral({ timezone: 'Europe/London' })
  expect(await bo.saveOrganizationGeneral()).toBeNull()
  const general = await bo.organizationGeneral()
  expect(general.values.establishmentType).toBe('')
  expect(general.values.group).toBe('')
  expect((await bo.organizationLifecycle()).find((a) => a.action === 'activate')?.enabled).toBe(true)
})

test('T002 AC4 Cannot empty a filled mandatory field', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'General')
  await bo.editOrganizationGeneral({ name: '' })
  expect(await bo.saveOrganizationGeneral()).toBeTruthy()
  await bo.reload()
  expect((await bo.organizationGeneral()).values.name).toBe(org)
})

test('T002 AC5 No auto-save', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'General')
  const saved = (await bo.organizationGeneral()).values
  await bo.editOrganizationGeneral({ name: alias('Unsaved Name'), country: 'Germany', timezone: 'Europe/Berlin' })
  await bo.reload()
  expect((await bo.organizationGeneral()).values).toEqual(saved)
})

test('T002 AC6 Save disabled without change', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'General')
  expect((await bo.organizationGeneral()).canSave).toBe(false)
  await bo.editOrganizationGeneral({ establishmentType: 'CHU' })
  expect((await bo.organizationGeneral()).canSave).toBe(true)
  expect(await bo.saveOrganizationGeneral()).toBeNull()
  expect((await bo.organizationGeneral()).canSave).toBe(false)
})

test('T002 AC7 Warning when leaving with unsaved changes', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await draftOrganization(dsl, 'Lakeside Clinic')
  for (const means of ['another item', 'back'] as const) {
    await bo.openOrganization(org, 'General')
    const changed = alias('Pending Name')
    await bo.editOrganizationGeneral({ name: changed })
    const prompt = await bo.leave(means)
    expect(prompt.prompted).toBe(true)
    expect(prompt.choices.some((c) => /discard/i.test(c))).toBe(true)
    expect(prompt.choices.some((c) => /keep editing/i.test(c))).toBe(true)
    await bo.answerLeavePrompt('stay')
    expect((await bo.location()).organization).toBe(org)
    expect((await bo.location()).section).toBe('General')
    expect((await bo.organizationGeneral()).values.name).toBe(changed)
    await bo.leave(means)
    await bo.answerLeavePrompt('discard')
    const after = await bo.location()
    expect(after.organization === org && after.section === 'General').toBe(false)
    await bo.openOrganization(org, 'General')
    expect((await bo.organizationGeneral()).values.name).toBe(org)
  }
  await bo.openOrganization(org, 'General')
  const changed = alias('Pending Name')
  await bo.editOrganizationGeneral({ name: changed })
  expect((await bo.leave('reload')).prompted).toBe(true)
  await bo.answerLeavePrompt('stay')
  expect((await bo.organizationGeneral()).values.name).toBe(changed)
  await bo.leave('reload')
  await bo.answerLeavePrompt('discard')
  expect((await bo.organizationGeneral()).values.name).toBe(org)
})

test('T002 AC7 Warning when leaving with unsaved changes (another section)', async ({ dsl }) => {
  judgedFrom('T026')  // an organization gets sections beside General (Structures, Clinical trials) with T026
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'General')
  const changed = alias('Pending Name')
  await bo.editOrganizationGeneral({ name: changed })
  const prompt = await bo.leave('another section')
  expect(prompt.prompted).toBe(true)
  expect(prompt.choices.some((c) => /discard/i.test(c))).toBe(true)
  expect(prompt.choices.some((c) => /keep editing/i.test(c))).toBe(true)
  await bo.answerLeavePrompt('stay')
  expect((await bo.location()).section).toBe('General')
  expect((await bo.organizationGeneral()).values.name).toBe(changed)
  await bo.leave('another section')
  await bo.answerLeavePrompt('discard')
  expect((await bo.location()).section).not.toBe('General')
  await bo.openOrganization(org, 'General')
  expect((await bo.organizationGeneral()).values.name).toBe(org)
})

test('T002 AC8 National ID adapts to the country', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  await bo.openOrganization(org, 'General')
  expect((await bo.organizationGeneral()).values.country).toBe('France')
  expect((await bo.organizationGeneral()).nationalIdEntries).toEqual(['Legal entity ID', 'Geographic site ID'])
  await bo.editOrganizationGeneral({ country: 'Germany' })
  expect((await bo.organizationGeneral()).nationalIdEntries).toHaveLength(1)
})

test('T002 AC9 Group allows adding a value live', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const other = await draftOrganization(dsl, 'Lakeside Clinic')
  const group = alias('Coastal Care Group')
  await bo.openOrganization(org, 'General')
  const offer = await bo.searchGroup(group)
  expect(offer.newGroupOffered).toBe(group)
  await bo.addNewGroup()
  expect((await bo.organizationGeneral()).values.group).toBe(group)
  expect(await bo.saveOrganizationGeneral()).toBeNull()
  await bo.openOrganization(other, 'General')
  expect((await bo.searchGroup(group)).options).toContain(group)
})

// not observable: T002 AC10 (Timezone governs displayed timestamps) - no screen up to T040 states which timestamp of an organization is displayed

test('T002 AC11 Name stays unique on edit', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const northfield = await draftOrganization(dsl, 'Northfield Hospital')
  const lakeside = await draftOrganization(dsl, 'Lakeside Clinic')
  await bo.openOrganization(lakeside, 'General')
  await bo.editOrganizationGeneral({ name: northfield.toLowerCase() })
  fixed.text.same(await bo.saveOrganizationGeneral(), 'An organization with this name already exists')
  await bo.reload()
  expect((await bo.organizationGeneral()).values.name).toBe(lakeside)
})
