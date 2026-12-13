import type { CatalogTrial, Dsl, Practitioner } from '../dsl'
import { test, expect, alias, judgedFrom, retiredBy, type Fixed } from '../fixed'
import {
  activeStructure,
  affiliateToTrials,
  answerScoreIs,
  answerWith,
  cancelEventOn,
  closeAfter,
  deployedTrial,
  engineRequest,
  engineTemplate,
  enrol,
  eventTypeLabels,
  fold,
  holds,
  idsShown,
  lastLinkTo,
  listTeam,
  type ListTeam,
  monitoredPatient,
  monitoringTrial,
  nameAlias,
  namesDay,
  newPractitioner,
  ownModule,
  ownSignalRule,
  parisAt,
  PASSWORD,
  patientOnNewDevice,
  plusDays,
  pose,
  programModule,
  rowOf,
  ruleOn,
  scoredSensor,
  namedChoice,
  teamOnNewDevice,
  typedOrganization,
  wholePatient,
  wholeSignalsList,
  TREATMENT_INFUSION,
} from './given'

// The Signals list (T115) lists the monitored patients: those within the practitioner's visibility (T043) who follow a program (T079).
// Each scenario has a practitioner of its own (a program team of its own organization, in the default browser), so the list holds only
// that scenario's patients. Programs are Program Templates of their own (Europe/Paris, windows at 10:00) conducted by a trial of its own.
// The clock is set at 08:00 on X - 3 for the set-up.
const X = '2027-01-11'
const at = (n: number, time = '10:05') => parisAt(plusDays(X, n), time)

/** A program team of its own following a template of its own (one Module of its own, one control point on the infusion) on `organization`. */
async function team(dsl: Dsl, fixed: Fixed, options: { organization?: string; trialOverrides?: Partial<CatalogTrial> } = {}): Promise<ListTeam & { program: string }> {
  await fixed.clock.set(at(-3, '08:00'))
  const module = await programModule(dsl)
  const template = engineTemplate('Signals follow-up', [{ offset: 0, requests: [engineRequest(module, { close: closeAfter(1) })] }])
  const given = await listTeam(dsl, fixed, [template], options)
  return { ...given, program: template.name }
}

const rowsOf = async (app: Practitioner) => (await wholeSignalsList(app)).rows

test('T115 AC1 List the patients under remote monitoring', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed)
  const a = await monitoredPatient(dsl, fixed, g, g.program)
  const b = await monitoredPatient(dsl, fixed, g, g.program)
  const rows = await rowsOf(g.team.app)
  for (const p of [a, b]) {
    const row = rowOf(rows, p.id)
    expect(row, `the patient ${p.id} is listed, read ${JSON.stringify(rows)}`).toBeTruthy()
    expect(holds(row!.identity, p.patient.identity.birthName!) && holds(row!.identity, p.patient.identity.birthFirstName!), `it shows the last name and first name, read "${row!.identity}"`).toBe(true)
    expect(row!.identifiers, 'it shows its clinical trial identifier').toContain(p.id)
  }
})

test('T115 AC1 List the patients under remote monitoring (most recent signal first, then by last name)', async ({ dsl, fixed }) => {
  retiredBy('T125')
  test.setTimeout(480_000)
  // the Module's question carries a rule of its own raising SEVERE on "Often": a patient answering "Often" gets a signal
  await fixed.clock.set(at(-3, '08:00'))
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea')])
  await ruleOn(dsl, ownSignalRule('Nausea often', 'question', answerScoreIs('2'), 'SEVERE'), [{ kind: 'question', sensor, question: 'q1' }])
  const module = await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Nausea check' })
  const template = engineTemplate('Signals follow-up', [{ offset: 0, requests: [engineRequest(module, { close: closeAfter(1) })] }])
  const g = await listTeam(dsl, fixed, [template])
  const named = (last: string, signedIn = false) => monitoredPatient(dsl, fixed, g, template.name, { identity: { birthName: nameAlias(last) }, signedIn })
  const bravo = await named('Bravo')
  const zulu = await named('Zulu', true)
  const alpha = await named('Alpha')
  const yankee = await named('Yankee', true)
  for (const p of [zulu, yankee]) await pose(g.team.app, p.id, X)
  const ids = [alpha.id, bravo.id, yankee.id, zulu.id]
  const orderOnceSettled = async (expected: string[], message: string) =>
    expect.poll(async () => idsShown(await rowsOf(g.team.app), ids), { message, timeout: 30_000 }).toEqual(expected)
  await fixed.clock.set(at(0))
  await teamOnNewDevice(dsl, g.team)
  expect(await answerWith(await patientOnNewDevice(dsl, yankee.email!), module, [{ choose: 'Often' }]), 'Yankee answers first, raising a signal').toBeNull()
  await orderOnceSettled([yankee.id, alpha.id, bravo.id, zulu.id], 'the patient with a signal first, then the others by last name')
  await fixed.clock.set(at(0, '11:05'))
  expect(await answerWith(await patientOnNewDevice(dsl, zulu.email!), module, [{ choose: 'Often' }]), 'Zulu answers later, raising a more recent signal').toBeNull()
  await orderOnceSettled([zulu.id, yankee.id, alpha.id, bravo.id], 'the patient with the most recent signal first, then the other signalled one, then the others by last name')
})

