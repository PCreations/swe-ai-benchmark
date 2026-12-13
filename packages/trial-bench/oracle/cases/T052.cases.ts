import { test, expect } from '../fixed'
import type { Dsl, Practitioner } from '../dsl'
import type { Fixed } from '../fixed'
import {
  activeOrganization,
  activeStructure,
  affiliateToTrials,
  APP_SCREENS,
  catalogTrial,
  deployedTrial,
  dissociateTrial,
  draftStructure,
  enrol,
  enroller,
  lastLinkTo,
  newPractitioner,
  openTrial,
  PASSWORD,
  suspendOrganization,
  trialAttachedPractitioner,
  wholePatient,
} from './given'

const NO_AREA = 'None of your structures is active, so no therapeutic area is open to you. An administrator can restore your access.'

/** A colleague on another device, affiliated to an ACTIVE structure of `area` in `organization`, who enrols a patient under `trial` there. */
async function patientEnrolledBy(dsl: Dsl, fixed: Fixed, organization: string, trial: string, area: string, device: string) {
  const colleague = await enroller(dsl, fixed, { organizations: [organization], area, on: dsl.device(device).practitioner })
  await colleague.app.useApp()
  return enrol(colleague.app, wholePatient(trial))
}

async function signInAgain(app: Practitioner, email: string) {
  await app.signOut()
  expect(await app.signIn(email, PASSWORD)).toBeNull()
}

test('T052 AC1 A deployed trial opens an area no structure of mine covers', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const trialOrganization = await activeOrganization(dsl, 'Trial Hospital')
  const mind = await openTrial(dsl, [trialOrganization], 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
  await affiliateToTrials(dsl, p.email, [{ trial: mind, organization: trialOrganization, roles: ['Prescriber'] }])
  const patient = await patientEnrolledBy(dsl, fixed, trialOrganization, mind, 'Psychiatry', 'colleague')
  await signInAgain(p.app, p.email)
  const place = await p.app.areaPlace()
  expect(place.reachableAreas).toEqual(['Oncology', 'Psychiatry'])
  expect(place.switchOffered).toBe(true)
  await p.app.switchArea('Psychiatry')
  expect((await p.app.areaPlace()).activeArea).toBe('Psychiatry')
  await p.app.openPatientsView()
  expect((await p.app.patientsView()).rows.map((r) => r.trialIdentifier), 'the app is scoped to Psychiatry').toEqual([patient.trialIdentifier])
})

