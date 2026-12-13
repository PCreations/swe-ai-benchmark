import type { AreaPlace, Channel, Dsl, Duration, EventActionKind, EventDetailView, EventInput, EventRef, ProgramTemplateInput, ScenarioInput, LibrarySensor, ModuleBlockInput, NewPatient, Offset, QuestionInput, RequestInput, SensorInput, Patient, PatientEnrollmentInput, PatientIdentityInput, Practitioner, PractitionerScreenKind, Role } from '../dsl'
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

/** A trial identifier made of letters only (no digit a date, an IPP or a numeric query could match): `label` followed by a run-unique letter suffix. */
export function letterIdentifier(label = 'AUR'): string {
  return nameAlias(label)
}

/** An ACTIVE practitioner, consent accepted, attached to clinical trials only (each deployment given), no structure at all. */
export async function trialAttachedPractitioner(
  dsl: Dsl,
  fixed: Fixed,
  trials: { trial: string; organization: string }[],
  on?: Practitioner,
): Promise<GivenPractitioner & { app: Practitioner }> {
  const p = await newPractitioner(dsl)
  await affiliateToTrials(dsl, p.email, trials.map((t) => ({ ...t, roles: ['Telemonitoring operator' as const] })))
  await dsl.backOffice.invitePractitioner(p.email)
  const app = on ?? dsl.practitioner
  expect(await app.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
  await app.acceptConsent()
  return { ...p, app }
}

/** Removes the practitioner's affiliation to `trial` in `organization` from the back-office (T036). */
export async function dissociateTrial(dsl: Dsl, email: string, organization: string, trial: string): Promise<void> {
  await dsl.backOffice.openPractitioner(email, 'Associated trials')
  await dsl.backOffice.pickAffiliationRowAction({ view: 'practitioner trials', trial, organization }, 'Dissociate')
  expect(await dsl.backOffice.confirm()).toBeNull()
}

/** Suspends an ACTIVE organization from the back-office (T010), which suspends its structures and deployments in cascade. */
export async function suspendOrganization(dsl: Dsl, organization: string): Promise<void> {
  await dsl.backOffice.openOrganization(organization)
  await dsl.backOffice.triggerOrganizationLifecycle('suspend')
  expect(await dsl.backOffice.confirm()).toBeNull()
}

export interface InvitedPatient {
  /** The practitioner who enrolled and invited the patient. */
  by: Enroller
  trial: string
  patient: NewPatient
  /** The e-mail address recorded on the patient at invitation. */
  email: string
  phone: { national: string; e164: string }
  /** The invitation link, as received on the first channel used. */
  link: string
}

/**
 * A patient enrolled (whole identity) and invited (T050) with a unique e-mail address and phone number, on `channels` (e-mail by default).
 * Enrolled by `by` under its `trial` when given, otherwise by a new enroller (in a browser of its own) on its own organization and trial.
 */
export async function invitedPatient(
  dsl: Dsl,
  fixed: Fixed,
  options: { by?: { practitioner: Enroller; trial: string }; channels?: ('e-mail' | 'SMS')[] } = {},
): Promise<InvitedPatient> {
  const by = options.by?.practitioner ?? (await enroller(dsl, fixed, { on: dsl.device(alias('care team')).practitioner }))
  const trial = options.by?.trial ?? (await openTrial(dsl, by.organizations, 'AURORA-2'))
  await by.app.useApp()
  const patient = await enrol(by.app, wholePatient(trial))
  const email = aliasEmail('jane.doe')
  const phone = aliasPhone()
  const channels = options.channels ?? ['e-mail']
  expect(await by.app.invitePatient(patient.trialIdentifier, { email, phoneNumber: phone.national }, channels)).toBeNull()
  const link = await lastLinkTo(fixed, channels[0] === 'e-mail' ? email : phone.e164)
  return { by, trial, patient, email, phone, link }
}

/**
 * An invited patient who followed the invitation link on `on` (the default patient browser): ACTIVE and signed in (T053); then, unless
 * told otherwise, sets PASSWORD (T054); and, when asked, accepts the consent (T056).
 */
export async function activatedPatient(
  dsl: Dsl,
  fixed: Fixed,
  options: { on?: Patient; setPassword?: boolean; acceptConsent?: boolean; by?: { practitioner: Enroller; trial: string } } = {},
): Promise<InvitedPatient & { app: Patient }> {
  const invited = await invitedPatient(dsl, fixed, { by: options.by })
  const app = options.on ?? dsl.patient
  await app.followLink(invited.link)
  if (options.setPassword ?? true) expect(await app.setPassword(PASSWORD, PASSWORD)).toBeNull()
  if (options.acceptConsent) await app.acceptConsent()
  return { ...invited, app }
}

/** A link of the same form as `link` that matches no invitation: its longest token-like part (letters and digits) is altered. */
export function tampered(link: string): string {
  const runs = [...link.matchAll(/[A-Za-z0-9_-]{12,}/g)]
  const tokenLike = runs.filter((r) => /\d/.test(r[0]) && /[A-Za-z]/.test(r[0]))
  const pool = tokenLike.length ? tokenLike : runs
  if (!pool.length) return `${link}x`
  const longest = pool.reduce((a, b) => (b[0].length > a[0].length ? b : a))
  const token = longest[0]
  const tail = token.slice(-4) === 'zzzz' ? 'yyyy' : 'zzzz'
  return link.slice(0, longest.index) + token.slice(0, -4) + tail + link.slice((longest.index ?? 0) + token.length)
}

/** A unique provisioning key (letters, digits and hyphens) for a library row. */
export function libraryKey(label: string): string {
  return alias(label).toLowerCase().replace(/[^a-z0-9]+/g, '-')
}

/** A local Observable (no coding) with a unique name, provisioned through the developer operation (T061). */
export async function ownObservable(dsl: Dsl, label = 'Body weight'): Promise<string> {
  const name = alias(label)
  expect(await dsl.developer.provisionObservable({ key: libraryKey(label), name, codings: [] })).toBeNull()
  return name
}

/** A numeric question (kg, 1 decimal, 20 to 300, free entry). */
export function numericQuestion(id = 'q1', overrides: Partial<QuestionInput> = {}): QuestionInput {
  return {
    id,
    internalName: `Weight ${id}`,
    wording: 'What is your weight?',
    format: { kind: 'numeric value', field: { label: null, unit: 'kg', decimals: 1, min: 20, max: 300 }, presentation: 'free entry' },
    ...overrides,
  }
}

/** A single-choice question on three options (never / sometimes / often, stored as such). */
export function choiceQuestion(id = 'q1', overrides: Partial<QuestionInput> = {}): QuestionInput {
  return {
    id,
    internalName: `Frequency ${id}`,
    wording: 'How often did it happen?',
    format: {
      kind: 'single choice',
      options: [
        { label: 'Never', value: 'never' },
        { label: 'Sometimes', value: 'sometimes' },
        { label: 'Often', value: 'often' },
      ],
      presentation: 'vertical list',
    },
    ...overrides,
  }
}

/**
 * A Sensor with a unique name provisioned on `channel` (PRO by default) through the developer operation (T062), measuring `observable`
 * (a new local one when absent), on the first source the channel offers; PRO: `questions` (one numeric question by default);
 * otherwise no question and a payload description.
 */
export async function ownSensor(
  dsl: Dsl,
  options: { label?: string; channel?: Channel; observable?: string; questions?: QuestionInput[]; overrides?: Partial<SensorInput> } = {},
): Promise<LibrarySensor> {
  const channel = options.channel ?? 'pro'
  const label = options.label ?? 'Weight sensor'
  const name = alias(label)
  const sources = await dsl.developer.sensorSources(channel)
  expect(sources.length, `the ${channel} channel offers a source`).toBeGreaterThan(0)
  const sensor: SensorInput = {
    key: libraryKey(label),
    name,
    technicalIdentifier: libraryKey(label),
    observable: options.observable ?? (await ownObservable(dsl)),
    channel,
    source: sources[0],
    questions: channel === 'pro' ? (options.questions ?? [numericQuestion()]) : [],
    ...(channel === 'pro' ? {} : { payloadDescription: 'Laboratory result envelope: value, unit, reference range' }),
    ...options.overrides,
  }
  expect(await dsl.developer.provisionSensor(sensor)).toBeNull()
  const read = await dsl.developer.sensor(name)
  expect(read, `sensor ${name} is readable from the library`).not.toBeNull()
  return read as LibrarySensor
}

/** A Module with a unique name provisioned through the developer operation (T064) on `channel` with these blocks. */
export async function ownModule(
  dsl: Dsl,
  blocks: ModuleBlockInput[],
  options: { label?: string; channel?: Channel; recallPeriod?: { value: number; unit: 'hours' | 'days' } } = {},
): Promise<string> {
  const label = options.label ?? 'Symptom check'
  const name = alias(label)
  expect(
    await dsl.developer.provisionModule({
      key: libraryKey(label),
      name,
      technicalIdentifier: libraryKey(label),
      channel: options.channel ?? 'pro',
      ...(options.recallPeriod ? { recallPeriod: options.recallPeriod } : {}),
      blocks,
    }),
  ).toBeNull()
  return name
}

/** A whole-day offset. */
export function daysOffset(amount: number): Offset {
  return { amount, unit: 'days' }
}

/** A whole-day duration. */
export function daysLong(value: number): Duration {
  return { value, unit: 'days' }
}

/** An offset or a duration in days (weeks counted as 7 days), or null when its unit is not a whole number of days (months, hours). */
export function inDays(value: Offset | Duration | null): number | null {
  if (!value) return null
  const n = 'amount' in value ? value.amount : value.value
  if (value.unit === 'days') return n
  if (value.unit === 'weeks') return n * 7
  return null
}

/** A request on `module` opening `open` days from the control point at no time of day, closing `close` days after it. */
export function dayRequest(module: string, open = 0, close = 1): RequestInput {
  return { module, window: { open: daysOffset(open), close: { kind: 'offset', offset: daysOffset(close) }, openingTime: null, closingTime: null } }
}

/** The day `days` after the day `iso` (yyyy-mm-dd), as yyyy-mm-dd. */
export function plusDays(iso: string, days: number): string {
  const d = new Date(`${iso}T00:00:00Z`)
  d.setUTCDate(d.getUTCDate() + days)
  return d.toISOString().slice(0, 10)
}

/** The labels of the referential's types (T066), read through the developer operation. */
export async function eventTypeLabels(dsl: Dsl): Promise<{ cure: string; surgery: string; radiotherapy: string }> {
  const entries = await dsl.developer.eventTypeReferential()
  const label = (type: string) => {
    const entry = entries.find((e) => e.type === type)
    expect(entry, `the referential holds ${type}`).toBeTruthy()
    return entry!.label
  }
  return { cure: label('cure'), surgery: label('surgery'), radiotherapy: label('radiotherapy-session') }
}

/** The sub-type labels the referential holds for cure (T066). */
export const LYMPHODEPLETION = 'Lymphodepletion cure'
export const TREATMENT_INFUSION = 'Treatment infusion'

export interface AgendaPatient {
  by: Enroller
  trial: string
  patient: NewPatient
}

/** A patient enrolled by a new enroller (default browser) in an ACTIVE trial, its record open on its agenda (T069). */
export async function patientAgenda(dsl: Dsl, fixed: Fixed): Promise<AgendaPatient> {
  const by = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, by.organizations, 'AURORA-2')
  const patient = await enrol(by.app, wholePatient(trial))
  await by.app.openPatient(patient.trialIdentifier)
  await by.app.openAgenda()
  return { by, trial, patient }
}

