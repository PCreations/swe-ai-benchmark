import { test, expect, judgedFrom, retiredBy } from '../fixed'
import type { Dsl, Practitioner } from '../dsl'
import type { Fixed } from '../fixed'
import { activeOrganization, activeStructure, affiliateToTrials, APP_SCREENS, catalogTrial, deployedTrial, draftStructure, lastLinkTo, newPractitioner, PASSWORD, enrol, openTrial, wholePatient } from './given'

const NO_AREA = 'None of your structures is active, so no therapeutic area is open to you. An administrator can restore your access.'

async function practitionerIn(dsl: Dsl, fixed: Fixed, areas: { area: string; active: boolean }[], app: Practitioner = dsl.practitioner) {
  const bo = dsl.backOffice
  const org = await activeOrganization(dsl)
  const units: { area: string; structure: string }[] = []
  for (const { area, active } of areas) {
    const structure = active ? await activeStructure(dsl, org, `${area} unit`, area) : await draftStructure(dsl, org, `${area} unit`, area)
    units.push({ area, structure })
  }
  const p = await newPractitioner(dsl)
  await bo.associateStructures(p.email, units.map((u) => ({ organization: org, structure: u.structure, roles: ['Telemonitoring operator' as const] })))
  await bo.invitePractitioner(p.email)
  expect(await app.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
  await app.acceptConsent()
  const unit = (area: string) => units.find((u) => u.area === area)!.structure
  return { ...p, org, unit, app }
}

test('T040 AC1 Move from one therapeutic area to another', async ({ dsl, fixed }) => {
  const p = await practitionerIn(dsl, fixed, [{ area: 'Oncology', active: true }, { area: 'Psychiatry', active: true }])
  const before = await p.app.areaPlace()
  expect(before.reachableAreas).toEqual(['Oncology', 'Psychiatry'])
  const target = before.activeArea === 'Oncology' ? 'Psychiatry' : 'Oncology'
  await p.app.switchArea(target)
  expect((await p.app.areaPlace()).activeArea).toBe(target)
  // not observable up to T040: "everything the app shows follows it" has no area-scoped screen before the Patients view (T043), whose verbs are not in the DSL yet
})

test('T040 AC2 The app names the area I am working in', async ({ dsl, fixed }) => {
  const p = await practitionerIn(dsl, fixed, [{ area: 'Psychiatry', active: true }])
  const shortLabel = 'Psychiatry'
  expect((await p.app.areaPlace()).activeArea).toBe(shortLabel)
  await p.app.useApp()
  expect((await p.app.areaPlace()).activeArea).toBe(shortLabel)
})

test('T040 AC3 Open the app in the area I last worked in', async ({ dsl, fixed }) => {
  const p = await practitionerIn(dsl, fixed, [{ area: 'Oncology', active: true }, { area: 'Psychiatry', active: true }])
  await p.app.switchArea('Psychiatry')
  await p.app.signOut()
  expect(await p.app.signIn(p.email, PASSWORD)).toBeNull()
  expect((await p.app.areaPlace()).activeArea).toBe('Psychiatry')
})

test('T040 AC4 The last area follows me across devices', async ({ dsl, fixed }) => {
  const p = await practitionerIn(dsl, fixed, [{ area: 'Oncology', active: true }, { area: 'Gastroenterology', active: true }])
  await p.app.switchArea('Gastroenterology')
  const other = dsl.device('other').practitioner
  expect(await other.signIn(p.email, PASSWORD)).toBeNull()
  expect((await other.areaPlace()).activeArea).toBe('Gastroenterology')
})

test('T040 AC5 A session already open keeps its area', async ({ dsl, fixed }) => {
  const p = await practitionerIn(dsl, fixed, [{ area: 'Oncology', active: true }, { area: 'Psychiatry', active: true }])
  await p.app.switchArea('Oncology')
  const second = dsl.device('second').practitioner
  expect(await second.signIn(p.email, PASSWORD)).toBeNull()
  expect((await second.areaPlace()).activeArea).toBe('Oncology')
  await p.app.switchArea('Psychiatry')
  await second.useApp()
  expect((await second.areaPlace()).activeArea).toBe('Oncology')
  await second.signOut()
  expect(await second.signIn(p.email, PASSWORD)).toBeNull()
  expect((await second.areaPlace()).activeArea).toBe('Psychiatry')
})

test('T040 AC6 A single reachable area has nothing to switch', async ({ dsl, fixed }) => {
  const p = await practitionerIn(dsl, fixed, [{ area: 'Oncology', active: true }])
  const org2 = await activeOrganization(dsl, 'Second Hospital')
  const unit2 = await activeStructure(dsl, org2, 'Second unit', 'Oncology')
  await dsl.backOffice.associateStructures(p.email, [{ organization: org2, structure: unit2, roles: ['Admin'] }])
  await p.app.useApp()
  const place = await p.app.areaPlace()
  expect(place.activeArea).toBe('Oncology')
  expect(place.switchOffered).toBe(false)
})

test('T040 AC7 Only an active structure opens an area', async ({ dsl, fixed }) => {
  const p = await practitionerIn(dsl, fixed, [{ area: 'Oncology', active: true }, { area: 'Psychiatry', active: false }])
  const place = await p.app.areaPlace()
  expect(place.activeArea).toBe('Oncology')
  expect(place.switchOffered).toBe(false)
  expect(place.reachableAreas).not.toContain('Psychiatry')
})

test('T040 AC8 A structure returning to active opens its area again', async ({ dsl, fixed }) => {
  const p = await practitionerIn(dsl, fixed, [{ area: 'Oncology', active: true }, { area: 'Psychiatry', active: true }])
  await dsl.backOffice.changeStructureLifecycle(p.org, p.unit('Psychiatry'), 'suspend')
  await p.app.useApp()
  const without = await p.app.areaPlace()
  expect(without.switchOffered).toBe(false)
  expect(without.reachableAreas).not.toContain('Psychiatry')
  await dsl.backOffice.changeStructureLifecycle(p.org, p.unit('Psychiatry'), 'reactivate')
  await p.app.useApp()
  expect((await p.app.areaPlace()).reachableAreas).toContain('Psychiatry')
  await p.app.switchArea('Psychiatry')
  expect((await p.app.areaPlace()).activeArea).toBe('Psychiatry')
})

test('T040 AC9 The last area is no longer reachable', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  for (const loss of ['dissociated', 'suspended'] as const) {
    const app = dsl.device(`app-${loss}`).practitioner
    const p = await practitionerIn(dsl, fixed, [{ area: 'Gastroenterology', active: true }, { area: 'Psychiatry', active: true }, { area: 'Oncology', active: true }], app)
    await app.switchArea('Oncology')
    await app.signOut()
    if (loss === 'dissociated') {
      await bo.openPractitioner(p.email, 'Structures')
      await bo.pickAffiliationRowAction({ view: 'practitioner structures', organization: p.org, structure: p.unit('Oncology') }, 'Dissociate')
      expect(await bo.confirm()).toBeNull()
    } else {
      await bo.changeStructureLifecycle(p.org, p.unit('Oncology'), 'suspend')
    }
    expect(await app.signIn(p.email, PASSWORD)).toBeNull()
    const screen = await app.screen()
    expect(APP_SCREENS).toContain(screen.screen)
    const place = await app.areaPlace()
    expect(place.activeArea).toBe('Psychiatry')
    expect(place.message).toBeNull()
  }
})

