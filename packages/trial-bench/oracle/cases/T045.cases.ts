import { test, expect } from '../fixed'
import type { Dsl, IdentityFieldKind, PatientIdentityInput } from '../dsl'
import type { Fixed } from '../fixed'
import { enrol, enroller, fold, holds, openTrial, reducedPatient } from './given'

const REQUIRED = 'This field is required and cannot be emptied.'
const REDUCED: IdentityFieldKind[] = ['birth name initial', 'birth first name initial', 'month and year of birth', 'sex']
const REDUCED_LABELS = ['1st letter of the birth name', '1st letter of the birth first name', 'Month and year of birth', 'Sex']
const NOT_OFFERED: IdentityFieldKind[] = ['usage name', 'used first name', 'birth first names', 'date of birth', 'birth place', 'NIR', 'no NIR']

async function onIdentity(dsl: Dsl, fixed: Fixed) {
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2', { dataRegime: 'de-identified data', controlArms: [] })
  await p.app.useApp()
  const patient = await enrol(p.app, reducedPatient(trial, { birthNameInitial: 'K', birthFirstNameInitial: 'R', monthOfBirth: '04/1970', sex: 'Female' }))
  const open = async () => {
    await p.app.openPatient(patient.trialIdentifier)
    await p.app.openPatientSection('Identity')
  }
  await open()
  const value = async (kind: IdentityFieldKind) => (await p.app.identitySection()).fields.find((f) => f.kind === kind)?.value
  return { app: p.app, patient, open, value }
}

test('T045 AC1 The identity section of a de-identified patient', async ({ dsl, fixed }) => {
  const { app } = await onIdentity(dsl, fixed)
  const section = await app.identitySection()
  expect(section.fields.map((f) => f.kind).sort()).toEqual([...REDUCED].sort())
  expect(section.fields.map((f) => fold(f.label)).sort()).toEqual(REDUCED_LABELS.map(fold).sort())
  for (const kind of NOT_OFFERED) expect(section.fields.find((f) => f.kind === kind), `${kind} is not offered`).toBeUndefined()
  const values = Object.fromEntries(section.fields.map((f) => [f.kind, f.value]))
  expect(values['birth name initial']).toBe('K')
  expect(values['birth first name initial']).toBe('R')
  expect(values['month and year of birth']).toBe('04/1970')
})

test('T045 AC2 Correct an initial', async ({ dsl, fixed }) => {
  const { app, open, value } = await onIdentity(dsl, fixed)
  await app.editPatientIdentity({ birthNameInitial: 'Lx' })
  expect(await value('birth name initial'), 'the field never holds more than one character').toBe('L')
  await app.pastePatientIdentity('birth first name initial', 'Sophie')
  expect(await value('birth first name initial'), 'a pasted value is cut to its first character').toBe('S')
  expect(await app.savePatientIdentity()).toBeNull()
  await open()
  expect(await value('birth name initial')).toBe('L')
  expect(await value('birth first name initial')).toBe('S')
})

test('T045 AC3 The adult rule holds on an edit', async ({ dsl, fixed }) => {
  await fixed.clock.set('2026-06-15T10:00:00Z')
  const { app, open, value } = await onIdentity(dsl, fixed)
  await app.editPatientIdentity({ monthOfBirth: '06/2008' })
  const refusal = await app.savePatientIdentity()
  const shown = [refusal ?? '', ...(await app.identitySection()).errors].join(' ')
  expect(refusal, 'the save is refused').toBeTruthy()
  expect(shown, `the error says the patient must be of age, shown: ${shown}`).toMatch(/of age/i)
  await app.cancelPatientIdentity()
  await open()
  expect(await value('month and year of birth')).toBe('04/1970')
})

test('T045 AC4 A mandatory field cannot be emptied', async ({ dsl, fixed }) => {
  const { app, open, value } = await onIdentity(dsl, fixed)
  const emptied: [IdentityFieldKind, PatientIdentityInput, string][] = [
    ['birth name initial', { birthNameInitial: '' }, 'K'],
    ['birth first name initial', { birthFirstNameInitial: '' }, 'R'],
    ['month and year of birth', { monthOfBirth: '' }, '04/1970'],
    ['sex', { sex: '' }, 'Female'],
  ]
  for (const [kind, change, kept] of emptied) {
    await app.editPatientIdentity(change)
    const refusal = await app.savePatientIdentity()
    const shown = [refusal ?? '', ...(await app.identitySection()).errors].join(' ')
    expect(refusal, `emptying ${kind} is refused`).toBeTruthy()
    expect(holds(shown, REQUIRED), `shown: ${shown}`).toBe(true)
    await app.cancelPatientIdentity()
    await open()
    expect(fold((await value(kind)) ?? ''), `${kind} keeps its value`).toBe(fold(kept))
  }
})

test('T045 AC5 The section edits with an explicit save', async ({ dsl, fixed }) => {
  const { app, open, value } = await onIdentity(dsl, fixed)
  expect((await app.identitySection()).unsaved).toBe(false)
  await app.editPatientIdentity({ birthNameInitial: 'L' })
  let section = await app.identitySection()
  expect(section.unsaved).toBe(true)
  expect(section.actions.map(fold)).toEqual(expect.arrayContaining(['save', 'cancel']))
  await app.cancelPatientIdentity()
  section = await app.identitySection()
  expect(section.unsaved).toBe(false)
  expect(await value('birth name initial')).toBe('K')
  await open()
  expect(await value('birth name initial'), 'nothing was persisted').toBe('K')

  for (const means of ['another section', 'reload'] as const) {
    await app.editPatientIdentity({ birthNameInitial: 'L' })
    const prompt = await app.leave(means)
    expect(prompt.prompted, `leaving by ${means} warns`).toBe(true)
    await app.answerLeavePrompt('stay')
    expect(await value('birth name initial'), 'staying keeps the change').toBe('L')
    await app.cancelPatientIdentity()
  }
})
