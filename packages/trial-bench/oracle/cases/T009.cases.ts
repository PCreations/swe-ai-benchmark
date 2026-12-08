import { test, expect, alias, judgedFrom } from '../fixed'
import { activeOrganization, activePractitioner, activeStructure, areaPlaceAtSignIn, draftStructure } from './given'

test('T009 AC1 Suspend', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const day = await activeStructure(dsl, org)
  await bo.openStructure(org, day)
  const confirmation = await bo.triggerStructureLifecycle('suspend')
  expect(confirmation?.text ?? '').toMatch(/access/i)
  expect(confirmation?.text ?? '').toMatch(/reactivat/i)
  expect(await bo.confirm()).toBeNull()
  // not observable: acting user and timestamp (the practitioners' access is judged from T040, in the scenario below)
  expect((await bo.structureGeneral()).status).toBe('SUSPENDED')
})

test('T009 AC2 Archive', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const fromActive = await activeStructure(dsl, org, 'Day hospital')
  const fromSuspended = await activeStructure(dsl, org, 'Consultation unit')
  await bo.changeStructureLifecycle(org, fromSuspended, 'suspend')
  for (const s of [fromActive, fromSuspended]) {
    await bo.openStructure(org, s)
    expect(await bo.triggerStructureLifecycle('archive')).not.toBeNull()
    expect(await bo.confirm()).toBeNull()
    // not observable: acting user and timestamp (the practitioners' access is judged from T040, in the scenario below)
    expect((await bo.structureGeneral()).status).toBe('ARCHIVED')
  }
})

test('T009 AC3 Delete with nobody associated', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const draft = await draftStructure(dsl, org, 'Draft unit')
  const active = await activeStructure(dsl, org, 'Active unit')
  const suspended = await activeStructure(dsl, org, 'Suspended unit')
  await bo.changeStructureLifecycle(org, suspended, 'suspend')
  const archived = await activeStructure(dsl, org, 'Archived unit')
  await bo.changeStructureLifecycle(org, archived, 'archive')
  for (const s of [draft, active, suspended, archived]) {
    await bo.openStructure(org, s)
    const confirmation = await bo.triggerStructureLifecycle('delete')
    expect(confirmation?.text ?? '').toMatch(/irreversible/i)
    expect(await bo.confirm()).toBeNull()
    // not observable: the lifecycle history entry (acting user, timestamp) is shown nowhere
    await bo.openOrganization(org)
    expect((await bo.organizationStructures()).structures.map((x) => x.name)).not.toContain(s)
  }
})

test('T009 AC4 Reactivate when conditions are met', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const suspended = await activeStructure(dsl, org, 'Day hospital')
  await bo.changeStructureLifecycle(org, suspended, 'suspend')
  const archived = await activeStructure(dsl, org, 'Consultation unit')
  await bo.changeStructureLifecycle(org, archived, 'archive')
  for (const s of [suspended, archived]) {
    await bo.openStructure(org, s)
    expect((await bo.structureLifecycle()).find((a) => a.action === 'reactivate')?.enabled).toBe(true)
    const confirmation = await bo.triggerStructureLifecycle('reactivate')
    expect(confirmation?.text ?? '').toMatch(/access/i)
    expect(await bo.confirm()).toBeNull()
    // not observable: acting user and timestamp (the practitioners' access is judged from T040, in the scenario below)
    expect((await bo.structureGeneral()).status).toBe('ACTIVE')
  }
})

test('T009 AC5 Reactivate blocked by a missing field', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const s = await activeStructure(dsl, org)
  await bo.changeStructureLifecycle(org, s, 'suspend')
  await bo.openStructure(org, s)
  await bo.editStructureGeneral({ name: '' })
  expect((await bo.structureLifecycle()).find((a) => a.action === 'reactivate')?.enabled).toBe(false)
})

test('T009 AC6 Reactivate blocked by the parent', async ({ dsl }) => {
  judgedFrom('T010')
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const s = await activeStructure(dsl, org)
  await bo.openOrganization(org)
  await bo.triggerOrganizationLifecycle('suspend')
  expect(await bo.confirm()).toBeNull()
  await bo.openStructure(org, s)
  const reactivate = (await bo.structureLifecycle()).find((a) => a.action === 'reactivate')
  expect(reactivate?.enabled).toBe(false)
  expect(reactivate?.explanation ?? '').toMatch(/parent organization/i)
})