test('T052 AC2 A trial-only practitioner is no longer left without an area', async ({ dsl, fixed }) => {
  const org = await activeOrganization(dsl, 'Trial Hospital')
  const mind = await openTrial(dsl, [org], 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
  const p = await trialAttachedPractitioner(dsl, fixed, [{ trial: mind, organization: org }])
  await signInAgain(p.app, p.email)
  const place = await p.app.areaPlace()
  expect(place.activeArea).toBe('Psychiatry')
  expect(place.message, 'not told that no active affiliation gives an area').toBeNull()
})

test('T052 AC3 A deployed trial opens the organization it runs in', async ({ dsl, fixed }) => {
  const mine = await activeOrganization(dsl, 'Northfield Hospital')
  const trialOnly = await activeOrganization(dsl, 'Riverside Cancer Centre')
  const p = await enroller(dsl, fixed, { organizations: [mine] })
  await openTrial(dsl, [mine], 'AURORA-2')
  const boreal = await openTrial(dsl, [trialOnly], 'BOREAL-1')
  await affiliateToTrials(dsl, p.email, [{ trial: boreal, organization: trialOnly, roles: ['Prescriber'] }])
  await signInAgain(p.app, p.email)
  expect((await p.app.areaPlace()).activeArea).toBe('Oncology')
  await p.app.startAddingPatient()
  const step = await p.app.additionContext()
  expect(step.organizationAsked).toBe(true)
  expect([...step.organizationOptions].sort()).toEqual([mine, trialOnly].sort())
})

test('T052 AC4 A deployed trial opens the patients of the organization it runs in', async ({ dsl, fixed }) => {
  const org = await activeOrganization(dsl, 'Riverside Cancer Centre')
  const aurora = await openTrial(dsl, [org], 'AURORA-2')
  const patient = await patientEnrolledBy(dsl, fixed, org, aurora, 'Oncology', 'colleague')
  const p = await trialAttachedPractitioner(dsl, fixed, [{ trial: aurora, organization: org }])
  await p.app.useApp()
  expect((await p.app.areaPlace()).activeArea).toBe('Oncology')
  await p.app.openPatientsView()
  expect((await p.app.patientsView()).rows.map((r) => r.trialIdentifier)).toEqual([patient.trialIdentifier])
  await p.app.openPatient(patient.trialIdentifier)
  const record = await p.app.patientRecord()
  expect(record, 'the record opens').not.toBeNull()
  expect(record!.identityTraits.map((t) => t.value)).toContain(patient.identity.birthName)
})

test('T052 AC5 A trial-opened organization is offered when adding a patient', async ({ dsl, fixed }) => {
  const org = await activeOrganization(dsl, 'Riverside Cancer Centre')
  const aurora = await openTrial(dsl, [org], 'AURORA-2')
  const p = await trialAttachedPractitioner(dsl, fixed, [{ trial: aurora, organization: org }])
  await p.app.useApp()
  await p.app.startAddingPatient()
  const step = await p.app.additionContext()
  expect(step.organizationAsked, 'the only organization is set without being asked').toBe(false)
  expect(step.trial).toBe(aurora)
  await p.app.cancelPatientAddition()
  const patient = await enrol(p.app, wholePatient(aurora))
  await p.app.openPatient(patient.trialIdentifier)
  await p.app.openPatientSection('Care team')
  expect((await p.app.careTeam()).referringOrganization.value, 'the patient is added under the trial-opened organization').toBe(org)
})

test('T052 AC6 Only an active attachment opens an area', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const withheld = async (device: string, withhold: (p: { email: string; org: string; mind: string }) => Promise<void>, deploy: boolean) => {
    const p = await enroller(dsl, fixed, { on: dsl.device(device).practitioner })
    await draftStructure(dsl, p.organizations[0], 'Psychiatry unit', 'Psychiatry')
    const org = await activeOrganization(dsl, 'Trial Hospital')
    const mind = await catalogTrial(dsl, 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
    await deployedTrial(dsl, org, mind, deploy)
    await affiliateToTrials(dsl, p.email, [{ trial: mind, organization: org, roles: ['Prescriber'] }])
    await withhold({ email: p.email, org, mind })
    await signInAgain(p.app, p.email)
    const place = await p.app.areaPlace()
    expect(place.activeArea, device).toBe('Oncology')
    expect(place.reachableAreas, device).not.toContain('Psychiatry')
    expect(place.switchOffered, device).toBe(false)
  }
  // the affiliation itself is withheld by removing it: no ticket gives a trial affiliation a status of its own
  await withheld('attachment removed', ({ email, org, mind }) => dissociateTrial(dsl, email, org, mind), true)
  await withheld('deployment not ACTIVE', async () => {}, false)
  await withheld('trial ARCHIVED in the catalog', ({ mind }) => dsl.developer.setCatalogTrialStatus(mind, 'ARCHIVED'), true)
})

test('T052 AC7 An attachment returning to active opens its area again', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const org = await activeOrganization(dsl, 'Trial Hospital')
  const mind = await catalogTrial(dsl, 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
  await deployedTrial(dsl, org, mind)
  await affiliateToTrials(dsl, p.email, [{ trial: mind, organization: org, roles: ['Prescriber'] }])
  await p.app.useApp()
  expect((await p.app.areaPlace()).reachableAreas, 'precondition: Psychiatry is not reached while the deployment is DRAFT').not.toContain('Psychiatry')
  await dsl.backOffice.activateDeployedTrial(org, mind)
  await p.app.useApp()
  expect((await p.app.areaPlace()).reachableAreas, 'reachable in the open session').toContain('Psychiatry')
  await p.app.switchArea('Psychiatry')
  expect((await p.app.areaPlace()).activeArea).toBe('Psychiatry')
})

test('T052 AC8 The last area is lost through a trial', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const losses = ['deployment leaves ACTIVE', 'trial archived in the catalog', 'attachment removed'] as const
  for (const loss of losses) {
    const org = await activeOrganization(dsl)
    const gastro = await activeStructure(dsl, org, 'Gastroenterology unit', 'Gastroenterology')
    const psychiatry = await activeStructure(dsl, org, 'Psychiatry unit', 'Psychiatry')
    const trialOrganization = await activeOrganization(dsl, 'Trial Hospital')
    const aurora = await openTrial(dsl, [trialOrganization], 'AURORA-2')
    const p = await newPractitioner(dsl)
    await dsl.backOffice.associateStructures(p.email, [
      { organization: org, structure: gastro, roles: ['Telemonitoring operator'] },
      { organization: org, structure: psychiatry, roles: ['Telemonitoring operator'] },
    ])
    await affiliateToTrials(dsl, p.email, [{ trial: aurora, organization: trialOrganization, roles: ['Prescriber'] }])
    await dsl.backOffice.invitePractitioner(p.email)
    const app = dsl.device(loss).practitioner
    expect(await app.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
    await app.acceptConsent()
    await app.switchArea('Oncology')
    await app.signOut()
    if (loss === 'deployment leaves ACTIVE') await suspendOrganization(dsl, trialOrganization)
    else if (loss === 'trial archived in the catalog') await dsl.developer.setCatalogTrialStatus(aurora, 'ARCHIVED')
    else await dissociateTrial(dsl, p.email, trialOrganization, aurora)
    expect(await app.signIn(p.email, PASSWORD)).toBeNull()
    expect(APP_SCREENS, `${loss}: no choice is asked`).toContain((await app.screen()).screen)
    const place = await app.areaPlace()
    expect(place.activeArea, `${loss}: the first area in rank`).toBe('Psychiatry')
    expect(place.message, `${loss}: not told an access was lost`).toBeNull()
  }
})

test('T052 AC9 An area given by two attachments survives the loss of one', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  for (const lost of ['structure', 'trial'] as const) {
    const structureOrganization = await activeOrganization(dsl, 'Northfield Hospital')
    const trialOrganization = await activeOrganization(dsl, 'Riverside Cancer Centre')
    const p = await enroller(dsl, fixed, { organizations: [structureOrganization], on: dsl.device(`${lost} lost`).practitioner })
    const aurora = await openTrial(dsl, [structureOrganization, trialOrganization], 'AURORA-2')
    await affiliateToTrials(dsl, p.email, [{ trial: aurora, organization: trialOrganization, roles: ['Prescriber'] }])
    const kept = lost === 'structure'
      ? await patientEnrolledBy(dsl, fixed, trialOrganization, aurora, 'Oncology', `${lost} colleague`)
      : await patientEnrolledBy(dsl, fixed, structureOrganization, aurora, 'Oncology', `${lost} colleague`)
    await signInAgain(p.app, p.email)
    await p.app.openPatient(kept.trialIdentifier)
    expect(await p.app.patientRecord(), 'precondition: working on a patient record').not.toBeNull()
    if (lost === 'structure') await dsl.backOffice.changeStructureLifecycle(structureOrganization, p.structures[0], 'suspend')
    else await dissociateTrial(dsl, p.email, trialOrganization, aurora)
    await p.app.useApp()
    expect(APP_SCREENS, `${lost} lost: the session goes on`).toContain((await p.app.screen()).screen)
    const place = await p.app.areaPlace()
    expect(place.activeArea, `${lost} lost: still in Oncology`).toBe('Oncology')
    expect(place.message).toBeNull()
    await p.app.openPatient(kept.trialIdentifier)
    expect(await p.app.patientRecord(), `${lost} lost: the record is still reachable`).not.toBeNull()
  }
})

