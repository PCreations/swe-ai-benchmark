import type { DeployedTrialTableView } from '../dsl'
import { test, expect, judgedFrom } from '../fixed'
import {
  activeOrganization,
  catalogTrial,
  deployedTrial,
  fold,
  holds,
  infusionScenario,
  ownProgramTemplate,
  programModule,
  programTeam,
  QOL_PROGRAM,
  enrol,
  trialConducting,
  wholePatient,
} from './given'

const SEEDED_MODULES = ['Symptom questionnaire A', 'Symptom questionnaire B', 'Vital signs', 'Daily Living and Wellbeing Questionnaire (30 items)', 'Neurological screening']
const DEFINED_IN = 'Defined in the clinical trials catalog'

const names = (view: DeployedTrialTableView) => view.rows.map((r) => r.name)
const folded = (list: string[]) => list.map(fold).sort()
const definedInCatalog = (view: DeployedTrialTableView) => view.definedInStatements.some((s) => holds(s, DEFINED_IN))

test('T078 AC1 Associate a Program Template with a clinical trial', async ({ dsl }) => {
  const module = await programModule(dsl)
  const template = await ownProgramTemplate(dsl, 'AURORA-2 Follow-up', [module])
  const active = await catalogTrial(dsl, 'AURORA-2', { controlArms: ['Cohort 1', 'Cohort 2', 'Cohort 3', 'Cohort 4'] })
  expect(await dsl.developer.trialProgramTemplates(active), 'precondition: it references no Program Template').toEqual([])
  expect(await dsl.developer.associateProgramTemplates(active, [template.name])).toBeNull()
  expect(await dsl.developer.trialProgramTemplates(active), 'the ACTIVE trial references it').toEqual([template.name])
  // not observable: who made the association and when are recorded but shown nowhere (the back-office has no sign-in)

  const draft = await catalogTrial(dsl, 'CARDINAL-3', { status: 'DRAFT' })
  expect(await dsl.developer.associateProgramTemplates(draft, [template.name])).toBeNull()
  expect(await dsl.developer.trialProgramTemplates(draft), 'the DRAFT trial references it').toEqual([template.name])
})

test('T078 AC2 Several Program Templates on one clinical trial', async ({ dsl }) => {
  const { trial, programs, module } = await trialConducting(dsl, ['AURORA-2 Follow-up'])
  const second = await ownProgramTemplate(dsl, 'AURORA-2 Quality of life', [module])
  expect(await dsl.developer.associateProgramTemplates(trial, [second.name])).toBeNull()
  expect(folded(await dsl.developer.trialProgramTemplates(trial)), 'it references both').toEqual(folded([programs[0], second.name]))
})

test('T078 AC3 The whole trial, never an arm', async ({ dsl }) => {
  // the operation takes no control arm at all: no control arm is asked for by construction
  const { trial, programs } = await trialConducting(dsl, ['AURORA-2 Follow-up'])
  expect(await dsl.developer.trialProgramTemplates(trial), 'AURORA-2 references it').toEqual(programs)
})

test('T078 AC3 The whole trial, never an arm (offered to the patients of every arm)', async ({ dsl, fixed }) => {
  judgedFrom('T079')
  test.setTimeout(90_000)
  const { trial, programs } = await trialConducting(dsl, ['AURORA-2 Follow-up'])
  const team = await programTeam(dsl, fixed, trial)
  for (const arm of ['Cohort 1', 'Cohort 4']) {
    const patient = await enrol(team.app, wholePatient(trial, {}, { arm }))
    await team.app.openPatient(patient.trialIdentifier)
    await team.app.openProgramsInspector()
    await team.app.startProgramSelection()
    const offered = (await team.app.programSelection())?.programs ?? []
    expect(folded(offered), `a patient of ${arm} is offered the program, read ${JSON.stringify(offered)}`).toEqual(folded(programs))
    await team.app.cancelProgramSelection()
  }
})

test('T078 AC4 The trial follows the template by reference', async ({ dsl }) => {
  const { trial, programs } = await trialConducting(dsl, ['AURORA-2 Follow-up'])
  const organization = await activeOrganization(dsl)
  await deployedTrial(dsl, organization, trial, true)
  await dsl.backOffice.openDeployedTrial(organization, trial, 'Modules')
  const before = names(await dsl.backOffice.deployedTrialModules())
  const added = await programModule(dsl, 'Vitals check')
  expect(await dsl.developer.addTemplateScenario(programs[0], infusionScenario([added])), 'the template is changed in the library').toBeNull()
  expect(await dsl.developer.trialProgramTemplates(trial), 'the trial still references the template').toEqual(programs)
  await dsl.backOffice.openDeployedTrial(organization, trial, 'Modules')
  const after = names(await dsl.backOffice.deployedTrialModules())
  expect(folded(after), `the trial now derives the changed template's modules, read ${JSON.stringify(after)}`).toEqual(folded([...before, added]))
  // no publication or revision was made: Program Templates have none
})

