import { test, expect, alias, judgedFrom } from '../fixed'
import type { IdentityFieldKind, NewPatient, PatientIdentityInput } from '../dsl'
import {
  activeOrganization,
  catalogTrial,
  dayIn,
  deployedTrial,
  draftStructure,
  enrol,
  enroller,
  fold,
  holds,
  nameAlias,
  newPractitioner,
  openTrial,
  PASSWORD,
  reducedPatient,
  typedOrganization,
  wholePatient,
} from './given'

const DUPLICATE_ID = 'This identifier is already used in this clinical trial.'
const IDENTIFIER_HELPER = 'Identifier of the patient in the clinical trial.'
const BAD_MONTH = 'Enter a date in mm/yyyy format.'
const MINOR = 'The patient must be of age.'
const DEIDENTIFIED = { dataRegime: 'de-identified data' as const, controlArms: [] }
const WHOLE_MANDATORY: IdentityFieldKind[] = ['birth name', 'birth first name', 'date of birth', 'sex']
const WHOLE_OPTIONAL: IdentityFieldKind[] = ['usage name', 'used first name', 'birth first names', 'IPP']
const REDUCED: IdentityFieldKind[] = ['birth name initial', 'birth first name initial', 'month and year of birth', 'sex']
const NOT_REDUCED: IdentityFieldKind[] = ['usage name', 'used first name', 'birth first names', 'date of birth', 'birth place', 'NIR', 'no NIR', 'IPP']
const REDUCED_LABELS = ['1st letter of the birth name', '1st letter of the birth first name', 'Month and year of birth', 'Sex']
const blocked = (practitioners: number, patients: number) =>
  new RegExp(`^\\s*Cannot delete: ${practitioners} practitioners? and ${patients} patients? are still associated with this organization\\. Detach them first\\.\\s*$`, 'i')

/** Opens the dialog, resolves the context of `patient` by hand and continues to the identity step. */
async function toIdentityStep(app: import('../dsl').Practitioner, patient: NewPatient) {
  await app.startAddingPatient()
  const context = await app.additionContext()
  if (context.organizationAsked && patient.organization) await app.chooseReferringOrganization(patient.organization)
  if (patient.trial && (await app.additionContext()).trial !== patient.trial) await app.chooseClinicalTrial(patient.trial)
  await app.enterTrialIdentifier(patient.trialIdentifier)
  const arm = (await app.additionContext()).arm
  if (arm.shown && arm.editable && patient.arm) await app.chooseControlArm(patient.arm)
  expect(await app.continuePatientAddition()).toBeNull()
}

const shownText = async (app: import('../dsl').Practitioner, refusal: string | null) => [refusal ?? '', ...(await app.additionIdentity()).errors].join(' ')

test('T042 AC1 A clinical trial identifier already used in that trial is refused', async ({ dsl, fixed }) => {
  const mine = await activeOrganization(dsl, 'Northfield Hospital')
  const other = await activeOrganization(dsl, 'Riverside Cancer Centre')
  const p = await enroller(dsl, fixed, { organizations: [mine, other] })
  const aurora = await openTrial(dsl, [mine, other], 'AURORA-2')
  const boreal = await openTrial(dsl, [mine], 'BOREAL-1')
  await p.app.useApp()
  const here = await enrol(p.app, wholePatient(aurora, {}, { organization: mine }))
  const there = await enrol(p.app, wholePatient(aurora, {}, { organization: other }))
  for (const taken of [here, there]) {
    const refusal = await p.app.addPatient(wholePatient(aurora, {}, { organization: mine, trialIdentifier: taken.trialIdentifier }))
    expect(holds(refusal, DUPLICATE_ID), `refusal read: ${refusal}`).toBe(true)
    for (const trait of [taken.identity.birthName!, taken.identity.birthFirstName!, taken.identity.dateOfBirth!]) {
      expect(fold(refusal ?? ''), 'the error shows nothing of the patient carrying the identifier').not.toContain(fold(trait))
    }
    await p.app.cancelPatientAddition()
  }
  expect(await p.app.addPatient(wholePatient(boreal, {}, { organization: mine, trialIdentifier: here.trialIdentifier }))).toBeNull()
})