/** The day (yyyy-mm-dd) of the instant `iso` in `timeZone` (organizations default to Europe/Paris). */
export function isoDayIn(iso: string, timeZone = 'Europe/Paris'): string {
  const [d, m, y] = dayIn(iso, timeZone).split('/')
  return `${y}-${m}-${d}`
}

/** A patient's agenda (as `patientAgenda`) holding these events, each added through the agenda (T069, T070); the agenda stays open. */
export async function agendaWith(dsl: Dsl, fixed: Fixed, events: EventInput[]): Promise<AgendaPatient> {
  const given = await patientAgenda(dsl, fixed)
  for (const event of events) expect(await given.by.app.addEvent(event), `the event of ${event.day} is added`).toBeNull()
  return given
}

/**
 * In the open agenda, opens the event on `day` (the one whose card reads `label`, folded match, when several share the day) and returns
 * its read-mode detail.
 */
export async function openEventOn(app: Practitioner, day: string, label?: string): Promise<EventDetailView> {
  await app.showAgendaMonth(day.slice(0, 7))
  const cards = (await app.agenda()).cards.filter((c) => c.day === day && (label === undefined || fold(c.label) === fold(label)))
  expect(cards.length, `one event card on ${day}${label ? ` reading ${label}` : ''}, read ${JSON.stringify(cards)}`).toBe(1)
  await app.openAgendaEvent(day, cards[0].label)
  const detail = await app.eventDetail()
  expect(detail, `the detail of the event of ${day} is shown`).not.toBeNull()
  return detail as EventDetailView
}