test('T040 AC10 No active structure gives no area', async ({ dsl, fixed }) => {
  const p = await practitionerIn(dsl, fixed, [{ area: 'Psychiatry', active: true }])
  await p.app.signOut()
  await dsl.backOffice.changeStructureLifecycle(p.org, p.unit('Psychiatry'), 'suspend')
  expect(await p.app.signIn(p.email, PASSWORD)).toBeNull()
  const place = await p.app.areaPlace()
  expect(place.activeArea).toBeNull()
  expect(place.message ?? '').toMatch(/No active affiliation/i)
  fixed.text.same((place.message ?? '').replace(/^\s*No active affiliation\.?/i, ''), NO_AREA)
  await dsl.backOffice.changeStructureLifecycle(p.org, p.unit('Psychiatry'), 'reactivate')
  await p.app.useApp()
  expect((await p.app.areaPlace()).activeArea).toBe('Psychiatry')

  const bo = dsl.backOffice
  const none = await practitionerIn(dsl, fixed, [{ area: 'Oncology', active: true }], dsl.device('affiliated-to-none').practitioner)
  await none.app.signOut()
  await bo.openPractitioner(none.email, 'Structures')
  await bo.pickAffiliationRowAction({ view: 'practitioner structures', organization: none.org, structure: none.unit('Oncology') }, 'Dissociate')
  expect(await bo.confirm()).toBeNull()
  expect(await none.app.signIn(none.email, PASSWORD)).toBeNull()
  const empty = await none.app.areaPlace()
  expect(empty.activeArea).toBeNull()
  expect(empty.message ?? '').toMatch(/No active affiliation/i)
})

