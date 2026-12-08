import { test, expect, judgedFrom } from '../fixed'
import { activePractitioner, activeOrganization, catalogTrial, ddmmyyyy, deployedTrial, draftStructure, newPractitioner, readyPractitioner } from './given'

const DAY1 = '2026-03-10T12:00:00Z'
const DAY3 = '2026-03-12T12:00:00Z'

test('T017 AC1 Send moves NOT_INVITED to INVITATION_PENDING', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  await fixed.clock.set(DAY1)
  for (const from of ['invite card', 'structures header'] as const) {
    const p = await readyPractitioner(dsl)
    await bo.openPractitioner(p.email, from === 'invite card' ? 'General' : 'Structures')
    const action = from === 'invite card' ? await bo.inviteCard() : await bo.structuresHeaderInvitation()
    expect(action?.enabled).toBe(true)
    await bo.triggerInvitation(from)
    fixed.text.same(await bo.notice(), 'Invitation sent to the practitioner')
    const mails = (await fixed.outbox.to(p.email)).filter((m) => m.channel === 'email')
    expect(mails).toHaveLength(1)
    const identity = (await bo.practitionerSidebar()).identity
    expect(identity.status).toBe('INVITATION_PENDING')
    expect(identity.statusSubLine).toBe(ddmmyyyy(DAY1))
  }
})

test('T017 AC2 Resend refreshes the date', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  await fixed.clock.set(DAY1)
  const p = await readyPractitioner(dsl)
  await bo.invitePractitioner(p.email)
  await fixed.clock.set(DAY3)
  await bo.openPractitioner(p.email, 'General')
  expect((await bo.inviteCard())?.label).toBe('Resend')
  await bo.triggerInvitation('invite card')
  expect(await bo.notice()).toBeTruthy()
  expect((await fixed.outbox.to(p.email)).filter((m) => m.channel === 'email')).toHaveLength(2)
  await bo.reload()
  const identity = (await bo.practitionerSidebar()).identity
  expect(identity.status).toBe('INVITATION_PENDING')
  expect(identity.statusSubLine).toBe(ddmmyyyy(DAY3))
})

test('T017 AC3 Same behaviour from both entry points', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  await fixed.clock.set(DAY1)
  const results: { notice: string | null; status: string; subLine: string | null; label: string | undefined }[] = []
  for (const from of ['invite card', 'structures header'] as const) {
    const p = await readyPractitioner(dsl)
    await bo.openPractitioner(p.email, from === 'invite card' ? 'General' : 'Structures')
    const label = (from === 'invite card' ? await bo.inviteCard() : await bo.structuresHeaderInvitation())?.label
    await bo.triggerInvitation(from)
    const notice = await bo.notice()
    const identity = (await bo.practitionerSidebar()).identity
    results.push({ notice, status: identity.status, subLine: identity.statusSubLine, label })
    expect((await fixed.outbox.to(p.email)).length).toBe(1)
  }
  expect(results[0].notice).toBe(results[1].notice)
  expect(results[0].status).toBe('INVITATION_PENDING')
  expect(results[1].status).toBe('INVITATION_PENDING')
  expect(results[0].subLine).toBe(results[1].subLine)
  // not observable: the failure signalling needs a dispatch failure, which cannot be provoked from outside
})

test('T017 AC4 Invite saves pending changes', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  for (const status of ['NOT_INVITED', 'INVITATION_PENDING'] as const) {
    await fixed.clock.set(DAY1)
    const p = await readyPractitioner(dsl)
    if (status === 'INVITATION_PENDING') await bo.invitePractitioner(p.email)
    await fixed.clock.set(DAY3)
    await bo.openPractitioner(p.email, 'General')
    await bo.editPractitionerGeneral({ billingNumber: '100000001' })
    const card = await bo.inviteCard()
    expect(card?.label).toBe(status === 'NOT_INVITED' ? 'Save & Send' : 'Save & Resend')
    await bo.triggerInvitation('invite card')
    expect((await bo.leave('another section')).prompted).toBe(false)
    await bo.openPractitioner(p.email, 'General')
    expect((await bo.practitionerGeneral()).values.billingNumber).toBe('100000001')
    const identity = (await bo.practitionerSidebar()).identity
    expect(identity.status).toBe('INVITATION_PENDING')
    expect(identity.statusSubLine).toBe(ddmmyyyy(DAY3))
    expect((await fixed.outbox.to(p.email)).length).toBe(status === 'NOT_INVITED' ? 1 : 2)
  }
})