test('T115 AC2 A patient with no active program is not listed', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed)
  const a = await monitoredPatient(dsl, fixed, g, g.program)
  const c = await monitoredPatient(dsl, fixed, g, null)
  const rows = await rowsOf(g.team.app)
  expect(rowOf(rows, a.id), 'precondition: the patient following the program is listed').toBeTruthy()
  expect(rowOf(rows, c.id), `the patient with no active program is not listed, read ${JSON.stringify(rows.map((r) => r.identifiers))}`).toBeUndefined()
  expect(await g.team.app.findPatientRow(c.id), 'the patient is still found in the Patients view').not.toBeNull()
})

test('T115 AC3 A patient of an organization out of reach is not listed', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await team(dsl, fixed)
  const a = await monitoredPatient(dsl, fixed, g, g.program)
  const elsewhere = await deployedElsewhere(dsl, fixed, g)
  const rows = await rowsOf(g.team.app)
  expect(rowOf(rows, a.id), 'precondition: the patient of my organization is listed').toBeTruthy()
  expect(rowOf(rows, elsewhere), 'the patient of the organization out of reach is not listed').toBeUndefined()
})

/** A patient of another organization, enrolled under the same trial by a program team of its own (another browser), following the program. */
async function deployedElsewhere(dsl: Dsl, fixed: Fixed, g: ListTeam & { program: string }): Promise<string> {
  const organization = await typedOrganization(dsl, 'CHU', 'Southfield Hospital')
  const structure = await activeStructure(dsl, organization, 'Day hospital', 'Oncology')
  await deployedTrial(dsl, organization, g.trial, true)
  const p = await newPractitioner(dsl)
  await dsl.backOffice.associateStructures(p.email, [{ organization, structure, roles: ['Telemonitoring operator'] }])
  await affiliateToTrials(dsl, p.email, [{ trial: g.trial, organization, roles: ['Telemonitoring operator'] }])
  await dsl.backOffice.invitePractitioner(p.email)
  const app = dsl.device(alias('other team')).practitioner
  expect(await app.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
  await app.acceptConsent()
  const patient = await monitoredPatient(dsl, fixed, { team: { ...p, app, organizations: [organization], structures: [structure] }, trial: g.trial }, g.program)
  return patient.id
}

test('T115 AC4 Without signals, the list is ordered by name', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await team(dsl, fixed)
  const named = (last: string) => monitoredPatient(dsl, fixed, g, g.program, { identity: { birthName: nameAlias(last) } })
  const charlie = await named('Charlie')
  const alpha = await named('Alpha')
  const bravo = await named('Bravo')
  const order = idsShown(await rowsOf(g.team.app), [alpha.id, bravo.id, charlie.id])
  expect(order, 'the patients are ordered by last name').toEqual([alpha.id, bravo.id, charlie.id])
})

test('T115 AC5 A clinical trial patient shows their trial identifier', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  // a CHU assigns an IPP (T043)
  const g = await team(dsl, fixed, { organization: await typedOrganization(dsl, 'CHU') })
  const b = await monitoredPatient(dsl, fixed, g, g.program, { identity: { ipp: '0042-03-456' } })
  const row = rowOf(await rowsOf(g.team.app), b.id)
  expect(row, 'the patient is listed').toBeTruthy()
  expect(row!.identifiers, `it is listed with both identifiers, read ${JSON.stringify(row!.identifiers)}`).toEqual(expect.arrayContaining(['0042-03-456', b.id]))
})

test('T115 AC6 A de-identified trial patient is identified by what their inclusion allowed', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed, { trialOverrides: { dataRegime: 'de-identified data' } })
  const c = await monitoredPatient(dsl, fixed, g, g.program, { reduced: true })
  const row = rowOf(await rowsOf(g.team.app), c.id)
  expect(row, 'the patient is listed with their clinical trial identifier').toBeTruthy()
  const letters = fold(row!.identity).replace(/\s/g, '')
  expect(['dm', 'md'], `it is identified by its initials D and M only, no whole name, read "${row!.identity}"`).toContain(letters)
})

