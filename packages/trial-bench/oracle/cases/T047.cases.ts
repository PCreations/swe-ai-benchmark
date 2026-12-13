import { test, expect, alias } from '../fixed'
import type { Dsl, NewPatient, Practitioner } from '../dsl'
import type { Fixed } from '../fixed'
import { enrol, enroller, fold, holds, openTrial, wholePatient } from './given'

const DUPLICATE_ID = 'This identifier is already used in this clinical trial.'
const REQUIRED_ID = 'The identifier is required.'

async function onParticipation(app: Practitioner, patient: NewPatient) {
  await app.openPatient(patient.trialIdentifier)
  await app.openPatientSection('Clinical trial')
  return (await app.participation()).rows
}

async function enrolled(dsl: Dsl, fixed: Fixed, controlArms: string[] = ['Arm A', 'Arm B']) {
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2', { controlArms })
  await p.app.useApp()
  const patient = await enrol(p.app, wholePatient(trial, {}, { trialIdentifier: alias('AUR-014'), arm: controlArms[0] }))
  return { p, trial, patient }
}

test('T047 AC1 Correct the identifier a protocol attributed', async ({ dsl, fixed }) => {
  const { p, patient } = await enrolled(dsl, fixed)
  const [before] = await onParticipation(p.app, patient)
  const corrected = alias('AUR-021')
  await p.app.startEditingParticipation()
  await p.app.editParticipation({ identifier: corrected })
  expect(await p.app.saveParticipation()).toBeNull()
  const [after] = await onParticipation(p.app, { ...patient, trialIdentifier: corrected })
  expect(after.trialIdentifier).toBe(corrected)
  expect(after.participation, 'state and start date unchanged').toBe(before.participation)
  expect(after.trial).toBe(before.trial)
  // not observable: who changed it and when is kept internally, the record shows no history in this version
})

test('T047 AC2 Correct the arm where the protocol declares several', async ({ dsl, fixed }) => {
  const { p, patient } = await enrolled(dsl, fixed)
  await onParticipation(p.app, patient)
  await p.app.startEditingParticipation()
  const edit = (await p.app.participationEdit())!
  expect(edit.armOffered).toBe(true)
  expect([...edit.armOptions].sort()).toEqual(['Arm A', 'Arm B'])
  await p.app.editParticipation({ arm: 'Arm B' })
  expect(await p.app.saveParticipation()).toBeNull()
  expect((await onParticipation(p.app, patient))[0].arm).toBe('Arm B')

  for (const arms of [['Cohort 1'], []]) {
    const other = await enrolled(dsl, fixed, arms)
    await onParticipation(other.p.app, other.patient)
    await other.p.app.startEditingParticipation()
    expect((await other.p.app.participationEdit())!.armOffered, `no arm control with arms ${JSON.stringify(arms)}`).toBe(false)
  }
})

test('T047 AC3 The trial and the start date are not editable', async ({ dsl, fixed }) => {
  const { p, trial, patient } = await enrolled(dsl, fixed)
  const [before] = await onParticipation(p.app, patient)
  await p.app.startEditingParticipation()
  const edit = (await p.app.participationEdit())!
  expect(edit.trial).toEqual({ value: trial, editable: false })
  expect(edit.startDate.editable).toBe(false)
  expect(edit.startDate.value).toBeTruthy()
  expect(fold(before.participation)).toContain(fold(edit.startDate.value))
  const corrected = alias('AUR-021')
  await p.app.editParticipation({ identifier: corrected })
  expect(await p.app.saveParticipation()).toBeNull()
  const [after] = await onParticipation(p.app, { ...patient, trialIdentifier: corrected })
  expect(after.trial).toBe(trial)
  expect(after.participation).toBe(before.participation)
})

test('T047 AC4 An identifier already used in that trial blocks the save', async ({ dsl, fixed }) => {
  const { p, trial, patient } = await enrolled(dsl, fixed)
  const other = await enrol(p.app, wholePatient(trial, {}, { trialIdentifier: alias('AUR-007') }))
  const otherTrial = await openTrial(dsl, p.organizations, 'BOREAL-1')
  await p.app.useApp()
  const elsewhere = await enrol(p.app, wholePatient(otherTrial, {}, { trialIdentifier: alias('BOR-007') }))
  await onParticipation(p.app, patient)
  await p.app.startEditingParticipation()
  await p.app.editParticipation({ identifier: other.trialIdentifier })
  const refusal = await p.app.saveParticipation()
  const shown = [refusal ?? '', ...((await p.app.participationEdit())?.errors ?? [])].join(' ')
  expect(holds(shown, DUPLICATE_ID), `shown: ${shown}`).toBe(true)
  for (const trait of [other.identity.birthName!, other.identity.birthFirstName!]) expect(fold(shown)).not.toContain(fold(trait))
  await p.app.cancelParticipationEdit()
  expect((await onParticipation(p.app, patient))[0].trialIdentifier).toBe(patient.trialIdentifier)

  await p.app.startEditingParticipation()
  await p.app.editParticipation({ identifier: elsewhere.trialIdentifier })
  expect(await p.app.saveParticipation()).toBeNull()
  expect((await p.app.participation()).rows[0].trialIdentifier).toBe(elsewhere.trialIdentifier)
})

test('T047 AC5 An empty identifier blocks the save', async ({ dsl, fixed }) => {
  const { p, patient } = await enrolled(dsl, fixed)
  await onParticipation(p.app, patient)
  await p.app.startEditingParticipation()
  await p.app.editParticipation({ identifier: '' })
  const refusal = await p.app.saveParticipation()
  const shown = [refusal ?? '', ...((await p.app.participationEdit())?.errors ?? [])].join(' ')
  expect(refusal, 'the save is refused').toBeTruthy()
  expect(holds(shown, REQUIRED_ID), `shown: ${shown}`).toBe(true)
  await p.app.cancelParticipationEdit()
  expect((await onParticipation(p.app, patient))[0].trialIdentifier).toBe(patient.trialIdentifier)
})

test('T047 AC6 Every correction is kept', async ({ dsl, fixed }) => {
  const { p, patient } = await enrolled(dsl, fixed)
  const first = alias('AUR-021')
  const second = alias('AUR-022')
  await onParticipation(p.app, patient)
  for (const identifier of [first, second]) {
    await p.app.startEditingParticipation()
    await p.app.editParticipation({ identifier })
    expect(await p.app.saveParticipation()).toBeNull()
  }
  // not observable: the two kept corrections (author, moment, value replaced, value set) are internal, never displayed in this version
  const rows = await onParticipation(p.app, { ...patient, trialIdentifier: second })
  expect(rows.map((r) => r.trialIdentifier)).toEqual([second])
  const shown = JSON.stringify(await p.app.participation())
  for (const former of [patient.trialIdentifier, first]) expect(shown, `the section shows no history (found ${former})`).not.toContain(former)
})

test('T047 AC7 Cancelling discards what was typed', async ({ dsl, fixed }) => {
  const { p, patient } = await enrolled(dsl, fixed)
  const [before] = await onParticipation(p.app, patient)
  await p.app.startEditingParticipation()
  await p.app.editParticipation({ identifier: alias('AUR-099'), arm: 'Arm B' })
  await p.app.cancelParticipationEdit()
  const [after] = await onParticipation(p.app, patient)
  expect(after).toMatchObject({ trialIdentifier: before.trialIdentifier, arm: before.arm, participation: before.participation })
  await p.app.startEditingParticipation()
  const edit = (await p.app.participationEdit())!
  expect(edit.identifier).toBe(patient.trialIdentifier)
  expect(edit.arm).toBe('Arm A')
})