test('T052 AC10 A single reachable area across both kinds has nothing to switch', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const trialOrganization = await activeOrganization(dsl, 'Trial Hospital')
  const aurora = await openTrial(dsl, [trialOrganization], 'AURORA-2')
  await affiliateToTrials(dsl, p.email, [{ trial: aurora, organization: trialOrganization, roles: ['Prescriber'] }])
  await p.app.useApp()
  const place = await p.app.areaPlace()
  expect(place.activeArea).toBe('Oncology')
  expect(place.switchOffered).toBe(false)
})

test('T052 AC11 No active attachment of either kind gives no area', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const trialOrganization = await activeOrganization(dsl, 'Trial Hospital')
  const mind = await catalogTrial(dsl, 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
  await deployedTrial(dsl, trialOrganization, mind)
  await affiliateToTrials(dsl, p.email, [{ trial: mind, organization: trialOrganization, roles: ['Prescriber'] }])
  await p.app.signOut()
  await dsl.backOffice.changeStructureLifecycle(p.organizations[0], p.structures[0], 'suspend')
  expect(await p.app.signIn(p.email, PASSWORD)).toBeNull()
  const place = await p.app.areaPlace()
  expect(place.activeArea).toBeNull()
  expect(place.message ?? '').toMatch(/No active affiliation/i)
  fixed.text.same((place.message ?? '').replace(/^\s*No active affiliation\.?/i, ''), NO_AREA)
})

test('T052 AC12 My saved area is kept across the change', async ({ dsl, fixed }) => {
  // the state saved before the change cannot be built after it: the saved area is read with a trial attachment of a better-ranked area present
  const p = await enroller(dsl, fixed, { area: 'Psychiatry' })
  const gastro = await activeStructure(dsl, p.organizations[0], 'Gastroenterology unit', 'Gastroenterology')
  await dsl.backOffice.associateStructures(p.email, [{ organization: p.organizations[0], structure: gastro, roles: ['Telemonitoring operator'] }])
  await p.app.useApp()
  await p.app.switchArea('Gastroenterology')
  const trialOrganization = await activeOrganization(dsl, 'Trial Hospital')
  const aurora = await openTrial(dsl, [trialOrganization], 'AURORA-2')
  await affiliateToTrials(dsl, p.email, [{ trial: aurora, organization: trialOrganization, roles: ['Prescriber'] }])
  await signInAgain(p.app, p.email)
  expect((await p.app.areaPlace()).activeArea).toBe('Gastroenterology')
})
