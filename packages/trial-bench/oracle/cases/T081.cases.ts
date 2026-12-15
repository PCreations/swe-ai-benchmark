import type { Practitioner, StartProgramCard } from '../dsl'
import { test, expect, alias } from '../fixed'
import {
  activeOrganization,
  affiliateToTrials,
  colleagueOf,
  deployedTrial,
  enrol,
  fold,
  holds,
  lastLinkTo,
  newPractitioner,
  PASSWORD,
  programTeam,
  suspendOrganization,
  trialColleagueOf,
  trialConducting,
  wholePatient,
} from './given'

const NOT_MEMBER = "not a member of this patient's clinical trial"
const ALREADY_ACTIVE = 'a program is already active for this patient'
const NONE_AVAILABLE = 'no program is available for this patient'

/** Opens the patient's record and its programs inspector, and reads the "Start a program" card. */
async function startCard(app: Practitioner, trialIdentifier: string): Promise<StartProgramCard | null> {
  await app.openPatient(trialIdentifier)
  await app.openProgramsInspector()
  return (await app.programsInspector())?.startCard ?? null
}

/** The names of the programs the patient follows, read in the programs inspector. */
async function followed(app: Practitioner, trialIdentifier: string): Promise<string[]> {
  await app.openPatient(trialIdentifier)
  await app.openProgramsInspector()
  return ((await app.programsInspector())?.programs ?? []).map((p) => fold(p.name))
}

/** Whether the card offers no activation: shown disabled, or not shown at all. */
const offersNoActivation = (card: StartProgramCard | null) => card === null || card.enabled === false

// not observable: T081 AC1 (A patient with no program to offer), Patient E enrolled in no clinical trial - every patient is enrolled in
// exactly one clinical trial when added (T042), so a patient enrolled in none cannot be built

test('T081 AC1 A patient with no program to offer (a trial conducting no program)', async ({ dsl, fixed }) => {
  const { trial } = await trialConducting(dsl, [], 'BOREAL-1')
  const team = await programTeam(dsl, fixed, trial)
  const patient = await enrol(team.app, wholePatient(trial, {}, { arm: 'Cohort 1' }))
  const card = await startCard(team.app, patient.trialIdentifier)
  expect(offersNoActivation(card), `no program is offered, read ${JSON.stringify(card)}`).toBe(true)
  expect(card?.available ?? 0, `no program is counted as available, read ${JSON.stringify(card)}`).toBe(0)
  expect(holds(card?.explanation ?? card?.text, NONE_AVAILABLE), `I am told that ${NONE_AVAILABLE}, read ${JSON.stringify(card)}`).toBe(true)
})

test('T081 AC2 One program per patient', async ({ dsl, fixed }) => {
  test.setTimeout(60_000)
  const { trial, programs } = await trialConducting(dsl, ['AURORA-2 Follow-up', 'AURORA-2 Quality of life'])
  const team = await programTeam(dsl, fixed, trial)
  const patient = await enrol(team.app, wholePatient(trial, {}, { arm: 'Cohort 1' }))
  expect(await team.app.activateProgram(patient.trialIdentifier, programs[0]), 'precondition: Patient D follows "AURORA-2 Follow-up"').toBeNull()

  const card = await startCard(team.app, patient.trialIdentifier)
  expect(holds(card?.explanation ?? card?.text, ALREADY_ACTIVE), `I am told that ${ALREADY_ACTIVE}, read ${JSON.stringify(card)}`).toBe(true)
  expect(offersNoActivation(card), `no activation is offered, read ${JSON.stringify(card)}`).toBe(true)

  expect(await team.app.requestProgramActivation(patient.trialIdentifier, programs[1]), 'the activation of "AURORA-2 Quality of life" is refused').not.toBeNull()
  expect(await followed(team.app, patient.trialIdentifier), 'Patient D still follows "AURORA-2 Follow-up" only').toEqual([fold(programs[0])])
})

test('T081 AC2 One program per patient (two activations at the same time)', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  const { trial, programs } = await trialConducting(dsl, ['AURORA-2 Follow-up', 'AURORA-2 Quality of life'])
  const team = await programTeam(dsl, fixed, trial)
  const colleague = await trialColleagueOf(dsl, fixed, team, trial)
  const patient = await enrol(team.app, wholePatient(trial, {}, { arm: 'Cohort 1' }))
  const apps: [Practitioner, string][] = [
    [team.app, programs[0]],
    [colleague, programs[1]],
  ]
  for (const [app, program] of apps) {
    await app.openPatient(patient.trialIdentifier)
    await app.openProgramsInspector()
    await app.startProgramSelection()
    await app.designateProgram(program)
  }
  const outcomes = await Promise.all(apps.map(([app]) => app.startDesignatedProgram()))
  const succeeded = outcomes.filter((o) => o === null)
  expect(succeeded.length, `exactly one activation succeeds, read ${JSON.stringify(outcomes)}`).toBe(1)
  const refusal = outcomes.find((o) => o !== null) ?? ''
  expect(holds(refusal, 'already active'), `the other is refused because ${ALREADY_ACTIVE}, read "${refusal}"`).toBe(true)
  const winner = apps[outcomes.indexOf(null)][1]
  expect(await followed(team.app, patient.trialIdentifier), 'the patient follows the one program activated').toEqual([fold(winner)])
})

