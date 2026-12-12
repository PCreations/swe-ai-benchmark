import type { AreaPlace, Dsl, Practitioner, PractitionerScreenKind, Role } from '../dsl'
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
