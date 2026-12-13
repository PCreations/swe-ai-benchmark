import type { Practitioner, ProgramsButtonView } from '../dsl'
import { test, expect, alias } from '../fixed'
import { colleagueOf, enrol, fold, holds, programTeam, QOL_PROGRAM, reducedPatient, trialConducting, wholePatient } from './given'

/** Whether the button tells that the patient follows no program: a count of zero, or no count and words saying so. */
const followsNone = (button: ProgramsButtonView | null) => button?.count === 0 || (button?.count === null && holds(button?.text, 'no program'))

/** Opens the patient's record and its programs inspector. */
async function programsOf(app: Practitioner, trialIdentifier: string) {
  await app.openPatient(trialIdentifier)
  await app.openProgramsInspector()
  const inspector = await app.programsInspector()
  expect(inspector, 'the programs inspector opens').not.toBeNull()
  return inspector!
}

test('T080 AC1 Read the programs a patient follows', async ({ dsl, fixed }) => {
  test.setTimeout(60_000)
  await fixed.clock.set('2026-11-02T10:00:00Z')
  const team = await programTeam(dsl, fixed, 'AURORA-2')
  const patient = await enrol(team.app, reducedPatient('AURORA-2', {}, { arm: 'Cohort 1' }))
  expect(await team.app.activateProgram(patient.trialIdentifier, QOL_PROGRAM), 'precondition: Patient A follows the Quality of Life follow-up program').toBeNull()
  await team.app.openPatient(patient.trialIdentifier)
  const button = await team.app.programsButton()
  expect(button?.count, `I am told that Patient A follows one program, read ${JSON.stringify(button)}`).toBe(1)
  expect(button?.highlighted, 'that count stands out as active monitoring').toBe(true)
  const inspector = await programsOf(team.app, patient.trialIdentifier)
  expect(inspector.programs.length, `one program, read ${JSON.stringify(inspector.programs)}`).toBe(1)
  expect(fold(inspector.programs[0].name), 'the Quality of Life follow-up program').toContain(fold('Quality of Life follow-up'))
  expect(inspector.programs[0].activeSince, 'active since 02/11/2026').toBe('2026-11-02')
})

test('T080 AC2 A patient following no program', async ({ dsl, fixed }) => {
  const { trial } = await trialConducting(dsl, ['AURORA-2 Follow-up'])
  const team = await programTeam(dsl, fixed, trial)
  const patient = await enrol(team.app, wholePatient(trial, {}, { arm: 'Cohort 1' }))
  await team.app.openPatient(patient.trialIdentifier)
  const button = await team.app.programsButton()
  expect(followsNone(button), `I am told that Patient B follows no program, read ${JSON.stringify(button)}`).toBe(true)
  expect(button?.highlighted, 'that count does not stand out as active monitoring').toBe(false)
  const inspector = await programsOf(team.app, patient.trialIdentifier)
  expect(inspector.programs, 'no program is listed').toEqual([])
  expect(holds(inspector.emptyMessage, 'follows no program yet'), `I am told that Patient B follows no program yet, read "${inspector.emptyMessage}"`).toBe(true)
})

test('T080 AC3 Reading does not require a clinical trial membership', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  const { trial, programs } = await trialConducting(dsl, ['AURORA-2 Follow-up'])
  const team = await programTeam(dsl, fixed, trial)
  const patient = await enrol(team.app, wholePatient(trial, {}, { arm: 'Cohort 1' }))
  expect(await team.app.activateProgram(patient.trialIdentifier, programs[0]), 'precondition: Patient A follows a program').toBeNull()
  const reader = await colleagueOf(dsl, fixed, team)
  const inspector = await programsOf(reader, patient.trialIdentifier)
  expect(inspector.programs.map((p) => fold(p.name)), 'a practitioner of the structure, not affiliated to the trial, sees the program').toEqual([fold(programs[0])])
})

test('T080 AC4 A patient I cannot reach', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  const { trial, programs } = await trialConducting(dsl, ['AURORA-2 Follow-up'])
  const team = await programTeam(dsl, fixed, trial, { on: dsl.device(alias('care team')).practitioner })
  const patient = await enrol(team.app, wholePatient(trial, {}, { arm: 'Cohort 1' }))
  expect(await team.app.activateProgram(patient.trialIdentifier, programs[0]), 'precondition: Patient C follows a program').toBeNull()
  await team.app.openPatient(patient.trialIdentifier)
  const address = await team.app.retainPatientRecordAddress()

  const outsider = (await programTeam(dsl, fixed, (await trialConducting(dsl, ['Other follow-up'], 'BOREAL-1')).trial)).app
  const unknownAddress = await outsider.unknownPatientRecordAddress()
  await outsider.openPatientRecordAt(unknownAddress)
  const unknown = await outsider.patientRecordError()
  expect(unknown, 'precondition: an unknown patient shows an error').not.toBeNull()
  await outsider.openPatientRecordAt(address)
  expect(await outsider.patientRecord(), 'no record of Patient C is shown').toBeNull()
  expect(fold((await outsider.patientRecordError())?.message ?? ''), 'refused as if Patient C did not exist').toBe(fold(unknown!.message))
  expect(await outsider.programsButton(), 'nothing tells me whether Patient C follows a program').toBeNull()

  const read = await outsider.requestPatientPrograms(address)
  const readUnknown = await outsider.requestPatientPrograms(unknownAddress)
  expect(read.programs, 'the programs of Patient C are not returned').toBeNull()
  expect(read.error, 'reading them directly is refused').toBeTruthy()
  expect(fold(read.error ?? ''), 'with the error an unknown patient gets').toBe(fold(readUnknown.error ?? ''))
})