test('T042 AC2 The identifier is the protocol\'s', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2', { controlArms: [] })
  await p.app.useApp()
  await p.app.startAddingPatient()
  const step = await p.app.additionContext()
  expect(step.trial, 'precondition: the single trial is resolved').toBe(trial)
  expect(step.identifier.shown).toBe(true)
  fixed.text.same(step.identifier.helper, IDENTIFIER_HELPER)
  expect(step.canContinue).toBe(false)
  expect(step.missing.length, 'told the identifier is missing').toBeGreaterThan(0)
  await p.app.continuePatientAddition()
  expect((await p.app.patientAddition()).step).toBe('Context')
  await p.app.cancelPatientAddition()
  expect(await p.app.addPatient(wholePatient(trial, {}, { trialIdentifier: alias('zz/ 42-é_#.') }))).toBeNull()
  expect(await p.app.addPatient(wholePatient(trial, {}, { trialIdentifier: alias('7') }))).toBeNull()
})

async function threeArmShapes(dsl: import('../dsl').Dsl, fixed: import('../fixed').Fixed) {
  const p = await enroller(dsl, fixed)
  const org = p.organizations
  const one = await openTrial(dsl, org, 'AURORA-2', { controlArms: ['Cohort 1'] })
  const none = await openTrial(dsl, org, 'BOREAL-1', { controlArms: [] })
  const several = await openTrial(dsl, org, 'CARDINAL-3', { controlArms: ['Arm A', 'Arm B'] })
  await p.app.useApp()
  return { p, one, none, several }
}

test('T042 AC3 A protocol with one arm is read, one with none shows nothing', async ({ dsl, fixed }) => {
  const { p, one, none, several } = await threeArmShapes(dsl, fixed)
  await p.app.startAddingPatient()
  await p.app.chooseClinicalTrial(one)
  let arm = (await p.app.additionContext()).arm
  expect(arm).toMatchObject({ shown: true, editable: false, value: 'Cohort 1' })
  await p.app.chooseClinicalTrial(none)
  arm = (await p.app.additionContext()).arm
  expect(arm.shown).toBe(false)
  await p.app.chooseClinicalTrial(several)
  await p.app.enterTrialIdentifier(alias('CAR-001'))
  let step = await p.app.additionContext()
  expect(step.arm.shown).toBe(true)
  expect(step.arm.editable).toBe(true)
  expect([...step.arm.options].sort()).toEqual(['Arm A', 'Arm B'])
  expect(step.canContinue).toBe(false)
  await p.app.chooseControlArm('Arm B')
  step = await p.app.additionContext()
  expect(step.canContinue).toBe(true)
  await p.app.cancelPatientAddition()
  expect(await p.app.addPatient(wholePatient(one))).toBeNull()
  expect(await p.app.addPatient(wholePatient(none))).toBeNull()
})

test('T042 AC3 A protocol with one arm is read, one with none shows nothing (the arm recorded, as listed)', async ({ dsl, fixed }) => {
  judgedFrom('T043')
  const { p, one, none } = await threeArmShapes(dsl, fixed)
  const withOne = await enrol(p.app, wholePatient(one))
  const withNone = await enrol(p.app, wholePatient(none))
  expect((await p.app.findPatientRow(withOne.trialIdentifier))?.controlArm).toBe('Cohort 1')
  expect((await p.app.findPatientRow(withNone.trialIdentifier))?.controlArm).toBe('-')
})

test('T042 AC4 An arm the trial does not declare is refused', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const [org] = p.organizations
  const trial = await openTrial(dsl, [org], 'AURORA-2', { controlArms: ['Arm A', 'Arm B'] })
  await p.app.useApp()
  const patient = wholePatient(trial, {}, { organization: org, arm: 'Arm Z' })
  expect(await p.app.requestPatientCreation({ ...patient, organization: org, trial })).toBeTruthy()
  // nothing was created: the same identity (duplicate prevention) and the same identifier (uniqueness) are still free
  expect(await p.app.addPatient({ ...patient, arm: 'Arm A' })).toBeNull()
})