test('T081 AC3 A practitioner who is not a member of the patient\'s clinical trial', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  const { trial, programs } = await trialConducting(dsl, ['AURORA-2 Follow-up'])
  const team = await programTeam(dsl, fixed, trial)
  const patient = await enrol(team.app, wholePatient(trial, {}, { arm: 'Cohort 1' }))
  const outsider = await colleagueOf(dsl, fixed, team)
  const card = await startCard(outsider, patient.trialIdentifier)
  expect(holds(card?.explanation ?? card?.text, NOT_MEMBER), `I am told that I am ${NOT_MEMBER}, read ${JSON.stringify(card)}`).toBe(true)
  expect(offersNoActivation(card), `no activation is offered, read ${JSON.stringify(card)}`).toBe(true)
  expect(await outsider.requestProgramActivation(patient.trialIdentifier, programs[0]), 'the activation attempted on my behalf is refused').not.toBeNull()
  expect(await followed(team.app, patient.trialIdentifier), 'Patient D follows no program').toEqual([])
})

test('T081 AC3 A practitioner who is not a member of the patient\'s clinical trial (affiliated in another organization only)', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  const { trial, programs } = await trialConducting(dsl, ['AURORA-2 Follow-up'])
  const team = await programTeam(dsl, fixed, trial)
  const patient = await enrol(team.app, wholePatient(trial, {}, { arm: 'Cohort 1' }))
  const organizationB = await activeOrganization(dsl, 'Organization B')
  await deployedTrial(dsl, organizationB, trial, true)
  const p = await newPractitioner(dsl, 'Martin', 'Paul')
  await dsl.backOffice.associateStructures(p.email, [{ organization: team.organizations[0], structure: team.structures[0], roles: ['Prescriber'] }])
  await affiliateToTrials(dsl, p.email, [{ trial, organization: organizationB, roles: ['Prescriber'] }])
  await dsl.backOffice.invitePractitioner(p.email)
  const app = dsl.device(alias('organization B member')).practitioner
  expect(await app.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
  await app.acceptConsent()

  expect(await app.requestProgramActivation(patient.trialIdentifier, programs[0]), 'the activation attempted on my behalf is refused').not.toBeNull()
  const card = await startCard(app, patient.trialIdentifier)
  expect(holds(card?.explanation ?? card?.text, NOT_MEMBER), `I am told that I am ${NOT_MEMBER}, read ${JSON.stringify(card)}`).toBe(true)
  expect(await followed(team.app, patient.trialIdentifier), 'Patient D follows no program').toEqual([])
})

test('T081 AC3 A practitioner who is not a member of the patient\'s clinical trial (deployment not ACTIVE)', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  const { trial, programs } = await trialConducting(dsl, ['AURORA-2 Follow-up'])
  const team = await programTeam(dsl, fixed, trial)
  const patient = await enrol(team.app, wholePatient(trial, {}, { arm: 'Cohort 1' }))
  const [organization] = team.organizations
  // the deployment leaves ACTIVE only through its organization's cascade (T010, T028) and is never reactivated; the organization and
  // the structure are reactivated so that the practitioner reaches the patient again, still affiliated to the SUSPENDED deployment
  await suspendOrganization(dsl, organization)
  await dsl.backOffice.openOrganization(organization)
  await dsl.backOffice.triggerOrganizationLifecycle('reactivate')
  expect(await dsl.backOffice.confirm()).toBeNull()
  await dsl.backOffice.changeStructureLifecycle(organization, team.structures[0], 'reactivate')
  await dsl.backOffice.openDeployedTrial(organization, trial)
  expect((await dsl.backOffice.deployedTrialContext()).status, 'precondition: the deployment of AURORA-2 is not ACTIVE').not.toBe('ACTIVE')

  const app = dsl.device(alias('deployment member')).practitioner
  expect(await app.signIn(team.email, PASSWORD)).toBeNull()
  expect(await app.requestProgramActivation(patient.trialIdentifier, programs[0]), 'the activation attempted on my behalf is refused').not.toBeNull()
  // the ticket states only the refusal here: whether this practitioner still reaches the record is not this ticket's to say
})

test('T081 AC4 The reason given when several apply', async ({ dsl, fixed }) => {
  test.setTimeout(90_000)
  const { trial, programs } = await trialConducting(dsl, ['AURORA-2 Follow-up'])
  const team = await programTeam(dsl, fixed, trial)
  const patient = await enrol(team.app, wholePatient(trial, {}, { arm: 'Cohort 1' }))
  expect(await team.app.activateProgram(patient.trialIdentifier, programs[0]), 'precondition: Patient D follows "AURORA-2 Follow-up"').toBeNull()
  const outsider = await colleagueOf(dsl, fixed, team)
  const card = await startCard(outsider, patient.trialIdentifier)
  const said = `${card?.explanation ?? ''} ${card?.text ?? ''}`
  expect(holds(said, NOT_MEMBER), `I am told that I am ${NOT_MEMBER}, read ${JSON.stringify(card)}`).toBe(true)
  expect(holds(said, 'already active'), `the reason that a program is already active is not given, read ${JSON.stringify(card)}`).toBe(false)
  expect(holds(said, 'no program is available'), `the reason that no program is available is not given, read ${JSON.stringify(card)}`).toBe(false)
})

// not observable: T081 AC5 (A program that cannot be activated as it stands) - provisioning refuses a scenario without an anchor or on a
// Module that does not exist (T067), and every closing at the next occurrence is accepted and activatable until T089, after which one without
// a bound is refused at provisioning; a template that cannot be activated only exists in data provisioned before a change