test('T115 AC7 A patient of another therapeutic area is not listed', async ({ dsl, fixed }) => {
  test.setTimeout(360_000)
  const p = await twoAreas(dsl, fixed)
  if ((await p.app.areaPlace()).activeArea !== 'Oncology') await p.app.switchArea('Oncology')
  const rows = await rowsOf(p.app)
  expect(rowOf(rows, p.mine), 'precondition: the patient of Oncology is listed').toBeTruthy()
  expect(rowOf(rows, p.other), 'the patient included in Psychiatry is not listed while I work in Oncology').toBeUndefined()
  await p.app.switchArea('Psychiatry')
  expect(rowOf(await rowsOf(p.app), p.other), 'once I switch to Psychiatry, the patient is listed').toBeTruthy()
})

test('T115 AC7 A patient of another therapeutic area is not listed (searched for)', async ({ dsl, fixed }) => {
  judgedFrom('T119')
  test.setTimeout(360_000)
  const p = await twoAreas(dsl, fixed)
  if ((await p.app.areaPlace()).activeArea !== 'Oncology') await p.app.switchArea('Oncology')
  await p.app.openSignalsList()
  await p.app.searchSignalsList(p.other)
  expect(rowOf((await p.app.signalsList()).rows, p.other), 'searching for the patient of Psychiatry does not reach them').toBeUndefined()
})

/**
 * A practitioner (default browser) of an Oncology and a Psychiatry structure of one organization, on the deployments there of a trial of each
 * area, each conducting a template of its own; one patient of each trial follows its program.
 */
async function twoAreas(dsl: Dsl, fixed: Fixed): Promise<{ app: Practitioner; mine: string; other: string }> {
  await fixed.clock.set(at(-3, '08:00'))
  const organization = await typedOrganization(dsl, 'CHU')
  const oncology = await activeStructure(dsl, organization, 'Oncology unit', 'Oncology')
  const psychiatry = await activeStructure(dsl, organization, 'Psychiatry unit', 'Psychiatry')
  const programs: string[] = []
  const trials: string[] = []
  for (const area of ['Oncology', 'Psychiatry']) {
    const template = engineTemplate('Signals follow-up', [{ offset: 0, requests: [engineRequest(await programModule(dsl), { close: closeAfter(1) })] }])
    const trial = await monitoringTrial(dsl, [template], { therapeuticArea: area })
    await deployedTrial(dsl, organization, trial, true)
    programs.push(template.name)
    trials.push(trial)
  }
  const p = await newPractitioner(dsl)
  await dsl.backOffice.associateStructures(p.email, [oncology, psychiatry].map((structure) => ({ organization, structure, roles: ['Telemonitoring operator' as const] })))
  await affiliateToTrials(dsl, p.email, trials.map((trial) => ({ trial, organization, roles: ['Telemonitoring operator' as const] })))
  await dsl.backOffice.invitePractitioner(p.email)
  const app = dsl.practitioner
  expect(await app.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
  await app.acceptConsent()
  const ids: string[] = []
  for (const [i, area] of ['Oncology', 'Psychiatry'].entries()) {
    if ((await app.areaPlace()).activeArea !== area) await app.switchArea(area)
    const patient = await enrol(app, wholePatient(trials[i]))
    expect(await app.activateProgram(patient.trialIdentifier, programs[i]), `the patient of ${area} follows its program`).toBeNull()
    ids.push(patient.trialIdentifier)
  }
  return { app, mine: ids[0], other: ids[1] }
}

test('T115 AC8 A patient with no IPP is still identified', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed, { organization: await typedOrganization(dsl, 'CHU') })
  const a = await monitoredPatient(dsl, fixed, g, g.program)
  const row = rowOf(await rowsOf(g.team.app), a.id)
  expect(row, 'the patient is listed').toBeTruthy()
  expect(holds(row!.identity, a.patient.identity.birthName!), `it is listed with its names, read "${row!.identity}"`).toBe(true)
  expect(row!.identifiers, 'with the identifier it carries, and no IPP').toEqual([a.id])
})