test('T078 AC5 A Program Template already referenced', async ({ dsl }) => {
  const { trial, programs } = await trialConducting(dsl, ['AURORA-2 Follow-up'])
  expect(await dsl.developer.associateProgramTemplates(trial, programs), 'associating it again is refused').toBeTruthy()
  expect(await dsl.developer.trialProgramTemplates(trial), 'it is still referenced once').toEqual(programs)
})

test('T078 AC6 The seeded association', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  expect(folded(await dsl.developer.trialProgramTemplates('AURORA-2')), 'the seed associates the reference program with AURORA-2').toEqual(folded([QOL_PROGRAM]))
  const north = await activeOrganization(dsl, 'Northfield Hospital')
  await deployedTrial(dsl, north, 'AURORA-2')
  await bo.openDeployedTrial(north, 'AURORA-2', 'Programs')
  const programs = await bo.deployedTrialPrograms()
  expect(programs.rows.length, `one program, read ${JSON.stringify(programs.rows)}`).toBe(1)
  fixed.text.same(programs.rows[0].name, QOL_PROGRAM)
  fixed.text.same(programs.count, '1 program')
  const extra = [...programs.columns, ...programs.rows.flatMap((r) => r.cells)].filter((t) => /publi|revision|version/i.test(t))
  expect(extra, 'no publication state and no revision is shown').toEqual([])
  expect(programs.searchOffered, 'the programs can be searched').toBe(true)
  await bo.searchDeployedTrialView('quality of LIFE')
  expect(names(await bo.deployedTrialPrograms()).map(fold), 'searching by name finds it').toEqual([fold(QOL_PROGRAM)])
  await bo.searchDeployedTrialView('neurological')
  expect(names(await bo.deployedTrialPrograms()), 'a name it does not hold finds nothing').toEqual([])

  await bo.openDeployedTrial(north, 'AURORA-2', 'Modules')
  const modules = await bo.deployedTrialModules()
  expect(folded(names(modules)), `the 5 Modules the program derives, read ${JSON.stringify(names(modules))}`).toEqual(folded(SEEDED_MODULES))
  expect(modules.count ?? '', `the header gives the count, read "${modules.count}"`).toMatch(/\b5\b/)
  expect(modules.searchOffered, 'the Modules can be searched').toBe(true)
  await bo.searchDeployedTrialView('symptom QUESTIONNAIRE')
  expect(folded(names(await bo.deployedTrialModules())), 'searching by name').toEqual(folded(['Symptom questionnaire A', 'Symptom questionnaire B']))
})

test('T078 AC7 Nothing can be changed from the organization', async ({ dsl }) => {
  const bo = dsl.backOffice
  const { trial } = await trialConducting(dsl, ['AURORA-2 Follow-up'])
  const organization = await activeOrganization(dsl)
  await deployedTrial(dsl, organization, trial, true)
  for (const section of ['Programs', 'Modules'] as const) {
    await bo.openDeployedTrial(organization, trial, section)
    const view = section === 'Programs' ? await bo.deployedTrialPrograms() : await bo.deployedTrialModules()
    expect(view.rows.length, `${section}: the view lists its entry`).toBe(1)
    const changing = view.actions.filter((a) => /\b(add|new|create|rename|edit|remove|delete|dissociate)\b/i.test(a))
    expect(changing, `${section}: no action to add, rename or remove, read ${JSON.stringify(view.actions)}`).toEqual([])
    expect(definedInCatalog(view), `${section}: states "${DEFINED_IN}", read ${JSON.stringify(view.definedInStatements)}`).toBe(true)
  }
})

test('T078 AC8 No program yet', async ({ dsl }) => {
  const bo = dsl.backOffice
  const trial = await catalogTrial(dsl, 'BOREAL-1')
  const riverside = await activeOrganization(dsl, 'Riverside Cancer Centre')
  await deployedTrial(dsl, riverside, trial, true)
  await bo.openDeployedTrial(riverside, trial, 'Programs')
  const programs = await bo.deployedTrialPrograms()
  expect(programs.rows, 'no program').toEqual([])
  expect(holds(programs.emptyMessage, 'No program conducted by this trial'), `I am told it collects nothing here yet, read "${programs.emptyMessage}"`).toBe(true)
  await bo.openDeployedTrial(riverside, trial, 'Modules')
  expect((await bo.deployedTrialModules()).rows, 'no Module is listed').toEqual([])
})
