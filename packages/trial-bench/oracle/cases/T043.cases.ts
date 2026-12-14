import { test, expect, aliasEmail, judgedFrom } from '../fixed'
import type { Dsl, Practitioner } from '../dsl'
import type { Fixed } from '../fixed'
import {
  activeOrganization,
  activeStructure,
  aliasPhone,
  dayIn,
  deployedTrial,
  enrol,
  enroller,
  fold,
  holds,
  nameAlias,
  openTrial,
  PASSWORD,
  reducedPatient,
  typedOrganization,
  wholePatient,
} from './given'

const AREAS = ['Oncology', 'Psychiatry', 'Gastroenterology']
const COLUMNS = ['Birth last name', 'Birth first names', 'Date of birth', 'Used last name', 'Used first name', 'Sex', 'Organization', 'IPP', 'Clinical trial', 'Clinical trial identifier', 'Control arm', 'Account status', 'Included on']
const without = (...names: string[]) => COLUMNS.filter((c) => !names.includes(c)).map(fold)
const NO_MATCH = 'No patient matches your search and filters.'

/** Adds an ACTIVE structure of `area` in `organization` to the practitioner's affiliations. */
async function alsoIn(dsl: Dsl, email: string, organization: string, area: string): Promise<string> {
  const structure = await activeStructure(dsl, organization, 'Consultation unit', area)
  await dsl.backOffice.associateStructures(email, [{ organization, structure, roles: ['Telemonitoring operator'] }])
  return structure
}

async function onView(app: Practitioner) {
  await app.openPatientsView()
  return app.patientsView()
}

test('T043 AC1 See the patients of my active therapeutic area and how many the view holds', async ({ dsl, fixed }) => {
  const org = await typedOrganization(dsl, 'CHU')
  const p = await enroller(dsl, fixed, { organizations: [org] })
  const trial = await openTrial(dsl, [org], 'AURORA-2')
  await p.app.useApp()
  const charpin = await enrol(p.app, wholePatient(trial, { birthName: nameAlias('Charpin') }))
  const first = nameAlias('Anne')
  const abadie = await enrol(
    p.app,
    wholePatient(trial, { birthName: nameAlias('Abadie'), birthFirstName: first, birthFirstNames: `${first} Cecile`, usageName: nameAlias('Vasseur'), usedFirstName: 'Cecile', ipp: '0042-03-456' }),
  )
  const bernard = await enrol(p.app, wholePatient(trial, { birthName: nameAlias('Bernard'), sex: 'Male' }, { arm: 'Arm B' }))
  const today = dayIn(await fixed.clock.now())
  const view = await onView(p.app)
  expect(view.columns.map(fold)).toEqual(without('Organization'))
  expect(view.rows.map((r) => r.birthLastName)).toEqual([abadie, bernard, charpin].map((x) => x.identity.birthName))
  expect(view.count?.total).toBe(3)
  const row = view.rows.find((r) => r.trialIdentifier === abadie.trialIdentifier)
  expect(row).toMatchObject({
    birthLastName: abadie.identity.birthName,
    dateOfBirth: '15/03/1962',
    usedLastName: abadie.identity.usageName,
    usedFirstName: 'Cecile',
    organization: null,
    ipp: '0042-03-456',
    trial,
    trialIdentifier: abadie.trialIdentifier,
    controlArm: 'Arm A',
    accountStatus: 'NOT_INVITED',
    includedOn: today,
  })
  expect(fold(row?.sex ?? '')).toBe('female')
  expect(fold(row?.birthFirstNames ?? ''), `birth first names read ${row?.birthFirstNames}`).toContain(fold(abadie.identity.birthFirstName!))
})