test('T042 AC5 Enrol a patient under a trial that does not de-identify', async ({ dsl, fixed }) => {
  const org = await typedOrganization(dsl, 'CHU')
  const p = await enroller(dsl, fixed, { organizations: [org] })
  const trial = await openTrial(dsl, [org], 'BOREAL-1')
  await p.app.useApp()
  const patient = wholePatient(trial)
  await p.app.startAddingPatient()
  const contextLabels = (await p.app.additionContext()).fieldLabels
  await p.app.cancelPatientAddition()
  await toIdentityStep(p.app, patient)
  const step = await p.app.additionIdentity()
  const field = (kind: IdentityFieldKind) => step.fields.find((f) => f.kind === kind)
  for (const kind of WHOLE_MANDATORY) expect(field(kind)?.required, `${kind} is asked as mandatory`).toBe(true)
  for (const kind of WHOLE_OPTIONAL) expect(field(kind)?.required, `${kind} is asked as optional`).toBe(false)
  for (const kind of ['birth place', 'NIR', 'no NIR'] as const) expect(field(kind), `${kind} is asked for a French organization`).toBeDefined()
  for (const kind of ['birth name initial', 'birth first name initial', 'month and year of birth'] as const) expect(field(kind)).toBeUndefined()
  const labels = [...contextLabels, ...step.fields.map((f) => f.label)]
  expect(labels.filter((l) => /care team/i.test(l)), 'no care team is asked').toEqual([])
  await p.app.typePatientIdentity(patient.identity)
  expect(await p.app.confirmPatientAddition()).toBeNull()
  // not observable: "no message reached the patient" - the creation collects no e-mail address nor phone number to read an outbox for
})

test('T042 AC5 Enrol a patient under a trial that does not de-identify (NOT_INVITED, participation listed)', async ({ dsl, fixed }) => {
  judgedFrom('T043')
  const org = await typedOrganization(dsl, 'CHU')
  const p = await enroller(dsl, fixed, { organizations: [org] })
  const trial = await openTrial(dsl, [org], 'BOREAL-1')
  await p.app.useApp()
  const patient = await enrol(p.app, wholePatient(trial))
  const today = dayIn(await fixed.clock.now())
  const row = await p.app.findPatientRow(patient.trialIdentifier)
  expect(row).toMatchObject({ accountStatus: 'NOT_INVITED', trial, trialIdentifier: patient.trialIdentifier, controlArm: 'Arm A', includedOn: today })
  expect(row?.birthLastName).toBe(patient.identity.birthName)
})

test('T042 AC6 Enrol a patient under a trial that de-identifies', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2', DEIDENTIFIED)
  await p.app.useApp()
  const patient = reducedPatient(trial, { birthNameInitial: 'K', birthFirstNameInitial: 'R', monthOfBirth: '04/1970' })
  await toIdentityStep(p.app, patient)
  const step = await p.app.additionIdentity()
  expect(step.fields.map((f) => f.kind).sort()).toEqual([...REDUCED].sort())
  expect(step.fields.map((f) => fold(f.label)).sort()).toEqual(REDUCED_LABELS.map(fold).sort())
  for (const kind of NOT_REDUCED) expect(step.fields.find((f) => f.kind === kind), `${kind} is not offered`).toBeUndefined()
  await p.app.typePatientIdentity(patient.identity)
  expect(await p.app.confirmPatientAddition()).toBeNull()
})

test('T042 AC6 Enrol a patient under a trial that de-identifies (the reduced identity, as listed)', async ({ dsl, fixed }) => {
  judgedFrom('T043')
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2', DEIDENTIFIED)
  await p.app.useApp()
  const patient = await enrol(p.app, reducedPatient(trial, { birthNameInitial: 'K', birthFirstNameInitial: 'R', monthOfBirth: '04/1970' }))
  const row = await p.app.findPatientRow(patient.trialIdentifier)
  expect(row).toMatchObject({ birthLastName: 'K', birthFirstNames: 'R', dateOfBirth: '04/1970', accountStatus: 'NOT_INVITED', trial })
})