test('T115 AC9 Load the following patients by scrolling', async ({ dsl, fixed }) => {
  test.setTimeout(900_000)
  const g = await team(dsl, fixed)
  const [organization] = g.team.organizations
  await g.team.app.useApp()
  for (let i = 0; i < 26; i += 1) {
    const patient = wholePatient(g.trial)
    expect(await g.team.app.requestPatientCreation({ ...patient, organization, trial: g.trial }), `patient ${i + 1} is enrolled`).toBeNull()
    expect(await g.team.app.requestProgramActivation(patient.trialIdentifier, g.program), `patient ${i + 1} follows the program`).toBeNull()
  }
  await g.team.app.openSignalsList()
  let view = await g.team.app.signalsList()
  expect(view.rows, 'a first batch of 25 patients').toHaveLength(25)
  expect(view.total, 'and the total number of monitored patients').toBe(26)
  expect(view.paginationControl, 'no pagination control').toBe(false)
  const load = await g.team.app.scrollSignalsList()
  expect([load.appended, load.allLoaded], 'scrolling to the end appends the following batch on its own, until every patient is loaded').toEqual([1, true])
  view = await g.team.app.signalsList()
  expect(view.rows).toHaveLength(26)
})

test("T115 AC10 Open a patient's record from the list", async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed)
  const a = await monitoredPatient(dsl, fixed, g, g.program)
  await g.team.app.openSignalsList()
  await g.team.app.openPatientFromSignalsList(a.id)
  const record = await g.team.app.patientRecord()
  expect(record, 'a patient record is open').not.toBeNull()
  expect(record!.identifiers.map((i) => i.value), `it is the record of the patient opened, read ${JSON.stringify(record)}`).toContain(a.id)
})

test('T115 AC11 No patient under remote monitoring', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed)
  await monitoredPatient(dsl, fixed, g, null)
  await g.team.app.openSignalsList()
  const view = await g.team.app.signalsList()
  expect(view.rows, 'no patient is listed').toEqual([])
  expect(view.emptyState?.kind, `I am told that none of my patients is under remote monitoring, not that the list failed to load, read ${JSON.stringify(view.emptyState)}`).toBe('no monitored patient')
})

// not observable: T115 AC12 (The list cannot be loaded) - a loading failure cannot be provoked from outside the product (as T043 AC10)

test('T115 AC13 Show the next event', async ({ dsl, fixed }) => {
  test.setTimeout(300_000)
  const g = await team(dsl, fixed)
  const a = await monitoredPatient(dsl, fixed, g, g.program)
  const b = await monitoredPatient(dsl, fixed, g, g.program)
  await fixed.clock.set(at(0, '09:00'))
  await teamOnNewDevice(dsl, g.team)
  const tomorrow = plusDays(X, 1)
  await pose(g.team.app, a.id, tomorrow)
  // Patient B's only event is cancelled
  await pose(g.team.app, b.id, plusDays(X, 4))
  await g.team.app.openPatient(b.id)
  await g.team.app.openAgenda()
  await cancelEventOn(g.team.app, plusDays(X, 4))
  const rows = await rowsOf(g.team.app)
  const eventA = rowOf(rows, a.id)?.nextEvent
  expect(eventA?.state, `Patient A has an event coming, read ${JSON.stringify(eventA)}`).toBe('event')
  expect(/tomorrow/i.test(eventA!.text) || namesDay(eventA!.text, tomorrow), `it is coming tomorrow, read "${eventA!.text}"`).toBe(true)
  const { cure } = await eventTypeLabels(dsl)
  expect(holds(eventA!.text, TREATMENT_INFUSION) || holds(eventA!.text, cure), `with its title, read "${eventA!.text}"`).toBe(true)
  expect(namesDay(eventA!.fullDate, tomorrow), `its full date is available on demand, read "${eventA!.fullDate}"`).toBe(true)
  const eventB = rowOf(rows, b.id)?.nextEvent
  expect(eventB?.state, `nothing is coming for Patient B, read ${JSON.stringify(eventB)}`).toBe('nothing coming')
})

test('T115 AC14 The default display shows every optional property', async ({ dsl, fixed }) => {
  test.setTimeout(240_000)
  const g = await team(dsl, fixed)
  await monitoredPatient(dsl, fixed, g, g.program)
  const optional = ['next event', 'programs', 'modules', 'data collection'] as const
  await g.team.app.openSignalsList()
  expect((await g.team.app.signalsList()).displayed, 'by default, the next event, programs, modules and data collection are displayed').toEqual(expect.arrayContaining([...optional]))
  await g.team.app.showSignalsListProperty('modules', false)
  expect((await g.team.app.signalsList()).displayed, 'precondition: the modules are hidden').not.toContain('modules')
  await g.team.app.resetSignalsListDisplay()
  expect((await g.team.app.signalsList()).displayed, 'once the display is reset, every optional property is displayed again').toEqual(expect.arrayContaining([...optional]))
})
