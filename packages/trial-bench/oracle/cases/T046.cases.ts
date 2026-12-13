import { test, expect, alias } from '../fixed'
import { dayIn, enrol, enroller, fold, openTrial, reducedPatient, typedOrganization, wholePatient } from './given'

const isIpp = (label: string) => /\bIPP\b/i.test(label)

test('T046 AC1 Read the participation of a patient enrolled in a clinical trial', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const aurora = await openTrial(dsl, p.organizations, 'AURORA-2', { controlArms: ['Cohort 1', 'Cohort 2', 'Cohort 3', 'Cohort 4'] })
  await p.app.useApp()
  const patient = await enrol(p.app, wholePatient(aurora, {}, { trialIdentifier: alias('AUR-014'), arm: 'Cohort 1' }))
  const since = dayIn(await fixed.clock.now())
  await p.app.openPatient(patient.trialIdentifier)
  await p.app.openPatientInformation()
  expect((await p.app.patientSections()).map(fold)).toContain('clinical trial')
  await p.app.openPatientSection('Clinical trial')
  const section = await p.app.participation()
  expect(section.rows).toHaveLength(1)
  const [row] = section.rows
  expect(row).toMatchObject({ trial: aurora, trialIdentifier: patient.trialIdentifier, arm: 'Cohort 1' })
  expect(row.participation, 'the participation reads as ongoing').toMatch(/ongoing/i)
  expect(fold(row.participation), `the participation reads since ${since}`).toContain(fold(`since ${since}`))
})

test('T046 AC2 The banner carries the identifiers the patient actually has', async ({ dsl, fixed }) => {
  const org = await typedOrganization(dsl, 'CHU')
  const p = await enroller(dsl, fixed, { organizations: [org] })
  const whole = await openTrial(dsl, [org], 'BOREAL-1')
  const reduced = await openTrial(dsl, [org], 'AURORA-2', { dataRegime: 'de-identified data', controlArms: [] })
  await p.app.useApp()
  const withIpp = await enrol(p.app, wholePatient(whole, { ipp: '0042-03-456' }))
  const deidentified = await enrol(p.app, reducedPatient(reduced))

  await p.app.openPatient(withIpp.trialIdentifier)
  let values = (await p.app.patientRecord())!.identifiers
  expect(values.map((i) => i.value)).toContain(withIpp.trialIdentifier)
  expect(values.find((i) => isIpp(i.label))?.value).toBe('0042-03-456')

  await p.app.openPatient(deidentified.trialIdentifier)
  values = (await p.app.patientRecord())!.identifiers
  expect(values.map((i) => i.value)).toContain(deidentified.trialIdentifier)
  expect(values.filter((i) => isIpp(i.label))).toEqual([])
})

test('T046 AC3 A protocol with no arm reads as having none', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'BOREAL-1', { controlArms: [] })
  await p.app.useApp()
  const patient = await enrol(p.app, wholePatient(trial))
  await p.app.openPatient(patient.trialIdentifier)
  await p.app.openPatientSection('Clinical trial')
  const section = await p.app.participation()
  expect(section.rows.map((r) => r.arm)).toEqual(['-'])
  expect(section.armSettable).toBe(false)
  expect(section.missing.filter((m) => /\barm\b/i.test(m)), 'the arm is not counted among what is missing').toEqual([])
})