test('T042 AC7 An initial cannot hold more than one character', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2', DEIDENTIFIED)
  await p.app.useApp()
  await toIdentityStep(p.app, reducedPatient(trial))
  await p.app.typePatientIdentity({ birthNameInitial: 'Kx', birthFirstNameInitial: 'Ry' })
  let fields = (await p.app.additionIdentity()).fields
  expect(fields.find((f) => f.kind === 'birth name initial')?.value).toBe('K')
  expect(fields.find((f) => f.kind === 'birth first name initial')?.value).toBe('R')
  await p.app.pastePatientIdentity('birth name initial', 'Martin')
  await p.app.pastePatientIdentity('birth first name initial', 'Lucie')
  fields = (await p.app.additionIdentity()).fields
  expect(fields.find((f) => f.kind === 'birth name initial')?.value).toBe('M')
  expect(fields.find((f) => f.kind === 'birth first name initial')?.value).toBe('L')
})

test('T042 AC8 A badly formatted month shows the expected format', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2', DEIDENTIFIED)
  await p.app.useApp()
  const patient = reducedPatient(trial, { monthOfBirth: '13/1970' })
  await toIdentityStep(p.app, patient)
  await p.app.typePatientIdentity(patient.identity)
  const refusal = await p.app.confirmPatientAddition()
  const shown = await shownText(p.app, refusal)
  expect(holds(shown, BAD_MONTH), `shown: ${shown}`).toBe(true)
  expect((await p.app.patientAddition()).step).toBe('Completion')
})

test('T042 AC9 A month that could be a minor\'s is refused', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-06-15T10:00:00Z')
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2', DEIDENTIFIED)
  await p.app.useApp()
  const patient = reducedPatient(trial, { monthOfBirth: '06/2008' })
  await toIdentityStep(p.app, patient)
  await p.app.typePatientIdentity(patient.identity)
  const refusal = await p.app.confirmPatientAddition()
  const shown = await shownText(p.app, refusal)
  expect(holds(shown, MINOR), `shown: ${shown}`).toBe(true)
  expect((await p.app.patientAddition()).step).toBe('Completion')
  await p.app.typePatientIdentity({ monthOfBirth: '05/2008' })
  expect(await p.app.confirmPatientAddition()).toBeNull()
})

test('T042 AC10 Creation is unavailable until the mandatory fields are complete', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const whole = await openTrial(dsl, p.organizations, 'BOREAL-1', { controlArms: ['Arm A', 'Arm B'] })
  const reduced = await openTrial(dsl, p.organizations, 'AURORA-2', DEIDENTIFIED)
  await p.app.useApp()

  await p.app.startAddingPatient()
  await p.app.chooseClinicalTrial(whole)
  let context = await p.app.additionContext()
  expect(context.canContinue, 'no identifier, no arm').toBe(false)
  expect(context.missing.length).toBeGreaterThan(0)
  await p.app.enterTrialIdentifier(alias('BOR-001'))
  context = await p.app.additionContext()
  expect(context.canContinue, 'no arm').toBe(false)
  expect(context.missing.length).toBeGreaterThan(0)
  await p.app.chooseControlArm('Arm A')
  await p.app.enterTrialIdentifier('')
  context = await p.app.additionContext()
  expect(context.canContinue, 'no identifier').toBe(false)
  expect(context.missing.length).toBeGreaterThan(0)
  await p.app.cancelPatientAddition()

  const wholeFields: (keyof PatientIdentityInput)[] = ['birthName', 'birthFirstName', 'dateOfBirth', 'sex']
  for (const left of wholeFields) {
    const patient = wholePatient(whole)
    const { [left]: _missing, ...rest } = patient.identity
    await toIdentityStep(p.app, patient)
    await p.app.typePatientIdentity(rest)
    const step = await p.app.additionIdentity()
    expect(step.canAdd, `whole form without ${left}`).toBe(false)
    expect(step.missing.length, `told what is missing without ${left}`).toBeGreaterThan(0)
    expect(await p.app.confirmPatientAddition()).toBeTruthy()
    await p.app.typePatientIdentity({ [left]: patient.identity[left] })
    expect((await p.app.additionIdentity()).canAdd, 'usage name, used first name, birth first names and IPP left empty').toBe(true)
    await p.app.cancelPatientAddition()
  }

  const reducedFields: (keyof PatientIdentityInput)[] = ['birthNameInitial', 'birthFirstNameInitial', 'monthOfBirth', 'sex']
  for (const left of reducedFields) {
    const patient = reducedPatient(reduced)
    const { [left]: _missing, ...rest } = patient.identity
    await toIdentityStep(p.app, patient)
    await p.app.typePatientIdentity(rest)
    const step = await p.app.additionIdentity()
    expect(step.canAdd, `reduced form without ${left}`).toBe(false)
    expect(step.missing.length, `told what is missing without ${left}`).toBeGreaterThan(0)
    await p.app.typePatientIdentity({ [left]: patient.identity[left] })
    expect((await p.app.additionIdentity()).canAdd).toBe(true)
    await p.app.cancelPatientAddition()
  }
  expect(await p.app.addPatient(wholePatient(whole))).toBeNull()
})