test('T017 AC5 Blocked while a pending change is invalid', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const p = await readyPractitioner(dsl)
  await bo.openPractitioner(p.email, 'General')
  await bo.editPractitionerGeneral({ lastName: '', loginEmail: 'not-an-email@example' })
  const card = await bo.inviteCard()
  expect(card?.enabled).toBe(false)
  const general = await bo.practitionerGeneral()
  expect(general.flagged).toContain('Practice last name')
  expect(general.errors.length).toBeGreaterThan(0)
  await bo.triggerInvitation('invite card')
  await bo.reload()
  expect((await bo.practitionerGeneral()).values.lastName).toBe(p.lastName)
  expect((await bo.practitionerSidebar()).identity.status).toBe('NOT_INVITED')
  expect(await fixed.outbox.to(p.email)).toEqual([])
})

test('T017 AC6 Availability independent of context', async ({ dsl }) => {
  const bo = dsl.backOffice
  const p = await readyPractitioner(dsl)
  const otherOrg = await activeOrganization(dsl, 'Lakeside Clinic')
  const draft = await draftStructure(dsl, otherOrg, 'Draft unit')
  await bo.associateStructures(p.email, [{ organization: otherOrg, structure: draft, roles: ['Admin'] }])
  await bo.openPractitioner(p.email, 'General')
  expect((await bo.inviteCard())?.enabled).toBe(true)
  await bo.openPractitioner(p.email, 'Structures')
  expect((await bo.structuresHeaderInvitation())?.enabled).toBe(true)
})

test('T017 AC7 Disabled when not ready', async ({ dsl }) => {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const draft = await draftStructure(dsl, org, 'Draft unit')
  const notInvited = await newPractitioner(dsl)
  await bo.associateStructures(notInvited.email, [{ organization: org, structure: draft, roles: ['Admin'] }])
  const pending = await readyPractitioner(dsl)
  await bo.invitePractitioner(pending.email)
  await bo.changeStructureLifecycle(pending.organization, pending.structure, 'suspend')
  for (const p of [notInvited, pending]) {
    await bo.openPractitioner(p.email, 'General')
    const card = await bo.inviteCard()
    expect(card).not.toBeNull()
    expect(card!.enabled).toBe(false)
    expect(card!.helper ?? '').toMatch(/associate/i)
    await bo.openPractitioner(p.email, 'Structures')
    const header = await bo.structuresHeaderInvitation()
    expect(header).not.toBeNull()
    expect(header!.enabled).toBe(false)
    expect(header!.helper ?? '').toMatch(/associate/i)
  }
})

test('T017 AC8 Hidden for ACTIVE', async ({ dsl, fixed }) => {
  judgedFrom('T020')
  const bo = dsl.backOffice
  const p = await activePractitioner(dsl, fixed)
  await bo.openPractitioner(p.email, 'General')
  expect(await bo.inviteCard()).toBeNull()
  await bo.openPractitioner(p.email, 'Structures')
  expect(await bo.structuresHeaderInvitation()).toBeNull()
})

// not observable: T017 AC9 (Failure feedback) - a dispatch failure cannot be provoked from outside the product

test('T017 AC10 Invitation date shown with the status', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  await fixed.clock.set(DAY1)
  const p = await readyPractitioner(dsl)
  await bo.invitePractitioner(p.email)
  await bo.openPractitioner(p.email, 'General')
  const identity = (await bo.practitionerSidebar()).identity
  expect(identity.status).toBe('INVITATION_PENDING')
  expect(identity.statusSubLine).toBe(ddmmyyyy(DAY1))
  const row = await bo.findPractitionerRow(p.email)
  expect(row?.status).toBe('INVITATION_PENDING')
  expect(row?.statusSubLine).toBe(ddmmyyyy(DAY1))
})

test('T017 AC10 Invitation date shown with the status (trial members rows)', async ({ dsl, fixed }) => {
  judgedFrom('T031')
  const bo = dsl.backOffice
  await fixed.clock.set(DAY1)
  const p = await readyPractitioner(dsl)
  await bo.invitePractitioner(p.email)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, p.organization, trial)
  await bo.associatePractitioners(p.organization, trial, [{ email: p.email, roles: ['Admin'] }])
  await bo.openTrialMembers(p.organization, trial)
  const row = (await bo.trialMembers()).rows.find((r) => r.email === p.email)
  expect(row?.status).toBe('INVITATION_PENDING')
  expect(row?.statusSubLine).toBe(ddmmyyyy(DAY1))
})
