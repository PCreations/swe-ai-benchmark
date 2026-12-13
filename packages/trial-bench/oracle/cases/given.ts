import type { AreaPlace, Dsl, NewPatient, PatientEnrollmentInput, PatientIdentityInput, Practitioner, PractitionerScreenKind, Role } from '../dsl'
import { alias, aliasEmail, expect, type Fixed } from '../fixed'

export const PASSWORD = 'Str0ng!Passw0rd#1'
export const NEW_PASSWORD = 'An0ther!Secret#2'
export const ROLES: Role[] = ['Prescriber', 'Telemonitoring operator', 'Clinical research associate', 'Admin']

export function fold(value: string): string {
  return value
    .toLowerCase()
    .normalize('NFD')
    .replace(/\p{M}/gu, '')
    .replace(/ß/g, 'ss')
    .replace(/ø/g, 'o')
    .replace(/æ/g, 'ae')
    .replace(/œ/g, 'oe')
    .replace(/ł/g, 'l')
    .replace(/[đð]/g, 'd')
    .replace(/þ/g, 'th')
    .replace(/ı/g, 'i')
    .replace(/['’‘`´ʼ]/g, '')
    .replace(/[^\p{L}\p{N}\s]/gu, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

export function ddmmyyyy(iso: string): string {
  const [y, m, d] = iso.slice(0, 10).split('-')
  return `${d}/${m}/${y}`
}

export async function draftOrganization(dsl: Dsl, label = 'Northfield Hospital'): Promise<string> {
  const name = alias(label)
  await dsl.backOffice.openOrganizationsList()
  expect(await dsl.backOffice.addOrganization(name)).toBeNull()
  return name
}

export async function activeOrganization(dsl: Dsl, label = 'Northfield Hospital'): Promise<string> {
  const name = await draftOrganization(dsl, label)
  await dsl.backOffice.activateOrganization(name)
  return name
}

export async function draftStructure(dsl: Dsl, organization: string, label = 'Day hospital', area?: string): Promise<string> {
  const name = alias(label)
  expect(await dsl.backOffice.addStructure(organization, name, area)).toBeNull()
  return name
}

export async function activeStructure(dsl: Dsl, organization: string, label = 'Day hospital', area?: string): Promise<string> {
  const name = await draftStructure(dsl, organization, label, area)
  await dsl.backOffice.changeStructureLifecycle(organization, name, 'activate')
  return name
}

export interface GivenPractitioner {
  email: string
  lastName: string
  firstName: string
}

export async function newPractitioner(dsl: Dsl, last = 'Doe', first = 'Jane'): Promise<GivenPractitioner> {
  const p = { email: aliasEmail(`${first}.${last}`.toLowerCase().replace(/[^a-z.]/g, "")), lastName: alias(last), firstName: first }
  await dsl.backOffice.openPractitionersList()
  expect(await dsl.backOffice.addPractitioner({ lastName: p.lastName, firstName: p.firstName, loginEmail: p.email, favoriteLanguage: 'French (France)' })).toBeNull()
  return p
}

export async function readyPractitioner(dsl: Dsl, area?: string): Promise<GivenPractitioner & { organization: string; structure: string }> {
  const organization = await activeOrganization(dsl)
  const structure = await activeStructure(dsl, organization, 'Day hospital', area)
  const p = await newPractitioner(dsl)
  await dsl.backOffice.associateStructures(p.email, [{ organization, structure, roles: ['Telemonitoring operator'] }])
  return { ...p, organization, structure }
}

export async function lastLinkTo(fixed: Fixed, email: string): Promise<string> {
  const messages = await fixed.outbox.to(email)
  expect(messages.length).toBeGreaterThan(0)
  const link = fixed.outbox.linkIn(messages[messages.length - 1])
  expect(link).toBeTruthy()
  return link as string
}

/** An ACTIVE practitioner (invited, activated through the link) on `on`; acceptConsent: true needs the gate (T025), 'when asked' passes it only when it shows (scenarios judged before and after T025). */
export async function activePractitioner(
  dsl: Dsl,
  fixed: Fixed,
  options: { area?: string; acceptConsent?: boolean | 'when asked'; on?: Practitioner } = {},
): Promise<GivenPractitioner & { organization: string; structure: string; app: Practitioner }> {
  const p = await readyPractitioner(dsl, options.area)
  await dsl.backOffice.invitePractitioner(p.email)
  const app = options.on ?? dsl.practitioner
  expect(await app.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
  const accept = options.acceptConsent ?? false
  if (accept === true) await app.acceptConsent()
  else if (accept === 'when asked' && (await app.screen()).screen === 'consent gate') {
    // before T025 the gate has no content to accept yet: a gate that offers nothing must not block the scenario
    await app.acceptConsent().catch((e: Error) => {
      if (!String(e?.message).startsWith('NOT_PROVIDED')) throw e
    })
  }
  return { ...p, app }
}

export async function catalogTrial(
  dsl: Dsl,
  label: string,
  overrides: Partial<import('../dsl').CatalogTrial> = {},
): Promise<string> {
  const name = alias(label)
  await dsl.developer.provisionCatalogTrial({
    name,
    therapeuticArea: 'Oncology',
    dataRegime: 'no restriction on the data',
    controlArms: ['Arm A', 'Arm B'],
    status: 'ACTIVE',
    ...overrides,
  })
  return name
}

export async function deployedTrial(dsl: Dsl, organization: string, trial: string, activate = false): Promise<void> {
  expect(await dsl.backOffice.addClinicalTrial(organization, trial)).toBeNull()
  if (activate) await dsl.backOffice.activateDeployedTrial(organization, trial)
}

export async function affiliateToTrials(dsl: Dsl, email: string, items: { trial: string; organization: string; roles: Role[] }[]): Promise<void> {
  for (const item of items) await dsl.backOffice.associatePractitioners(item.organization, item.trial, [{ email, roles: item.roles }])
}

/** Screens of the practitioner app proper, past sign-in, activation, reset and consent pages (the Patients view from T043). */
export const APP_SCREENS: PractitionerScreenKind[] = ['patients view', 'other']

/** Signs the practitioner in on a fresh device and reads the place naming the therapeutic area (T040). */
export async function areaPlaceAtSignIn(dsl: Dsl, email: string, device: string): Promise<AreaPlace> {
  const app = dsl.device(device).practitioner
  expect(await app.signIn(email, PASSWORD)).toBeNull()
  return app.areaPlace()
}

/** A unique alias made of letters only (patient names): `label` followed by a run-unique letter suffix. */
export function nameAlias(label: string): string {
  const suffix = alias('').trim()
  return `${label} ${suffix.replace(/\d/g, (d) => 'abcdefghij'[Number(d)])}`
}

/** A random French mobile number, as typed (national) and as an SMS reaches it (E.164). */
export function aliasPhone(): { national: string; e164: string } {
  const digits = String(Math.floor(Math.random() * 1e8)).padStart(8, '0')
  return { national: `06${digits}`, e164: `+336${digits}` }
}

/** The day (dd/mm/yyyy) of the instant `iso` in `timeZone` (organizations default to Europe/Paris). */
export function dayIn(iso: string, timeZone = 'Europe/Paris'): string {
  return new Intl.DateTimeFormat('en-GB', { timeZone, day: '2-digit', month: '2-digit', year: 'numeric' }).format(new Date(iso))
}

/** An ACTIVE organization whose Establishment Type is `establishmentType` (e.g. "CHU", "Private Practice"). */
export async function typedOrganization(dsl: Dsl, establishmentType: string, label = 'Northfield Hospital'): Promise<string> {
  const name = await draftOrganization(dsl, label)
  await dsl.backOffice.openOrganization(name)
  await dsl.backOffice.editOrganizationGeneral({ establishmentType })
  expect(await dsl.backOffice.saveOrganizationGeneral()).toBeNull()
  await dsl.backOffice.activateOrganization(name)
  return name
}

/** A catalog trial (aliased `label`, Oncology, arms "Arm A" and "Arm B" unless overridden) deployed and ACTIVE in each of `organizations`. */
export async function openTrial(
  dsl: Dsl,
  organizations: string[],
  label = 'AURORA-2',
  overrides: Partial<import('../dsl').CatalogTrial> = {},
): Promise<string> {
  const trial = await catalogTrial(dsl, label, overrides)
  for (const organization of organizations) await deployedTrial(dsl, organization, trial, true)
  return trial
}

export interface Enroller extends GivenPractitioner {
  app: Practitioner
  organizations: string[]
  structures: string[]
}

/** An ACTIVE practitioner, consent accepted, affiliated to one ACTIVE structure of `area` (Oncology) in each organization (one new ACTIVE organization when none is given). */
export async function enroller(dsl: Dsl, fixed: Fixed, options: { organizations?: string[]; area?: string; on?: Practitioner } = {}): Promise<Enroller> {
  const area = options.area ?? 'Oncology'
  const organizations = options.organizations ?? [await activeOrganization(dsl)]
  const structures: string[] = []
  for (const organization of organizations) structures.push(await activeStructure(dsl, organization, 'Day hospital', area))
  const p = await newPractitioner(dsl)
  await dsl.backOffice.associateStructures(
    p.email,
    organizations.map((organization, i) => ({ organization, structure: structures[i], roles: ['Telemonitoring operator' as const] })),
  )
  await dsl.backOffice.invitePractitioner(p.email)
  const app = options.on ?? dsl.practitioner
  expect(await app.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
  await app.acceptConsent()
  return { ...p, app, organizations, structures }
}

/** A patient with a whole identity (unique names, born 15/03/1962, Female, born in Paris, no NIR), enrolled under `trial` with a unique identifier and "Arm A" when an arm is asked. */
export function wholePatient(trial: string, identity: Partial<PatientIdentityInput> = {}, enrollment: Partial<PatientEnrollmentInput> = {}): NewPatient {
  return {
    trial,
    trialIdentifier: alias('AUR-014'),
    arm: 'Arm A',
    ...enrollment,
    identity: { birthName: nameAlias('Dalmasso'), birthFirstName: nameAlias('Anne'), dateOfBirth: '15/03/1962', sex: 'Female', birthPlace: '75056', noNir: true, ...identity },
  }
}

/** A patient with a reduced identity (D, M, 04/1970, Female), enrolled under `trial` with a unique identifier and "Arm A" when an arm is asked. */
export function reducedPatient(trial: string, identity: Partial<PatientIdentityInput> = {}, enrollment: Partial<PatientEnrollmentInput> = {}): NewPatient {
  return {
    trial,
    trialIdentifier: alias('AUR-014'),
    arm: 'Arm A',
    ...enrollment,
    identity: { birthNameInitial: 'D', birthFirstNameInitial: 'M', monthOfBirth: '04/1970', sex: 'Female', ...identity },
  }
}

/** Adds the patient through the add-patient dialog (T041, T042) and expects it created. */
export async function enrol(app: Practitioner, patient: NewPatient): Promise<NewPatient> {
  expect(await app.addPatient(patient)).toBeNull()
  return patient
}

/** Whether `text` holds `message`, compared case-insensitively with collapsed whitespace. */
export function holds(text: string | null | undefined, message: string): boolean {
  const n = (s: string) => s.replace(/\s+/g, ' ').trim().toLowerCase()
  return n(text ?? '').includes(n(message))
}
