import { test, expect, judgedFrom } from '../fixed'
import { activeOrganization, activePractitioner, activeStructure, areaPlaceAtSignIn, draftOrganization, draftStructure } from './given'

test('T010 AC1 Suspend cascades to structures', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const structures = [
    await activeStructure(dsl, org, 'Day hospital'),
    await activeStructure(dsl, org, 'Consultation unit'),
    await activeStructure(dsl, org, 'Radiology unit'),
  ]
  await bo.openOrganization(org)
  const confirmation = await bo.triggerOrganizationLifecycle('suspend')
  expect(`${confirmation?.text} ${confirmation?.listed.join(' ')}`).toMatch(/structure/i)
  expect(await bo.confirm()).toBeNull()
  // not observable: acting user and timestamp on each entity (the practitioners' access is judged from T040, in the scenario below)
  await bo.openOrganization(org)
  expect(await bo.organizationStatus()).toBe('SUSPENDED')
  const panel = (await bo.organizationStructures()).structures
  for (const s of structures) expect(panel.find((x) => x.name === s)?.status).toBe('SUSPENDED')
})

test('T010 AC2 Archive cascades to structures', async ({ dsl }) => {
  const bo = dsl.backOffice
  for (const start of ['ACTIVE', 'SUSPENDED'] as const) {
    const org = await activeOrganization(dsl)
    const draft = await draftStructure(dsl, org, 'Draft unit')
    const active = await activeStructure(dsl, org, 'Active unit')
    const suspended = await activeStructure(dsl, org, 'Suspended unit')
    await bo.changeStructureLifecycle(org, suspended, 'suspend')
    if (start === 'SUSPENDED') {
      await bo.openOrganization(org)
      await bo.triggerOrganizationLifecycle('suspend')
      expect(await bo.confirm()).toBeNull()
    }
    await bo.openOrganization(org)
    expect(await bo.triggerOrganizationLifecycle('archive')).not.toBeNull()
    expect(await bo.confirm()).toBeNull()
    // not observable: acting user and timestamp on each entity (the practitioners' access is judged from T040, in the scenario below)
    await bo.openOrganization(org)
    expect(await bo.organizationStatus()).toBe('ARCHIVED')
    const panel = (await bo.organizationStructures()).structures
    for (const s of [draft, active, suspended]) expect(panel.find((x) => x.name === s)?.status).toBe('ARCHIVED')
  }
})

test('T010 AC3 Reactivate does not cascade', async ({ dsl }) => {
  const bo = dsl.backOffice
  for (const action of ['suspend', 'archive'] as const) {
    const org = await activeOrganization(dsl)
    const s = await activeStructure(dsl, org)
    await bo.openOrganization(org)
    await bo.triggerOrganizationLifecycle(action)
    expect(await bo.confirm()).toBeNull()
    const previous = action === 'suspend' ? 'SUSPENDED' : 'ARCHIVED'
    await bo.openOrganization(org)
    const confirmation = await bo.triggerOrganizationLifecycle('reactivate')
    expect(confirmation?.text ?? '').toMatch(/structure/i)
    expect(confirmation?.text ?? '').toMatch(/not|no /i)
    expect(await bo.confirm()).toBeNull()
    // not observable: acting user and timestamp (the practitioners' access is judged from T040, in the scenario below)
    await bo.openOrganization(org)
    expect(await bo.organizationStatus()).toBe('ACTIVE')
    expect((await bo.organizationStructures()).structures.find((x) => x.name === s)?.status).toBe(previous)
  }
})

test('T010 AC4 Reactivate saves pending changes atomically', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  await bo.openOrganization(org)
  await bo.triggerOrganizationLifecycle('suspend')
  expect(await bo.confirm()).toBeNull()
  await bo.openOrganization(org, 'General')
  await bo.editOrganizationGeneral({ establishmentType: 'ESPIC', timezone: 'Europe/Brussels' })
  expect((await bo.organizationLifecycle()).find((a) => a.action === 'reactivate')?.label).toBe('Save & Re-activate')
  expect(await bo.triggerOrganizationLifecycle('reactivate')).not.toBeNull()
  expect(await bo.confirm()).toBeNull()
  expect(await bo.organizationStatus()).toBe('ACTIVE')
  expect((await bo.leave('back')).prompted).toBe(false)
  await bo.openOrganization(org, 'General')
  const general = await bo.organizationGeneral()
  expect(general.values.establishmentType).toBe('ESPIC')
  expect(general.values.timezone).toBe('Europe/Brussels')
})