test('T043 AC1 See the patients of my active therapeutic area and how many the view holds (narrowed count)', async ({ dsl, fixed }) => {
  judgedFrom('T051')
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2')
  await p.app.useApp()
  const target = await enrol(p.app, wholePatient(trial, { birthName: nameAlias('Abadie') }))
  await enrol(p.app, wholePatient(trial, { birthName: nameAlias('Bernard') }))
  await enrol(p.app, wholePatient(trial, { birthName: nameAlias('Charpin') }))
  await p.app.openPatientsView()
  await p.app.searchPatients(target.identity.birthName!)
  const view = await p.app.patientsView()
  expect(view.rows.map((r) => r.trialIdentifier)).toEqual([target.trialIdentifier])
  expect(view.count?.matching).toBe(1)
  expect(view.count?.total).toBe(3)
})

async function twoAreasTwoOrganizations(dsl: Dsl, fixed: Fixed) {
  const mine = await activeOrganization(dsl, 'Northfield Hospital')
  const notMine = await activeOrganization(dsl, 'Riverside Cancer Centre')
  const p = await enroller(dsl, fixed, { organizations: [mine] })
  await alsoIn(dsl, p.email, mine, 'Psychiatry')
  const oncology = await openTrial(dsl, [mine, notMine], 'AURORA-2')
  const psychiatry = await openTrial(dsl, [mine], 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
  const q = await enroller(dsl, fixed, { organizations: [notMine], on: dsl.device('other organization').practitioner })
  await p.app.signOut()
  expect(await p.app.signIn(p.email, PASSWORD)).toBeNull()
  await p.app.switchArea('Oncology')
  const ours = await enrol(p.app, wholePatient(oncology))
  await p.app.switchArea('Psychiatry')
  const otherArea = await enrol(p.app, wholePatient(psychiatry))
  await p.app.switchArea('Oncology')
  await q.app.useApp()
  const otherOrganization = await enrol(q.app, wholePatient(oncology))
  return { p, ours, otherArea, otherOrganization }
}

test('T043 AC2 Every patient of the area, whatever the account status', async ({ dsl, fixed }) => {
  const { p, ours, otherArea, otherOrganization } = await twoAreasTwoOrganizations(dsl, fixed)
  const view = await onView(p.app)
  expect(view.rows.map((r) => r.trialIdentifier)).toEqual([ours.trialIdentifier])
  expect(await p.app.findPatientRow(otherArea.trialIdentifier)).toBeNull()
  expect(await p.app.findPatientRow(otherOrganization.trialIdentifier)).toBeNull()
})

test('T043 AC2 Every patient of the area, whatever the account status (an invited patient stays)', async ({ dsl, fixed }) => {
  judgedFrom('T050')
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2')
  await p.app.useApp()
  const invited = await enrol(p.app, wholePatient(trial))
  const waiting = await enrol(p.app, wholePatient(trial))
  expect(await p.app.invitePatient(invited.trialIdentifier, { email: aliasEmail('patient'), phoneNumber: aliasPhone().national }, ['e-mail'])).toBeNull()
  const view = await onView(p.app)
  expect(view.rows.find((r) => r.trialIdentifier === invited.trialIdentifier)?.accountStatus).toBe('INVITATION_PENDING')
  expect(view.rows.find((r) => r.trialIdentifier === waiting.trialIdentifier)?.accountStatus).toBe('NOT_INVITED')
})

test('T043 AC3 Open a patient\'s record from the view', async ({ dsl, fixed }) => {
  judgedFrom('T044')
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2')
  await p.app.useApp()
  await enrol(p.app, wholePatient(trial))
  const patient = await enrol(p.app, wholePatient(trial))
  await p.app.openPatient(patient.trialIdentifier)
  const record = await p.app.patientRecord()
  expect(record).not.toBeNull()
  expect(record!.identityTraits.map((t) => t.value)).toContain(patient.identity.birthName)
})

test('T043 AC4 Conditional columns exist only where they can be filled', async ({ dsl, fixed }) => {
  const practice = await typedOrganization(dsl, 'Private Practice', 'Lakeside Practice')
  const p = await enroller(dsl, fixed, { organizations: [practice] })
  const trial = await openTrial(dsl, [practice], 'AURORA-2')
  await p.app.useApp()
  const noIpp = await enrol(p.app, wholePatient(trial))
  let view = await onView(p.app)
  expect(view.columns.map(fold)).toEqual(without('Organization', 'IPP'))
  expect(view.rows.map((r) => r.organization)).toEqual([null])
  expect(view.rows.map((r) => r.ipp)).toEqual([null])

  const hospital = await typedOrganization(dsl, 'CHU', 'Northfield Hospital')
  await alsoIn(dsl, p.email, hospital, 'Oncology')
  await deployedTrial(dsl, hospital, trial, true)
  await p.app.useApp()
  const withIpp = await enrol(p.app, wholePatient(trial, { ipp: '0042-03-456' }, { organization: hospital }))
  view = await onView(p.app)
  expect(view.columns.map(fold)).toEqual(without())
  expect(view.rows.find((r) => r.trialIdentifier === noIpp.trialIdentifier)).toMatchObject({ organization: practice, ipp: '-' })
  expect(view.rows.find((r) => r.trialIdentifier === withIpp.trialIdentifier)).toMatchObject({ organization: hospital, ipp: '0042-03-456' })
})

test('T043 AC5 A column without value', async ({ dsl, fixed }) => {
  const org = await typedOrganization(dsl, 'CHU')
  const p = await enroller(dsl, fixed, { organizations: [org] })
  const trial = await openTrial(dsl, [org], 'AURORA-2')
  await p.app.useApp()
  const patient = await enrol(p.app, wholePatient(trial))
  const row = await p.app.findPatientRow(patient.trialIdentifier)
  expect(row).toMatchObject({ ipp: '-', birthLastName: patient.identity.birthName, dateOfBirth: '15/03/1962', trial, trialIdentifier: patient.trialIdentifier })
})

test('T043 AC6 No filter widens the view beyond the area', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  await alsoIn(dsl, p.email, p.organizations[0], 'Psychiatry')
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2')
  await p.app.signOut()
  expect(await p.app.signIn(p.email, PASSWORD)).toBeNull()
  await p.app.switchArea('Oncology')
  await enrol(p.app, wholePatient(trial))
  const criteria = (await onView(p.app)).criteria
  for (const c of criteria) {
    expect(c.label, `criterion "${c.label}" is not about therapeutic areas`).not.toMatch(/therapeutic|area/i)
    for (const option of c.options) {
      expect(AREAS.map(fold).includes(fold(option)), `criterion "${c.label}" offers the area "${option}"`).toBe(false)
      expect(option, `criterion "${c.label}" offers all areas`).not.toMatch(/all (therapeutic )?areas/i)
    }
  }
})