test('T042 AC11 Duplicate identity prevention depends on the form', async ({ dsl, fixed }) => {
  const oncology = await activeOrganization(dsl, 'Northfield Hospital')
  const p = await enroller(dsl, fixed, { organizations: [oncology] })
  const reduced = await openTrial(dsl, [oncology], 'AURORA-2', DEIDENTIFIED)
  const whole = await openTrial(dsl, [oncology], 'BOREAL-1')
  await p.app.useApp()
  expect(await p.app.addPatient(reducedPatient(reduced))).toBeNull()
  expect(await p.app.addPatient(reducedPatient(reduced))).toBeNull()

  const first = await enrol(p.app, wholePatient(whole, { birthName: nameAlias("D'Almasso"), birthFirstName: nameAlias('Hélène') }))
  const psychiatry = await activeOrganization(dsl, 'Riverside Clinic')
  const q = await enroller(dsl, fixed, { organizations: [psychiatry], area: 'Psychiatry', on: dsl.device('psychiatry').practitioner })
  const mind = await openTrial(dsl, [psychiatry], 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
  await q.app.useApp()
  const twin = wholePatient(mind, {
    birthName: first.identity.birthName!.replace("'", '').toUpperCase(),
    birthFirstName: first.identity.birthFirstName!.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase(),
    dateOfBirth: first.identity.dateOfBirth,
    sex: first.identity.sex,
  })
  const refusal = await q.app.addPatient(twin)
  expect(refusal ?? '', 'the duplicate is blocked and the user told to contact support').toMatch(/support/i)
  for (const other of [first.trialIdentifier, oncology, whole]) expect(fold(refusal ?? ''), 'nothing of the matched record is disclosed').not.toContain(fold(other))
})

// not observable: T042 AC12 (No patient-facing message at creation) - the creation collects no e-mail address nor phone number, so there is no address to read an outbox for

test('T042 AC13 An organization or trial out of reach is refused', async ({ dsl, fixed }) => {
  const mine = await activeOrganization(dsl, 'Northfield Hospital')
  const foreign = await activeOrganization(dsl, 'Riverside Cancer Centre')
  const p = await enroller(dsl, fixed, { organizations: [mine] })
  const shared = await openTrial(dsl, [mine, foreign], 'AURORA-2')
  const elsewhere = await openTrial(dsl, [foreign], 'BOREAL-1')
  const draft = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, mine, draft)
  await p.app.useApp()
  const outOfReach = wholePatient(shared)
  expect(await p.app.requestPatientCreation({ ...outOfReach, organization: foreign, trial: shared })).toBeTruthy()
  const notDeployedHere = wholePatient(elsewhere)
  expect(await p.app.requestPatientCreation({ ...notDeployedHere, organization: mine, trial: elsewhere })).toBeTruthy()
  const notActiveHere = wholePatient(draft)
  expect(await p.app.requestPatientCreation({ ...notActiveHere, organization: mine, trial: draft })).toBeTruthy()
  // nothing was created: the identities (duplicate prevention) and the identifier under the shared trial (uniqueness) are still free
  expect(await p.app.addPatient(outOfReach)).toBeNull()
  expect(await p.app.addPatient({ ...notDeployedHere, trial: shared })).toBeNull()
  expect(await p.app.addPatient({ ...notActiveHere, trial: shared })).toBeNull()
})