/** The event of `day` as the system records it, found by its type and sub-type (identifiers): a treatment infusion by default. */
export function eventRef(day: string, type = 'cure', subType: string | null = 'treatment-infusion'): EventRef {
  return { type, subType, day }
}

/** Whether the read-mode inspector offers a gesture of this kind. */
export function offers(detail: EventDetailView | null, kind: EventActionKind): boolean {
  return (detail?.actions ?? []).some((a) => a.kind === kind)
}

/** In the open agenda, opens the event on `day` and cancels it, with these values (T074 note, T077 reason); expects it cancelled. */
export async function cancelEventOn(app: Practitioner, day: string, values: { note?: string; reason?: string; otherText?: string } = {}): Promise<void> {
  await openEventOn(app, day)
  await app.startCancellingEvent()
  if (values.note !== undefined) await app.writeCancellationNote(values.note)
  if (values.reason !== undefined) await app.pickCancellationReason(values.reason, values.otherText)
  expect(await app.confirmEventCancellation(), `the event of ${day} is cancelled`).toBeNull()
}

/** In the open agenda, opens the event on `day` and reschedules it to `slot`; expects it rescheduled. */
export async function rescheduleEventOn(app: Practitioner, day: string, slot: { day?: string; start?: string; end?: string; note?: string }): Promise<void> {
  await openEventOn(app, day)
  await app.startReschedulingEvent()
  await app.fillEventRescheduling(slot)
  expect(await app.confirmEventRescheduling(), `the event of ${day} is rescheduled`).toBeNull()
}