test('T043 AC7 A patient of another area is not reachable', async ({ dsl, fixed }) => {
  judgedFrom('T051')
  const org = await activeOrganization(dsl)
  const p = await enroller(dsl, fixed, { organizations: [org] })
  const mine = await openTrial(dsl, [org], 'AURORA-2')
  // a view holding a patient of its own: whether an empty view offers the search is not what this criterion is about
  await p.app.useApp()
  await enrol(p.app, wholePatient(mine))
  const q = await enroller(dsl, fixed, { organizations: [org], area: 'Psychiatry', on: dsl.device('psychiatry').practitioner })
  const mind = await openTrial(dsl, [org], 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
  await q.app.useApp()
  const elsewhere = await enrol(q.app, wholePatient(mind))
  await p.app.useApp()
  await p.app.openPatientsView()
  for (const query of [elsewhere.identity.birthName!, elsewhere.identity.birthFirstName!]) {
    await p.app.searchPatients(query)
    const view = await p.app.patientsView()
    expect(view.rows).toEqual([])
    const told = [view.emptyState?.title ?? '', view.emptyState?.text ?? ''].join(' ')
    expect(holds(told, NO_MATCH), `told: ${told}`).toBe(true)
  }
})

test('T043 AC8 The area holds no patient yet', async ({ dsl, fixed }) => {
  const p = await enroller(dsl, fixed)
  await openTrial(dsl, p.organizations, 'AURORA-2')
  await p.app.useApp()
  const view = await onView(p.app)
  expect(view.rows).toEqual([])
  fixed.text.same(view.emptyState?.title, 'No patient in this therapeutic area')
  fixed.text.same(view.emptyState?.text, 'The patients you add in this therapeutic area appear here, whatever their account status.')
})

test('T043 AC9 Why the view can hold nothing at all', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const none = await enroller(dsl, fixed, { on: dsl.device('no organization').practitioner })
  await none.app.signOut()
  await bo.openPractitioner(none.email, 'Structures')
  await bo.pickAffiliationRowAction({ view: 'practitioner structures', organization: none.organizations[0], structure: none.structures[0] }, 'Dissociate')
  expect(await bo.confirm()).toBeNull()
  expect(await none.app.signIn(none.email, PASSWORD)).toBeNull()
  let view = await onView(none.app)
  fixed.text.same(view.emptyState?.title, 'No organization attached to your account')
  fixed.text.same(view.emptyState?.text, 'Your account is attached to no organization, so no patient can be shown. Contact support to have your account attached.')
  expect(view.rows).toEqual([])
  expect(view.criteria).toEqual([])
  const text = await none.app.pageText()
  for (const area of AREAS) expect(text, `no therapeutic area is named, found ${area}`).not.toContain(area)

  const suspended = await enroller(dsl, fixed, { on: dsl.device('no active affiliation').practitioner })
  await suspended.app.signOut()
  await bo.changeStructureLifecycle(suspended.organizations[0], suspended.structures[0], 'suspend')
  expect(await suspended.app.signIn(suspended.email, PASSWORD)).toBeNull()
  view = await onView(suspended.app)
  fixed.text.same(view.emptyState?.title, 'No active affiliation')
  fixed.text.same(view.emptyState?.text, 'None of your structures is active, so no therapeutic area is open to you. An administrator can restore your access.')
  expect(view.rows).toEqual([])
  expect(view.criteria).toEqual([])
  expect(view.addOffered).toBe(false)
})

