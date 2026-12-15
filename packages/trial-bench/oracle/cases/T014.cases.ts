import { test, expect, judgedFrom } from '../fixed'
import { activePractitioner, newPractitioner, PASSWORD } from './given'

const actionsOf = (list: { action: string }[]) => list.map((a) => a.action).sort()

test('T014 AC1 Suspend an ACTIVE practitioner', async ({ dsl, fixed }) => {
  judgedFrom('T021')
  const bo = dsl.backOffice
  const p = await activePractitioner(dsl, fixed)
  await bo.openPractitioner(p.email, 'General')
  expect(actionsOf(await bo.practitionerLifecycle())).toEqual(['archive', 'delete', 'suspend'])
  const confirmation = await bo.triggerPractitionerLifecycle('suspend')
  expect(confirmation?.text ?? '').toMatch(/suspended/i)
  expect(confirmation?.text ?? '').toMatch(/reactivat/i)
  expect(confirmation?.text ?? '').toMatch(/reversible/i)
  expect(confirmation?.canAbandon).toBe(true)
  expect(await bo.confirm()).toBeNull()
  // not observable: the acting user and timestamp are shown nowhere
  expect((await bo.practitionerSidebar()).identity.status).toBe('SUSPENDED')
  expect(actionsOf(await bo.practitionerLifecycle())).toEqual(['archive', 'delete', 'reactivate'])
  expect(await dsl.device('other').practitioner.signIn(p.email, PASSWORD)).toBeTruthy()
})

test('T014 AC2 Cancel the suspension', async ({ dsl, fixed }) => {
  judgedFrom('T021')
  const bo = dsl.backOffice
  const p = await activePractitioner(dsl, fixed)
  await bo.openPractitioner(p.email, 'General')
  expect(await bo.triggerPractitionerLifecycle('suspend')).not.toBeNull()
  await bo.abandon()
  expect((await bo.practitionerSidebar()).identity.status).toBe('ACTIVE')
  expect(await dsl.device('other').practitioner.signIn(p.email, PASSWORD)).toBeNull()
})

test('T014 AC3 Archive', async ({ dsl, fixed }) => {
  judgedFrom('T021')
  const bo = dsl.backOffice
  for (const start of ['ACTIVE', 'SUSPENDED'] as const) {
    const p = await activePractitioner(dsl, fixed)
    if (start === 'SUSPENDED') await bo.changePractitionerLifecycle(p.email, 'suspend')
    await bo.openPractitioner(p.email, 'General')
    const confirmation = await bo.triggerPractitionerLifecycle('archive')
    expect(confirmation?.text ?? '').toMatch(/archived/i)
    expect(confirmation?.text ?? '').toMatch(/access/i)
    expect(confirmation?.text ?? '').toMatch(/preserved|kept|retained/i)
    expect(confirmation?.text ?? '').toMatch(/reactivat/i)
    expect(confirmation?.canAbandon).toBe(true)
    expect(await bo.confirm()).toBeNull()
    expect((await bo.practitionerSidebar()).identity.status).toBe('ARCHIVED')
    expect(actionsOf(await bo.practitionerLifecycle())).toEqual(['delete', 'reactivate'])
    expect(await dsl.device(`other-${start}`).practitioner.signIn(p.email, PASSWORD)).toBeTruthy()
  }
})

test('T014 AC4 Reactivate', async ({ dsl, fixed }) => {
  judgedFrom('T021')
  const bo = dsl.backOffice
  for (const action of ['suspend', 'archive'] as const) {
    const p = await activePractitioner(dsl, fixed)
    await bo.changePractitionerLifecycle(p.email, action)
    await bo.openPractitioner(p.email, 'General')
    const confirmation = await bo.triggerPractitionerLifecycle('reactivate')
    expect(confirmation?.text ?? '').toMatch(/active/i)
    expect(confirmation?.text ?? '').toMatch(/access/i)
    expect(confirmation?.canAbandon).toBe(true)
    expect(await bo.confirm()).toBeNull()
    expect((await bo.practitionerSidebar()).identity.status).toBe('ACTIVE')
    expect(actionsOf(await bo.practitionerLifecycle())).toEqual(['archive', 'delete', 'suspend'])
    expect(await dsl.device(`other-${action}`).practitioner.signIn(p.email, PASSWORD)).toBeNull()
  }
})