/** A second ACTIVE practitioner (consent accepted) of the same ACTIVE structure as `of` (its first one), in a browser of its own, reaching the same patients. */
export async function colleagueOf(dsl: Dsl, fixed: Fixed, of: Enroller): Promise<Practitioner> {
  const p = await newPractitioner(dsl, 'Martin', 'Paul')
  await dsl.backOffice.associateStructures(p.email, [{ organization: of.organizations[0], structure: of.structures[0], roles: ['Telemonitoring operator'] }])
  await dsl.backOffice.invitePractitioner(p.email)
  const app = dsl.device(alias('colleague')).practitioner
  expect(await app.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
  await app.acceptConsent()
  return app
}

/** An ACTIVE organization whose Timezone is `timezone` (IANA). */
export async function organizationIn(dsl: Dsl, timezone: string, label = 'Westfield Clinic'): Promise<string> {
  const name = await draftOrganization(dsl, label)
  await dsl.backOffice.openOrganization(name)
  await dsl.backOffice.editOrganizationGeneral({ timezone })
  expect(await dsl.backOffice.saveOrganizationGeneral()).toBeNull()
  await dsl.backOffice.activateOrganization(name)
  return name
}

/** A Module of its own (one numeric question), provisioned through the developer operations (T062, T064). */
export async function programModule(dsl: Dsl, label = 'Weight check'): Promise<string> {
  const sensor = await ownSensor(dsl, { label: `${label} sensor`, questions: [numericQuestion()] })
  return ownModule(dsl, [{ kind: 'question', sensor: sensor.name, required: true }], { label })
}

/** A scenario anchored on the treatment infusion, one explicit control point on the infusion day requesting `modules`. */
export function infusionScenario(modules: string[], name = alias('Around the infusion')): ScenarioInput {
  return {
    name,
    anchor: { kind: 'patient event', eventType: 'cure', subType: 'treatment-infusion', catchUp: false },
    steps: [
      {
        kind: 'explicit',
        label: null,
        sourceEvent: null,
        controlPoints: [{ id: libraryKey('infusion-day'), offset: daysOffset(0), occurrenceName: 'Infusion day', requests: modules.map((m) => dayRequest(m, 0, 1)) }],
      },
    ],
  }
}

/** A Program Template of its own (aliased `label`, manual triggers) with one infusion scenario requesting `modules` (T067). */
export async function ownProgramTemplate(dsl: Dsl, label: string, modules: string[]): Promise<{ name: string; scenario: string }> {
  const scenario = infusionScenario(modules)
  const name = alias(label)
  const input: ProgramTemplateInput = {
    key: libraryKey(label),
    name,
    description: 'Follow-up around the treatment infusion.',
    technicalIdentifier: libraryKey(label),
    triggers: { activation: 'manual practitioner action', deactivation: 'manual practitioner action' },
    scenarios: [scenario],
  }
  expect(await dsl.developer.provisionProgramTemplate(input), `template ${name} is provisioned`).toBeNull()
  return { name, scenario: scenario.name }
}

export interface ConductingTrial {
  /** The catalog trial's name. */
  trial: string
  /** The programs it conducts, in the order given (Program Template names). */
  programs: string[]
  /** The scenario name of each program, in the same order. */
  scenarios: string[]
  /** The Module every program requests. */
  module: string
}

/** A catalog trial of its own (aliased `label`, ACTIVE, Oncology, arms "Cohort 1" to "Cohort 4" unless overridden) conducting one own Program Template per entry of `programs` (T078). */
export async function trialConducting(
  dsl: Dsl,
  programs: string[],
  label = 'AURORA-2',
  overrides: Partial<import('../dsl').CatalogTrial> = {},
): Promise<ConductingTrial> {
  const module = await programModule(dsl)
  const templates = []
  for (const program of programs) templates.push(await ownProgramTemplate(dsl, program, [module]))
  const trial = await catalogTrial(dsl, label, { controlArms: ['Cohort 1', 'Cohort 2', 'Cohort 3', 'Cohort 4'], ...overrides })
  if (templates.length) expect(await dsl.developer.associateProgramTemplates(trial, templates.map((t) => t.name))).toBeNull()
  return { trial, programs: templates.map((t) => t.name), scenarios: templates.map((t) => t.scenario), module }
}

/**
 * An ACTIVE practitioner (consent accepted, in `on` or the default browser) affiliated to one ACTIVE Oncology structure of `organization`
 * (a new ACTIVE one when absent) and to the ACTIVE deployment of the catalog trial `trial` there (deployed and activated here).
 */
export async function programTeam(dsl: Dsl, fixed: Fixed, trial: string, options: { organization?: string; on?: Practitioner } = {}): Promise<Enroller> {
  const organization = options.organization ?? (await activeOrganization(dsl))
  const structure = await activeStructure(dsl, organization, 'Day hospital', 'Oncology')
  await deployedTrial(dsl, organization, trial, true)
  const p = await newPractitioner(dsl)
  await dsl.backOffice.associateStructures(p.email, [{ organization, structure, roles: ['Telemonitoring operator'] }])
  await affiliateToTrials(dsl, p.email, [{ trial, organization, roles: ['Telemonitoring operator'] }])
  await dsl.backOffice.invitePractitioner(p.email)
  const app = options.on ?? dsl.practitioner
  expect(await app.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
  await app.acceptConsent()
  return { ...p, app, organizations: [organization], structures: [structure] }
}

/** The seeded reference program (T068), associated with AURORA-2 by the seed (T078). */
export const QOL_PROGRAM = 'Quality of Life follow-up · ePRO follow-up'

/** Signs the practitioner `email` in on a new device (after the test clock moved past the session's limits) and opens the patient's agenda there. */
export async function agendaOnNewDevice(dsl: Dsl, email: string, trialIdentifier: string): Promise<Practitioner> {
  const app = dsl.device(alias('practitioner browser')).practitioner
  expect(await app.signIn(email, PASSWORD)).toBeNull()
  await app.openPatient(trialIdentifier)
  await app.openAgenda()
  return app
}