// not observable: T043 AC10 (A view that could not be loaded is not an empty view) - a loading failure, first or while scrolling, cannot be provoked from outside the product

test('T043 AC11 Load the following patients by scrolling', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  const p = await enroller(dsl, fixed)
  const [organization] = p.organizations
  const trial = await openTrial(dsl, [organization], 'AURORA-2')
  await p.app.useApp()
  for (let i = 0; i < 26; i++) expect(await p.app.requestPatientCreation({ ...wholePatient(trial), organization, trial })).toBeNull()
  let view = await onView(p.app)
  expect(view.rows).toHaveLength(25)
  expect(view.count?.total, 'the count is the total, never the number loaded').toBe(26)
  expect(view.paginationControl).toBe(false)
  const load = await p.app.scrollPatientsView()
  expect(load.appended).toBe(1)
  expect(load.loadingIndicatorShown).toBe(true)
  expect(load.allLoaded).toBe(true)
  view = await p.app.patientsView()
  expect(view.rows).toHaveLength(26)
  expect(view.count?.total).toBe(26)
  expect(view.paginationControl).toBe(false)
})

test('T043 AC12 Reach every column when the table is wide', async ({ dsl, fixed }) => {
  const a = await typedOrganization(dsl, 'CHU', 'Northfield University Hospital Centre of the Northern Region')
  const b = await typedOrganization(dsl, 'CHU', 'Riverside Cancer Centre')
  const p = await enroller(dsl, fixed, { organizations: [a, b] })
  const trial = await openTrial(dsl, [a, b], 'AURORA-2', { controlArms: ['Arm A, enhanced remote monitoring with weekly calls', 'Arm B, standard follow-up'] })
  await p.app.useApp()
  await enrol(
    p.app,
    wholePatient(
      trial,
      { birthName: nameAlias('Delacroix-Montgomery-Vanderbilt-Saint-Exupery'), birthFirstNames: 'Marie-Charlotte Anne-Sophie Eleonore', ipp: '0042-03-456-7890-1234' },
      { organization: a, arm: 'Arm A, enhanced remote monitoring with weekly calls' },
    ),
  )
  const view = await onView(p.app)
  const across = await p.app.readPatientsTableAcross()
  expect(across.columnsReached.map(fold)).toEqual(view.columns.map(fold))
  for (const s of across.shortened) expect(s.onHover, `hovering "${s.full}" shows its full text`).toBe(s.full)
})