test('T042 AC14 No therapeutic area, no creation', async ({ dsl, fixed }) => {
  const org = await activeOrganization(dsl)
  const able = await enroller(dsl, fixed, { organizations: [org] })
  const trial = await openTrial(dsl, [org])
  const lost = await enroller(dsl, fixed, { organizations: [org], on: dsl.device('no-area').practitioner })
  await dsl.backOffice.changeStructureLifecycle(org, lost.structures[0], 'suspend')
  await lost.app.signOut()
  expect(await lost.app.signIn(lost.email, PASSWORD)).toBeNull()
  expect((await lost.app.areaPlace()).activeArea, 'precondition: no area is open').toBeNull()
  const patient = wholePatient(trial)
  expect(await lost.app.requestPatientCreation({ ...patient, organization: org, trial })).toBeTruthy()
  await able.app.useApp()
  expect(await able.app.addPatient(patient), 'nothing was created: identity and identifier still free').toBeNull()
})

test('T042 AC15 At most one participation', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const [org] = p.organizations
  const first = await openTrial(dsl, [org], 'AURORA-2')
  const second = await openTrial(dsl, [org], 'BOREAL-1')
  await p.app.useApp()
  const patient = await enrol(p.app, wholePatient(first))
  const secondIdentifier = alias('BOR-001')
  expect(await p.app.requestPatientEnrollment(patient.trialIdentifier, { organization: org, trial: second, trialIdentifier: secondIdentifier, arm: 'Arm A' })).toBeTruthy()
  expect(await p.app.addPatient(wholePatient(second, {}, { trialIdentifier: secondIdentifier })), 'no second participation took the identifier').toBeNull()
})

test('T042 AC15 At most one participation (the record keeps its participation)', async ({ dsl, fixed }) => {
  judgedFrom('T046')
  const p = await enroller(dsl, fixed)
  const [org] = p.organizations
  const first = await openTrial(dsl, [org], 'AURORA-2')
  const second = await openTrial(dsl, [org], 'BOREAL-1')
  await p.app.useApp()
  const patient = await enrol(p.app, wholePatient(first))
  await p.app.requestPatientEnrollment(patient.trialIdentifier, { organization: org, trial: second, trialIdentifier: alias('BOR-001'), arm: 'Arm A' })
  await p.app.openPatient(patient.trialIdentifier)
  await p.app.openPatientSection('Clinical trial')
  const rows = (await p.app.participation()).rows
  expect(rows.map((r) => [r.trial, r.trialIdentifier])).toEqual([[first, patient.trialIdentifier]])
})

test('T042 AC16 An added patient is a member of their organization and holds their trial there', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const north = await activeOrganization(dsl, 'Northfield Hospital')
  const p = await enroller(dsl, fixed, { organizations: [north] })
  const colleague = await newPractitioner(dsl, 'Colleague', 'Tom')
  const unit = await draftStructure(dsl, north, 'Consultation unit')
  await bo.associateStructures(colleague.email, [{ organization: north, structure: unit, roles: ['Admin'] }])
  const aurora = await openTrial(dsl, [north], 'AURORA-2')
  await p.app.useApp()
  await enrol(p.app, wholePatient(aurora))
  await enrol(p.app, wholePatient(aurora))
  await bo.openOrganization(north)
  const del = (await bo.organizationLifecycle()).find((a) => a.action === 'delete')
  expect(del?.enabled).toBe(false)
  expect(del?.explanation ?? '').toMatch(blocked(2, 2))
  await bo.openDeployedTrial(north, aurora, 'General')
  const remove = (await bo.deployedTrialLifecycle()).find((a) => a.action === 'remove')
  expect(remove?.enabled ?? false).toBe(false)
  fixed.text.same(remove?.explanation, 'All practitioners and patients must be dissociated before the trial can be removed.')
})
