import { test, expect } from '../fixed'
import type { LabelledValue, NewPatient, PatientRecordView } from '../dsl'
import { activeOrganization, enrol, enroller, fold, nameAlias, openTrial, typedOrganization, wholePatient } from './given'

const trait = (record: PatientRecordView, label: string): LabelledValue | undefined => record.identityTraits.find((t) => fold(t.label) === fold(label))
const letters = (s: string) => [...s.replace(/[^\p{L}]/gu, '').toUpperCase()].sort()

test('T044 AC1 The identity banner follows the identity display rules', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2')
  await p.app.useApp()
  const used = await enrol(p.app, wholePatient(trial, { birthName: nameAlias('Dalmasso'), birthFirstName: nameAlias('Anne'), usageName: nameAlias('Vasseur'), usedFirstName: nameAlias('Cecile') }))
  const plain = await enrol(p.app, wholePatient(trial, { birthName: nameAlias('Bernard'), birthFirstName: nameAlias('Lucie') }))
  const cases: [NewPatient, string, string][] = [
    [used, used.identity.usageName!, used.identity.usedFirstName!],
    [plain, plain.identity.birthName!, plain.identity.birthFirstName!],
  ]
  for (const [patient, lastName, firstName] of cases) {
    await p.app.openPatient(patient.trialIdentifier)
    const record = (await p.app.patientRecord())!
    expect(record, 'the record is shown').not.toBeNull()
    expect(letters(record.avatarInitials), `avatar reads ${record.avatarInitials}`).toEqual([lastName[0], firstName[0]].map((c) => c.toUpperCase()).sort())
    expect(fold(record.title)).toContain(fold(lastName))
    expect(fold(record.title)).toContain(fold(firstName))
    expect(trait(record, 'Birth name')?.value).toBe(patient.identity.birthName)
    expect(trait(record, 'Birth first name')?.value).toBe(patient.identity.birthFirstName)
    expect(trait(record, 'Date of birth')?.value).toBe('15/03/1962')
    expect(fold(trait(record, 'Sex')?.value ?? '')).toBe('female')
  }
  await p.app.openPatient(used.trialIdentifier)
  expect(fold((await p.app.patientRecord())!.title), 'the used name, not the birth name, is the title').not.toContain(fold(used.identity.birthName!))
})

test('T044 AC2 The IPP is shown within the banner', async ({ dsl, fixed }) => {
  const org = await typedOrganization(dsl, 'CHU')
  const p = await enroller(dsl, fixed, { organizations: [org] })
  const trial = await openTrial(dsl, [org], 'AURORA-2')
  await p.app.useApp()
  const withIpp = await enrol(p.app, wholePatient(trial, { ipp: '0042-03-456' }))
  const withoutIpp = await enrol(p.app, wholePatient(trial))
  await p.app.openPatient(withIpp.trialIdentifier)
  let record = (await p.app.patientRecord())!
  expect(record.identifiers.find((i) => /\bIPP\b/i.test(i.label))?.value).toBe('0042-03-456')
  expect(record.identityTraits.map((t) => t.value), 'the IPP is not an identity trait').not.toContain('0042-03-456')
  await p.app.openPatient(withoutIpp.trialIdentifier)
  record = (await p.app.patientRecord())!
  expect(record.identifiers.filter((i) => /\bIPP\b/i.test(i.label))).toEqual([])
})

test('T044 AC3 Reach the patient\'s information from the record', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2')
  await p.app.useApp()
  const patient = await enrol(p.app, wholePatient(trial))
  await p.app.openPatient(patient.trialIdentifier)
  await p.app.openPatientInformation()
  const sections = (await p.app.patientSections()).map(fold)
  for (const section of ['Identity', 'Care team', 'Clinical trial']) expect(sections, `the "${section}" section is gathered`).toContain(fold(section))
})

test('T044 AC4 Return to the patient list', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2')
  await p.app.useApp()
  const patient = await enrol(p.app, wholePatient(trial))
  await p.app.openPatient(patient.trialIdentifier)
  await p.app.backToPatientList()
  expect(await p.app.patientRecord()).toBeNull()
  expect((await p.app.screen()).screen).toBe('patients view')
})

test('T044 AC5 A practitioner cannot reach a patient outside their reach', async ({ dsl, fixed }) => {
  const mine = await activeOrganization(dsl, 'Northfield Hospital')
  const other = await activeOrganization(dsl, 'Riverside Cancer Centre')
  const p = await enroller(dsl, fixed, { organizations: [mine] })
  const oncology = await openTrial(dsl, [mine, other], 'AURORA-2')
  const psychiatry = await openTrial(dsl, [mine], 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
  const elsewhere = await enroller(dsl, fixed, { organizations: [other], on: dsl.device('other organization').practitioner })
  const otherArea = await enroller(dsl, fixed, { organizations: [mine], area: 'Psychiatry', on: dsl.device('other area').practitioner })
  const addresses: { address: string; patient: NewPatient }[] = []
  for (const [q, trial] of [[elsewhere, oncology], [otherArea, psychiatry]] as const) {
    await q.app.useApp()
    const patient = await enrol(q.app, wholePatient(trial))
    await q.app.openPatient(patient.trialIdentifier)
    addresses.push({ address: await q.app.retainPatientRecordAddress(), patient })
  }
  await p.app.useApp()
  await p.app.openPatientRecordAt(await p.app.unknownPatientRecordAddress())
  const unknown = await p.app.patientRecordError()
  expect(unknown, 'an unknown patient shows the generic error').not.toBeNull()
  for (const { address, patient } of addresses) {
    await p.app.openPatientRecordAt(address)
    expect(await p.app.patientRecord()).toBeNull()
    const error = await p.app.patientRecordError()
    expect(error?.message, 'a generic not-authorized error is shown').toBeTruthy()
    expect(error?.retryOffered).toBe(true)
    expect(fold(error!.message), 'the error is the one an unknown patient gets').toBe(fold(unknown!.message))
    for (const value of [patient.identity.birthName!, patient.identity.birthFirstName!, patient.trialIdentifier]) expect(fold(error!.message)).not.toContain(fold(value))
  }
})