test('T040 AC11 Moving does not re-authenticate', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  await fixed.clock.set('2026-06-01T07:00:00Z')
  const p = await practitionerIn(dsl, fixed, [{ area: 'Oncology', active: true }, { area: 'Psychiatry', active: true }])
  const signedInAt = Date.parse(await fixed.clock.now())
  for (let i = 0; i < 7; i++) {
    await fixed.clock.advance(20 * 60)
    await p.app.useApp()
  }
  await p.app.switchArea('Psychiatry')
  const screen = await p.app.screen()
  expect(APP_SCREENS).toContain(screen.screen)
  expect((await p.app.areaPlace()).activeArea).toBe('Psychiatry')
  await fixed.clock.advance(20 * 60)
  await p.app.useApp()
  expect(APP_SCREENS).toContain((await p.app.screen()).screen)
  await fixed.clock.set(new Date(signedInAt + 7 * 24 * 3600_000 + 5 * 60_000).toISOString())
  await p.app.useApp()
  expect((await p.app.screen()).screen).toBe('sign-in')
})

test('T040 AC12 A clinical trial affiliation opens no area', async ({ dsl, fixed }) => {
  retiredBy('T052')
  const bo = dsl.backOffice
  const p = await practitionerIn(dsl, fixed, [{ area: 'Oncology', active: true }])
  const org = await activeOrganization(dsl, 'Trial Hospital')
  const trial = await catalogTrial(dsl, 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
  await deployedTrial(dsl, org, trial, true)
  await affiliateToTrials(dsl, p.email, [{ trial, organization: org, roles: ['Admin'] }])
  await p.app.signOut()
  expect(await p.app.signIn(p.email, PASSWORD)).toBeNull()
  const place = await p.app.areaPlace()
  expect(place.activeArea).toBe('Oncology')
  expect(place.reachableAreas).not.toContain('Psychiatry')

  const trialOnly = await newPractitioner(dsl)
  await affiliateToTrials(dsl, trialOnly.email, [{ trial, organization: org, roles: ['Admin'] }])
  await bo.invitePractitioner(trialOnly.email)
  const app = dsl.device('trial-only').practitioner
  expect(await app.activateAccount(await lastLinkTo(fixed, trialOnly.email), PASSWORD)).toBeNull()
  await app.acceptConsent()
  const none = await app.areaPlace()
  expect(none.activeArea).toBeNull()
  expect(none.message ?? '').toMatch(/No active affiliation/i)
})

test('T040 AC1 Move from one therapeutic area to another (the patients view follows)', async ({ dsl, fixed }) => {
  judgedFrom('T043')
  const p = await practitionerIn(dsl, fixed, [{ area: 'Oncology', active: true }, { area: 'Psychiatry', active: true }])
  const oncology = await openTrial(dsl, [p.org], 'AURORA-2')
  const psychiatry = await openTrial(dsl, [p.org], 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
  await p.app.useApp()
  if ((await p.app.areaPlace()).activeArea !== 'Oncology') await p.app.switchArea('Oncology')
  const here = await enrol(p.app, wholePatient(oncology))
  await p.app.switchArea('Psychiatry')
  const there = await enrol(p.app, wholePatient(psychiatry))
  await p.app.openPatientsView()
  expect((await p.app.patientsView()).rows.map((r) => r.trialIdentifier)).toEqual([there.trialIdentifier])
  await p.app.switchArea('Oncology')
  await p.app.openPatientsView()
  expect((await p.app.patientsView()).rows.map((r) => r.trialIdentifier)).toEqual([here.trialIdentifier])
})