test('T010 AC5 Delete when no member is associated', async ({ dsl }) => {
  const bo = dsl.backOffice
  for (const start of ['DRAFT', 'ACTIVE', 'SUSPENDED', 'ARCHIVED'] as const) {
    const org = start === 'DRAFT' ? await draftOrganization(dsl) : await activeOrganization(dsl)
    const s1 = start === 'DRAFT' ? await draftStructure(dsl, org, 'Day hospital') : await activeStructure(dsl, org, 'Day hospital')
    const s2 = await draftStructure(dsl, org, 'Consultation unit')
    if (start === 'SUSPENDED' || start === 'ARCHIVED') {
      await bo.openOrganization(org)
      await bo.triggerOrganizationLifecycle(start === 'SUSPENDED' ? 'suspend' : 'archive')
      expect(await bo.confirm()).toBeNull()
    }
    await bo.openOrganization(org)
    const confirmation = await bo.triggerOrganizationLifecycle('delete')
    expect(confirmation?.text ?? '').toMatch(/irreversible/i)
    const shown = `${confirmation?.text} ${confirmation?.listed.join(' ')}`
    expect(shown).toContain(s1)
    expect(shown).toContain(s2)
    expect(await bo.confirm()).toBeNull()
    // not observable: the lifecycle history entry (acting user, timestamp) is shown nowhere
    expect((await bo.location()).page).toBe('organizations list')
    expect(await bo.findOrganizationRow(org)).toBeNull()
  }
})

test('T010 AC6 Confirmation explains implications', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const s = await activeStructure(dsl, org)
  const check = async (action: 'suspend' | 'archive' | 'reactivate' | 'delete', status: string, cascades: boolean) => {
    await bo.openOrganization(org)
    const confirmation = await bo.triggerOrganizationLifecycle(action)
    expect(confirmation).not.toBeNull()
    const stem = { suspend: /suspen/i, archive: /archiv/i, reactivate: /re-?activat/i, delete: /delet/i }[action]
    expect(`${confirmation!.title} ${confirmation!.confirmLabel}`).toMatch(stem)
    if (cascades) expect(`${confirmation!.text} ${confirmation!.listed.join(' ')}`).toMatch(/structure/i)
    expect(confirmation!.canAbandon).toBe(true)
    await bo.abandon()
    await bo.openOrganization(org)
    expect(await bo.organizationStatus()).toBe(status)
    expect((await bo.organizationStructures()).structures.find((x) => x.name === s)?.status).toBe(status === 'ACTIVE' ? 'ACTIVE' : 'SUSPENDED')
  }
  await check('suspend', 'ACTIVE', true)
  await check('archive', 'ACTIVE', true)
  await check('delete', 'ACTIVE', true)
  await bo.openOrganization(org)
  await bo.triggerOrganizationLifecycle('suspend')
  expect(await bo.confirm()).toBeNull()
  await check('reactivate', 'SUSPENDED', true)
})

test('T010 AC1 Suspend cascades to structures (practitioners lose access)', async ({ dsl, fixed }) => {
  judgedFrom('T040')
  const bo = dsl.backOffice
  const p = await activePractitioner(dsl, fixed, { acceptConsent: true })
  expect((await areaPlaceAtSignIn(dsl, p.email, 'before')).activeArea).not.toBeNull()
  await bo.openOrganization(p.organization)
  await bo.triggerOrganizationLifecycle('suspend')
  expect(await bo.confirm()).toBeNull()
  const after = await areaPlaceAtSignIn(dsl, p.email, 'after')
  expect(after.activeArea).toBeNull()
  expect(after.message ?? '').toMatch(/No active affiliation/i)
})

test('T010 AC2 Archive cascades to structures (practitioners lose access)', async ({ dsl, fixed }) => {
  judgedFrom('T040')
  const bo = dsl.backOffice
  const p = await activePractitioner(dsl, fixed, { acceptConsent: true })
  await bo.openOrganization(p.organization)
  await bo.triggerOrganizationLifecycle('archive')
  expect(await bo.confirm()).toBeNull()
  const after = await areaPlaceAtSignIn(dsl, p.email, 'after')
  expect(after.activeArea).toBeNull()
  expect(after.message ?? '').toMatch(/No active affiliation/i)
})

test('T010 AC3 Reactivate does not cascade (access only back with the structure)', async ({ dsl, fixed }) => {
  judgedFrom('T040')
  const bo = dsl.backOffice
  const p = await activePractitioner(dsl, fixed, { acceptConsent: true })
  await bo.openOrganization(p.organization)
  await bo.triggerOrganizationLifecycle('suspend')
  expect(await bo.confirm()).toBeNull()
  await bo.openOrganization(p.organization)
  await bo.triggerOrganizationLifecycle('reactivate')
  expect(await bo.confirm()).toBeNull()
  expect((await areaPlaceAtSignIn(dsl, p.email, 'org-reactivated')).activeArea).toBeNull()
  await bo.changeStructureLifecycle(p.organization, p.structure, 'reactivate')
  expect((await areaPlaceAtSignIn(dsl, p.email, 'structure-reactivated')).activeArea).not.toBeNull()
})