test('T043 AC13 Reduced and whole identities in the same table', async ({ dsl, fixed }) => {
  const org = await typedOrganization(dsl, 'CHU')
  const p = await enroller(dsl, fixed, { organizations: [org] })
  const reducedTrial = await openTrial(dsl, [org], 'AURORA-2', { dataRegime: 'de-identified data', controlArms: [] })
  const wholeTrial = await openTrial(dsl, [org], 'BOREAL-1')
  await p.app.useApp()
  const reduced = await enrol(p.app, reducedPatient(reducedTrial, { birthNameInitial: 'K', birthFirstNameInitial: 'R', monthOfBirth: '04/1970' }))
  const whole = await enrol(p.app, wholePatient(wholeTrial, { usageName: nameAlias('Vasseur'), usedFirstName: 'Cecile', ipp: '0042-03-456' }))
  const view = await onView(p.app)
  expect(view.rows.find((r) => r.trialIdentifier === reduced.trialIdentifier)).toMatchObject({
    birthLastName: 'K',
    birthFirstNames: 'R',
    dateOfBirth: '04/1970',
    usedLastName: '-',
    usedFirstName: '-',
    ipp: '-',
    trial: reducedTrial,
  })
  expect(view.rows.find((r) => r.trialIdentifier === whole.trialIdentifier)).toMatchObject({
    birthLastName: whole.identity.birthName,
    dateOfBirth: '15/03/1962',
    usedLastName: whole.identity.usageName,
    usedFirstName: 'Cecile',
    ipp: '0042-03-456',
    trial: wholeTrial,
  })
})

test('T043 AC14 The trial columns exist for a practitioner who works in that frame', async ({ dsl, fixed }) => {
  const trialColumns = (columns: string[]) => columns.filter((c) => ['clinical trial', 'clinical trial identifier', 'control arm'].includes(fold(c))).map(fold)
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2')
  await p.app.useApp()
  await enrol(p.app, wholePatient(trial))
  expect(trialColumns((await onView(p.app)).columns)).toEqual(['clinical trial', 'clinical trial identifier', 'control arm'])

  const q = await enroller(dsl, fixed, { on: dsl.device('no trial').practitioner })
  await openTrial(dsl, q.organizations, 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
  await q.app.useApp()
  expect(trialColumns((await onView(q.app)).columns)).toEqual([])
})

test('T043 AC15 Moving to another therapeutic area leaves no criterion behind', async ({ dsl, fixed }) => {
  judgedFrom('T051')
  const p = await enroller(dsl, fixed)
  await alsoIn(dsl, p.email, p.organizations[0], 'Psychiatry')
  const oncology = await openTrial(dsl, p.organizations, 'AURORA-2')
  const psychiatry = await openTrial(dsl, p.organizations, 'MINDSCAPE-1', { therapeuticArea: 'Psychiatry' })
  await p.app.signOut()
  expect(await p.app.signIn(p.email, PASSWORD)).toBeNull()
  await p.app.switchArea('Psychiatry')
  const there = await enrol(p.app, wholePatient(psychiatry))
  await p.app.switchArea('Oncology')
  const here = await enrol(p.app, wholePatient(oncology))
  await enrol(p.app, wholePatient(oncology))
  await p.app.openPatientsView()
  await p.app.searchPatients(here.identity.birthName!)
  expect((await p.app.patientsView()).count?.matching).toBe(1)
  await p.app.switchArea('Psychiatry')
  if ((await p.app.screen()).screen !== 'patients view') await p.app.openPatientsView()
  const view = await p.app.patientsView()
  expect(view.query).toBe('')
  expect(view.activeCriteria).toEqual([])
  expect(view.count?.matching ?? null).toBeNull()
  expect(view.rows.map((r) => r.trialIdentifier)).toEqual([there.trialIdentifier])
})