test('T014 AC5 Reactivate saves pending changes atomically', async ({ dsl, fixed }) => {
  judgedFrom('T021')
  const bo = dsl.backOffice
  const p = await activePractitioner(dsl, fixed)
  await bo.changePractitionerLifecycle(p.email, 'suspend')
  await bo.openPractitioner(p.email, 'General')
  await bo.editPractitionerGeneral({ billingNumber: '100000001' })
  expect((await bo.practitionerLifecycle()).find((a) => a.action === 'reactivate')?.label).toBe('Save & Re-activate')
  expect(await bo.triggerPractitionerLifecycle('reactivate')).not.toBeNull()
  expect(await bo.confirm()).toBeNull()
  expect((await bo.practitionerSidebar()).identity.status).toBe('ACTIVE')
  expect((await bo.leave('back')).prompted).toBe(false)
  await bo.openPractitioner(p.email, 'General')
  expect((await bo.practitionerGeneral()).values.billingNumber).toBe('100000001')
  expect(await dsl.device('other').practitioner.signIn(p.email, PASSWORD)).toBeNull()
})

test('T014 AC6 Delete a practitioner', async ({ dsl }) => {
  const bo = dsl.backOffice
  const notInvited = await newPractitioner(dsl, 'Fresh', 'Tom')
  await bo.openPractitioner(notInvited.email, 'General')
  const confirmation = await bo.triggerPractitionerLifecycle('delete')
  expect(confirmation?.text ?? '').toMatch(/permanent/i)
  expect(confirmation?.text ?? '').toMatch(/irreversible/i)
  expect(confirmation?.canAbandon).toBe(true)
  expect(await bo.confirm()).toBeNull()
  // not observable: the audit record (acting user, timestamp) is shown nowhere
  expect((await bo.location()).page).toBe('practitioners list')
  expect(await bo.findPractitionerRow(notInvited.email)).toBeNull()
})

test('T014 AC6 Delete a practitioner (in any status, account removed)', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  judgedFrom('T021')
  const bo = dsl.backOffice
  const active = await activePractitioner(dsl, fixed, { on: dsl.device('activation-active').practitioner })
  const suspended = await activePractitioner(dsl, fixed, { on: dsl.device('activation-suspended').practitioner })
  await bo.changePractitionerLifecycle(suspended.email, 'suspend')
  const archived = await activePractitioner(dsl, fixed, { on: dsl.device('activation-archived').practitioner })
  await bo.changePractitionerLifecycle(archived.email, 'archive')
  const pending = await newPractitioner(dsl, 'Pending', 'Ina')
  await bo.associateStructures(pending.email, [{ organization: active.organization, structure: active.structure, roles: ['Admin'] }])
  await bo.invitePractitioner(pending.email)
  for (const p of [active, suspended, archived, pending]) {
    await bo.openPractitioner(p.email, 'General')
    const confirmation = await bo.triggerPractitionerLifecycle('delete')
    expect(confirmation?.text ?? '').toMatch(/permanent/i)
    expect(confirmation?.text ?? '').toMatch(/irreversible/i)
    expect(confirmation?.canAbandon).toBe(true)
    expect(await bo.confirm()).toBeNull()
    // not observable: the audit record (acting user, timestamp) is shown nowhere
    expect((await bo.location()).page).toBe('practitioners list')
    expect(await bo.findPractitionerRow(p.email)).toBeNull()
  }
  expect(await dsl.device('other').practitioner.signIn(active.email, PASSWORD)).toBeTruthy()
})

test('T014 AC7 NOT_INVITED has only Delete', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await bo.openPractitioner(p.email, 'General')
  expect(actionsOf(await bo.practitionerLifecycle())).toEqual(['delete'])
})

test('T014 AC8 Abandoning applies nothing', async ({ dsl, fixed }) => {
  judgedFrom('T020')
  const bo = dsl.backOffice
  const p = await activePractitioner(dsl, fixed)
  for (const action of ['suspend', 'archive', 'delete'] as const) {
    await bo.openPractitioner(p.email, 'General')
    expect(await bo.triggerPractitionerLifecycle(action)).not.toBeNull()
    await bo.abandon()
    expect((await bo.practitionerSidebar()).identity.status).toBe('ACTIVE')
  }
  await bo.changePractitionerLifecycle(p.email, 'suspend')
  await bo.openPractitioner(p.email, 'General')
  expect(await bo.triggerPractitionerLifecycle('reactivate')).not.toBeNull()
  await bo.abandon()
  expect((await bo.practitionerSidebar()).identity.status).toBe('SUSPENDED')
  expect(await bo.findPractitionerRow(p.email)).not.toBeNull()
})
