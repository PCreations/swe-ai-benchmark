import { test, expect } from '../fixed'
import { deployedTrial, enrol, fold, organizationIn, programTeam, TREATMENT_INFUSION, trialConducting, wholePatient } from './given'

const folded = (list: string[]) => list.map(fold).sort()

test('T079 AC1 The programs of the patient\'s clinical trial are offered', async ({ dsl, fixed }) => {
  const { trial, programs, scenarios, module } = await trialConducting(dsl, ['AURORA-2 Follow-up', 'AURORA-2 Quality of life'])
  const team = await programTeam(dsl, fixed, trial)
  const other = await trialConducting(dsl, ['Another trial program'], 'CARDINAL-3')
  await deployedTrial(dsl, team.organizations[0], other.trial, true)
  const patient = await enrol(team.app, wholePatient(trial, {}, { arm: 'Cohort 1' }))
  await team.app.openPatient(patient.trialIdentifier)
  await team.app.openProgramsInspector()
  await team.app.startProgramSelection()
  const selection = await team.app.programSelection()
  expect(folded(selection?.programs ?? []), `the two programs of AURORA-2 and no other, read ${JSON.stringify(selection?.programs)}`).toEqual(folded(programs))

  await team.app.designateProgram(programs[1])
  const preview = (await team.app.programSelection())?.preview
  expect(preview, 'a preview of the designated program is shown').toBeTruthy()
  const shown = JSON.stringify(preview)
  expect(preview!.scenarios.map((s) => fold(s.name)), `its scenarios, read ${shown}`).toEqual([fold(scenarios[1])])
  expect(fold(preview!.scenarios[0].anchor), `the patient event it anchors on, read ${shown}`).toContain(fold(TREATMENT_INFUSION))
  expect(preview!.scenarios[0].modules.map(fold), `the modules it expects, read ${shown}`).toEqual([fold(module)])

  await team.app.cancelProgramSelection()
  expect(await team.app.programSelection(), 'the dialog is left').toBeNull()
  await team.app.openPatient(patient.trialIdentifier)
  await team.app.openProgramsInspector()
  expect((await team.app.programsInspector())?.programs, 'the patient follows no program').toEqual([])
})

test('T079 AC2 Activate a program for a patient', async ({ dsl, fixed }) => {
  test.setTimeout(60_000)
  // 05:00 UTC on 2 November 2026 is still 1 November in America/Los_Angeles (2 November in Europe/Paris and in UTC)
  await fixed.clock.set('2026-11-02T05:00:00Z')
  const { trial, programs } = await trialConducting(dsl, ['AURORA-2 Follow-up', 'AURORA-2 Quality of life'])
  const organization = await organizationIn(dsl, 'America/Los_Angeles', 'Organization A')
  const team = await programTeam(dsl, fixed, trial, { organization })
  const patient = await enrol(team.app, wholePatient(trial, {}, { arm: 'Cohort 1' }))
  expect(await team.app.activateProgram(patient.trialIdentifier, programs[0])).toBeNull()

  await team.app.openPatient(patient.trialIdentifier)
  const button = await team.app.programsButton()
  expect(button?.count, `the record shows that the patient follows one program, read ${JSON.stringify(button)}`).toBe(1)
  await team.app.openProgramsInspector()
  const inspector = await team.app.programsInspector()
  expect(
    inspector?.programs.map((p) => [fold(p.name), p.activeSince]),
    `it lists the program, active since the day of activation in America/Los_Angeles, read ${JSON.stringify(inspector?.programs)}`,
  ).toEqual([[fold(programs[0]), '2026-11-01']])
  // not observable: the care pathway's time zone itself, the template reference and who activated it and when are shown nowhere;
  // the activation day read in America/Los_Angeles is what shows the patient's time zone
})

// not observable: T079 AC3 (A patient whose care pathway already exists) - a care pathway opens at a patient's first program activation,
// a patient follows at most one program and an activation cannot be undone, so a patient holding a care pathway and following no program
// cannot be built