test('T009 AC7 Reactivate saves pending changes atomically', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const s = await activeStructure(dsl, org)
  await bo.changeStructureLifecycle(org, s, 'suspend')
  const renamed = alias('Ambulatory unit')
  await bo.openStructure(org, s)
  await bo.editStructureGeneral({ name: renamed })
  expect((await bo.structureLifecycle()).find((a) => a.action === 'reactivate')?.label).toBe('Save & Re-activate')
  expect(await bo.triggerStructureLifecycle('reactivate')).not.toBeNull()
  expect(await bo.confirm()).toBeNull()
  expect((await bo.structureGeneral()).status).toBe('ACTIVE')
  expect((await bo.leave('back')).prompted).toBe(false)
  await bo.openStructure(org, renamed)
  expect((await bo.structureGeneral()).values.name).toBe(renamed)
})

test('T009 AC1 Suspend (affiliated practitioners lose access)', async ({ dsl, fixed }) => {
  judgedFrom('T040')
  const p = await activePractitioner(dsl, fixed, { acceptConsent: true })
  expect((await areaPlaceAtSignIn(dsl, p.email, 'before')).activeArea).not.toBeNull()
  await dsl.backOffice.changeStructureLifecycle(p.organization, p.structure, 'suspend')
  const after = await areaPlaceAtSignIn(dsl, p.email, 'after')
  expect(after.activeArea).toBeNull()
  expect(after.message ?? '').toMatch(/No active affiliation/i)
})

test('T009 AC2 Archive (affiliated practitioners lose access)', async ({ dsl, fixed }) => {
  judgedFrom('T040')
  for (const from of ['ACTIVE', 'SUSPENDED'] as const) {
    const p = await activePractitioner(dsl, fixed, { acceptConsent: true, on: dsl.device(`activation-${from}`).practitioner })
    if (from === 'SUSPENDED') await dsl.backOffice.changeStructureLifecycle(p.organization, p.structure, 'suspend')
    await dsl.backOffice.changeStructureLifecycle(p.organization, p.structure, 'archive')
    const after = await areaPlaceAtSignIn(dsl, p.email, `after-${from}`)
    expect(after.activeArea).toBeNull()
    expect(after.message ?? '').toMatch(/No active affiliation/i)
  }
})

test('T009 AC4 Reactivate when conditions are met (access regained)', async ({ dsl, fixed }) => {
  judgedFrom('T040')
  for (const action of ['suspend', 'archive'] as const) {
    const p = await activePractitioner(dsl, fixed, { acceptConsent: true, on: dsl.device(`activation-${action}`).practitioner })
    await dsl.backOffice.changeStructureLifecycle(p.organization, p.structure, action)
    expect((await areaPlaceAtSignIn(dsl, p.email, `lost-${action}`)).activeArea).toBeNull()
    await dsl.backOffice.changeStructureLifecycle(p.organization, p.structure, 'reactivate')
    expect((await areaPlaceAtSignIn(dsl, p.email, `regained-${action}`)).activeArea).not.toBeNull()
  }
})

test('T009 AC7 Reactivate saves pending changes atomically (access regained)', async ({ dsl, fixed }) => {
  judgedFrom('T040')
  const bo = dsl.backOffice
  const p = await activePractitioner(dsl, fixed, { acceptConsent: true })
  await bo.changeStructureLifecycle(p.organization, p.structure, 'suspend')
  expect((await areaPlaceAtSignIn(dsl, p.email, 'lost')).activeArea).toBeNull()
  await bo.openStructure(p.organization, p.structure)
  await bo.editStructureGeneral({ name: alias('Ambulatory unit') })
  expect(await bo.triggerStructureLifecycle('reactivate')).not.toBeNull()
  expect(await bo.confirm()).toBeNull()
  expect((await areaPlaceAtSignIn(dsl, p.email, 'regained')).activeArea).not.toBeNull()
})
