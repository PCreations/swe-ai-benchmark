import type { ListSignal, SignalsListRow, SignalsListView, AnswerEvaluationView, EvaluationEntry, EvaluationSignal, EvaluationSignalsView, Grade, ModuleEvaluationView, QuestionAnswer, Refusal, SignalCondition, SignalElement, SignalRuleInput } from '../dsl'
import type { AreaPlace, Channel, Dsl, Duration, EventActionKind, EventDetailView, EventInput, EventRef, ProgramTemplateInput, ScenarioInput, LibrarySensor, ModuleBlockInput, NewPatient, Offset, QuestionInput, RequestInput, Reminders, SensorInput, Patient, WindowClose, AgendaControlPoint, PatientEnrollmentInput, PatientIdentityInput, Practitioner, PractitionerScreenKind, Role } from '../dsl'
import { alias, aliasEmail, expect, type Fixed, type SentMessage } from '../fixed'
import { QOL_FOLLOWUP } from './catalogue'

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

/** The time zone the engine scenarios' own Program Templates declare (the default Timezone of an organization too). */
export const ENGINE_ZONE = 'Europe/Paris'

/** The instant (ISO 8601, UTC) of the local time `time` (HH:MM) on `day` (yyyy-mm-dd) in `timeZone`. */
export function zonedInstant(day: string, time: string, timeZone: string): string {
  const [y, m, d] = day.split('-').map(Number)
  const [hh, mm] = time.split(':').map(Number)
  const wall = Date.UTC(y, m - 1, d, hh, mm)
  const offsetAt = (at: number) => {
    const parts = Object.fromEntries(
      new Intl.DateTimeFormat('en-US', { timeZone, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
        .formatToParts(new Date(at))
        .map((p) => [p.type, p.value]),
    )
    return Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day), Number(parts.hour), Number(parts.minute)) - at
  }
  const first = wall - offsetAt(wall)
  return new Date(wall - offsetAt(first)).toISOString()
}

/** The instant of the local time `time` on `day` in Europe/Paris. */
export function parisAt(day: string, time: string): string {
  return zonedInstant(day, time, ENGINE_ZONE)
}

/** Whether two instants (ISO 8601, any offset) are the same moment. */
export function sameInstant(a: string | null | undefined, b: string): boolean {
  return !!a && Date.parse(a) === Date.parse(b)
}

/**
 * A request on `module` whose window opens `open` days from the control point date at 10:00 (the Program Template's time zone) and closes
 * as `close` says (by default one day after the control point date, a day with no time of day), with these reminders (none by default).
 */
export function engineRequest(module: string, options: { open?: number; close?: WindowClose; reminders?: Reminders; openingTime?: string } = {}): RequestInput {
  return {
    module,
    window: { open: daysOffset(options.open ?? 0), close: options.close ?? closeAfter(1), openingTime: options.openingTime ?? '10:00', closingTime: null },
    ...(options.reminders ? { reminders: options.reminders } : {}),
  }
}

/** A window closing `days` days after the control point date. */
export function closeAfter(days: number): WindowClose {
  return { kind: 'offset', offset: daysOffset(days) }
}

/** A window closing at the next occurrence, at most `atMost` days after the control point date (null: no bound). */
export function closeAtNext(atMost: number | null): WindowClose {
  return { kind: 'at next', atMost: atMost === null ? null : daysOffset(atMost) }
}

/** A control point of an engine scenario's explicit step: its offset from the anchor date (days) and its requests. */
export interface EngineControlPoint {
  offset: number
  requests: RequestInput[]
  occurrenceName?: string
}

/**
 * A Program Template of its own (aliased `label`, time zone Europe/Paris, manual triggers) with one scenario anchored on `anchor` (the
 * treatment infusion by default) holding one explicit step with these control points.
 */
export function engineTemplate(
  label: string,
  controlPoints: EngineControlPoint[],
  anchor: { eventType: string; subType: string | null } = { eventType: 'cure', subType: 'treatment-infusion' },
): ProgramTemplateInput {
  return {
    key: libraryKey(label),
    name: alias(label),
    description: 'Follow-up around a patient event.',
    technicalIdentifier: libraryKey(label),
    timeZone: ENGINE_ZONE,
    triggers: { activation: 'manual practitioner action', deactivation: 'manual practitioner action' },
    scenarios: [
      {
        name: alias('Around the event'),
        anchor: { kind: 'patient event', eventType: anchor.eventType, subType: anchor.subType, catchUp: false },
        steps: [
          {
            kind: 'explicit',
            label: null,
            sourceEvent: null,
            controlPoints: controlPoints.map((p, i) => ({ id: libraryKey(`cp-${i}`), offset: daysOffset(p.offset), occurrenceName: p.occurrenceName ?? null, requests: p.requests })),
          },
        ],
      },
    ],
  }
}

/** A catalog trial of its own (aliased `label`, ACTIVE, Oncology, arms "Arm A" and "Arm B") conducting these Program Templates, provisioned here (T067, T078). */
export async function engineTrial(dsl: Dsl, templates: ProgramTemplateInput[], label = 'AURORA-2'): Promise<string> {
  for (const template of templates) expect(await dsl.developer.provisionProgramTemplate(template), `template ${template.name} is provisioned`).toBeNull()
  const trial = await catalogTrial(dsl, label)
  expect(await dsl.developer.associateProgramTemplates(trial, templates.map((t) => t.name))).toBeNull()
  return trial
}

export interface FollowingPatient {
  /** The practitioner affiliated to the ACTIVE deployment who enrolled the patient and activated the program (default browser). */
  team: Enroller
  trial: string
  patient: NewPatient
  /** The patient's e-mail address and phone number on record, or null when not invited (no contact on record). */
  email: string | null
  phone: { national: string; e164: string } | null
  /** The patient app signed in as the patient (default patient browser), when asked. */
  app: Patient | null
  /** The test clock once the patient is set up: what reached the patient before (the invitation, the activation) is not the program's. */
  settledAt?: string
}

/**
 * A patient (whole identity, organization in Europe/Paris) of a new program team (T079) on `trial`, following `program`: invited (e-mail
 * and phone number on record) unless `invite` is false, signed in to the patient app with the consent accepted when `signedIn`.
 */
export async function followingPatient(
  dsl: Dsl,
  fixed: Fixed,
  trial: string,
  program: string,
  options: { invite?: boolean; signedIn?: boolean } = {},
): Promise<FollowingPatient> {
  const team = await programTeam(dsl, fixed, trial)
  let given: FollowingPatient
  if (options.signedIn) {
    const p = await activatedPatient(dsl, fixed, { by: { practitioner: team, trial }, acceptConsent: true })
    given = { team, trial, patient: p.patient, email: p.email, phone: p.phone, app: p.app }
  } else if (options.invite ?? true) {
    const p = await invitedPatient(dsl, fixed, { by: { practitioner: team, trial } })
    given = { team, trial, patient: p.patient, email: p.email, phone: p.phone, app: null }
  } else {
    given = { team, trial, patient: await enrol(team.app, wholePatient(trial)), email: null, phone: null, app: null }
  }
  await team.app.useApp()
  expect(await team.app.activateProgram(given.patient.trialIdentifier, program), `the patient follows ${program}`).toBeNull()
  return { ...given, settledAt: await fixed.clock.now() }
}

/** A patient (reduced identity, Cohort 1) of a new program team on AURORA-2, following the Quality of Life follow-up program (T068, T079). */
export async function qolPatient(dsl: Dsl, fixed: Fixed): Promise<AgendaPatient> {
  const by = await programTeam(dsl, fixed, 'AURORA-2')
  const patient = await enrol(by.app, reducedPatient('AURORA-2', {}, { arm: 'Cohort 1' }))
  expect(await by.app.activateProgram(patient.trialIdentifier, QOL_PROGRAM), 'the patient follows the Quality of Life follow-up program').toBeNull()
  return { by, trial: 'AURORA-2', patient }
}

/** Poses, bypassing the screens (T069, T070), an event on `day` for the patient: a treatment infusion by default. */
export async function pose(app: Practitioner, trialIdentifier: string, day: string, type = 'cure', subType: string | null = 'treatment-infusion'): Promise<void> {
  expect(await app.requestEventAddition(trialIdentifier, { type, subType, day }), `the ${subType ?? type} of ${day} is posed`).toBeNull()
}

/** The test clock keeps running once moved: what a move to an instant makes happen is stamped just after it, within this margin. */
const MOVE_MARGIN_MS = 60_000

/** The messages sent to `address` after `from` and up to `to` (instants, each taken with the margin of a clock move), in the order sent. */
export async function messagesBetween(fixed: Fixed, address: string, from: string, to: string): Promise<SentMessage[]> {
  const low = Date.parse(from) + MOVE_MARGIN_MS
  const high = Date.parse(to) + MOVE_MARGIN_MS
  return (await fixed.outbox.to(address)).filter((m) => Date.parse(m.sentAt) > low && Date.parse(m.sentAt) <= high)
}

/** A message body without its links, whitespace collapsed (to compare two messages of the same kind). */
export function withoutLinks(body: string): string {
  return body.replace(/https?:\/\/\S+|\/[\w/?=&.-]+/g, '').replace(/\s+/g, ' ').trim()
}

/** The patient app on a new device, signed in as `email` (T057), e.g. after the test clock moved past the session's limits. */
export async function patientOnNewDevice(dsl: Dsl, email: string): Promise<Patient> {
  const app = dsl.device(alias('patient phone')).patient
  expect(await app.signIn(email, PASSWORD)).toBeNull()
  return app
}

/** The practitioner app on a new device, signed in as `email`, e.g. after the test clock moved past the session's limits. */
export async function practitionerOnNewDevice(dsl: Dsl, email: string): Promise<Practitioner> {
  const app = dsl.device(alias('practitioner browser')).practitioner
  expect(await app.signIn(email, PASSWORD)).toBeNull()
  return app
}

/** A second ACTIVE practitioner (consent accepted, in a browser of its own) of the same structure as `of` and of the deployment of `trial` there (T031). */
export async function trialColleagueOf(dsl: Dsl, fixed: Fixed, of: Enroller, trial: string): Promise<Practitioner> {
  const p = await newPractitioner(dsl, 'Martin', 'Paul')
  await dsl.backOffice.associateStructures(p.email, [{ organization: of.organizations[0], structure: of.structures[0], roles: ['Telemonitoring operator'] }])
  await affiliateToTrials(dsl, p.email, [{ trial, organization: of.organizations[0], roles: ['Telemonitoring operator'] }])
  await dsl.backOffice.invitePractitioner(p.email)
  const app = dsl.device(alias('trial colleague')).practitioner
  expect(await app.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
  await app.acceptConsent()
  return app
}

/** Every message sent to the patient (its e-mail address and its phone number, when on record) after `from` and up to `to`. */
export async function messagesToPatient(fixed: Fixed, patient: { email: string | null; phone: { e164: string } | null; settledAt?: string }, from: string, to: string): Promise<SentMessage[]> {
  if (patient.settledAt && Date.parse(patient.settledAt) > Date.parse(from)) from = patient.settledAt
  return [
    ...(patient.email ? await messagesBetween(fixed, patient.email, from, to) : []),
    ...(patient.phone ? await messagesBetween(fixed, patient.phone.e164, from, to) : []),
  ]
}

export interface Engine extends FollowingPatient {
  /** The patient's clinical trial identifier. */
  id: string
  /** The Modules of its own the template requests, in the order given to `points`. */
  modules: string[]
  template: ProgramTemplateInput
  /** The program's name (the template's). */
  program: string
}

/**
 * `count` Modules of their own (one numeric question each), a template of its own (Europe/Paris, windows at 10:00) whose scenario, anchored
 * on `anchor` (the treatment infusion by default), holds these control points, a trial of its own conducting it, and a patient following it
 * (`followingPatient` options). The test clock is left as the caller set it.
 */
export async function engineFollowing(
  dsl: Dsl,
  fixed: Fixed,
  points: (modules: string[]) => EngineControlPoint[],
  options: { count?: number; invite?: boolean; signedIn?: boolean; anchor?: { eventType: string; subType: string | null } } = {},
): Promise<Engine> {
  const modules: string[] = []
  for (const label of ['Morning check', 'Evening check', 'Night check'].slice(0, options.count ?? 1)) modules.push(await programModule(dsl, label))
  const template = engineTemplate('Engine follow-up', points(modules), options.anchor)
  const trial = await engineTrial(dsl, [template])
  const p = await followingPatient(dsl, fixed, trial, template.name, { invite: options.invite, signedIn: options.signedIn })
  return { ...p, id: p.patient.trialIdentifier, modules, template, program: template.name }
}

/** How many entries of `list` read `name` (folded comparison). */
export function countOf(list: string[], name: string): number {
  return list.filter((entry) => fold(entry) === fold(name)).length
}

/** Moves the test clock to `instant`, signs the patient in on a new device and reads the questionnaires its Journal lists as pending (T092). */
export async function journalAt(dsl: Dsl, fixed: Fixed, email: string, instant: string): Promise<string[]> {
  await fixed.clock.set(instant)
  return (await patientOnNewDevice(dsl, email)).pendingQuestionnaires()
}

/** Opens the patient's record and agenda on `app`, browses to `month` (yyyy-mm) and reads the control points shown on days of that month (T090). */
export async function agendaControlPointsIn(app: Practitioner, trialIdentifier: string, month: string): Promise<AgendaControlPoint[]> {
  await app.openPatient(trialIdentifier)
  await app.openAgenda()
  await app.showAgendaMonth(month)
  const shown = await app.agendaControlPoints()
  expect(shown, 'a calendar is in view').not.toBeNull()
  return shown!.filter((p) => p.day.startsWith(month))
}

/**
 * The number of control points the patient's agenda shows on each day of `months` (days without any omitted), read on `app`, once the
 * agenda shows at least one control point on `settledOn` (polled for up to 30 seconds, the agenda reopened each time: the monitoring may
 * still be being computed).
 */
export async function agendaCounts(app: Practitioner, trialIdentifier: string, months: string[], settledOn: string): Promise<Record<string, number>> {
  await expect
    .poll(async () => (await agendaControlPointsIn(app, trialIdentifier, settledOn.slice(0, 7))).filter((p) => p.day === settledOn).length, {
      message: `the agenda shows a control point on ${settledOn} once the monitoring is computed`,
      timeout: 30_000,
    })
    .toBeGreaterThan(0)
  const counts: Record<string, number> = {}
  for (const month of months) for (const p of await agendaControlPointsIn(app, trialIdentifier, month)) counts[p.day] = (counts[p.day] ?? 0) + 1
  return counts
}

/** Polls (up to 30 seconds, the agenda reopened each time) the status the agenda shows for the one control point of `day`, until it reads `expected`. */
export async function expectAgendaStatus(app: Practitioner, trialIdentifier: string, day: string, expected: string, message: string): Promise<void> {
  await expect
    .poll(
      async () => {
        const points = (await agendaControlPointsIn(app, trialIdentifier, day.slice(0, 7))).filter((p) => p.day === day)
        return points.length === 1 ? points[0].status : `${points.length} control points on ${day}: ${JSON.stringify(points)}`
      },
      { message, timeout: 30_000 },
    )
    .toBe(expected)
}

/** The months (yyyy-mm) from the month of `from` to the month of `to`, both included. */
export function monthsBetween(from: string, to: string): string[] {
  const months: string[] = []
  let [y, m] = from.slice(0, 7).split('-').map(Number)
  const end = to.slice(0, 7)
  for (;;) {
    const month = `${y}-${String(m).padStart(2, '0')}`
    months.push(month)
    if (month >= end) return months
    m += 1
    if (m === 13) {
      m = 1
      y += 1
    }
  }
}

/**
 * The number of control points the reference program (catalogue §8.2) places on each day, for a patient whose timeline holds these
 * lymphodepletion cures and treatment infusions (days yyyy-mm-dd): one per control point, its scenario placed once per anchoring event.
 */
export function qolCountsFor(events: { lymphodepletion?: string[]; infusion?: string[] }): Record<string, number> {
  const counts: Record<string, number> = {}
  for (const scenario of QOL_FOLLOWUP.scenarios) {
    const anchors = scenario.anchor.subType === 'lymphodepletion' ? (events.lymphodepletion ?? []) : (events.infusion ?? [])
    for (const anchor of anchors) {
      let origin = anchor
      for (const step of scenario.steps) {
        if (step.kind === 'explicit') {
          for (const p of step.controlPoints) {
            const date = plusDays(origin, p.offset)
            counts[date] = (counts[date] ?? 0) + 1
          }
          origin = plusDays(origin, step.controlPoints[step.controlPoints.length - 1].offset)
        } else {
          for (let k = 0; k * step.every < step.lasts; k += 1) {
            const date = plusDays(origin, k * step.every)
            counts[date] = (counts[date] ?? 0) + 1
          }
          origin = plusDays(origin, step.lasts)
        }
      }
    }
  }
  return counts
}

/** The entries of `counts` whose day falls in `months` (to compare with what the agenda shows for those months). */
export function countsIn(counts: Record<string, number>, months: string[]): Record<string, number> {
  return Object.fromEntries(Object.entries(counts).filter(([day]) => months.includes(day.slice(0, 7))))
}

export interface QolJournalPatient extends AgendaPatient {
  email: string
  phone: { national: string; e164: string }
}

/**
 * A patient (reduced identity, Cohort 1) of a new program team on AURORA-2, invited with a unique e-mail address and phone number, whose
 * patient app is activated on the default patient browser (password set, consent accepted), following the Quality of Life follow-up program.
 */
export async function qolJournalPatient(dsl: Dsl, fixed: Fixed): Promise<QolJournalPatient> {
  const by = await programTeam(dsl, fixed, 'AURORA-2')
  const patient = await enrol(by.app, reducedPatient('AURORA-2', {}, { arm: 'Cohort 1' }))
  const email = aliasEmail('jane.doe')
  const phone = aliasPhone()
  expect(await by.app.invitePatient(patient.trialIdentifier, { email, phoneNumber: phone.national }, ['e-mail'])).toBeNull()
  await dsl.patient.followLink(await lastLinkTo(fixed, email))
  expect(await dsl.patient.setPassword(PASSWORD, PASSWORD)).toBeNull()
  await dsl.patient.acceptConsent()
  expect(await by.app.activateProgram(patient.trialIdentifier, QOL_PROGRAM), 'the patient follows the Quality of Life follow-up program').toBeNull()
  return { by, trial: 'AURORA-2', patient, email, phone }
}

/** The instant of the local time `time` on `day` in America/Los_Angeles, the reference program's time zone. */
export function laAt(day: string, time: string): string {
  return zonedInstant(day, time, 'America/Los_Angeles')
}

/**
 * A template of its own (aliased "Engine follow-up", Europe/Paris, windows as `points` gives them) requesting these existing Modules at
 * these control points around `anchor` (the treatment infusion by default), a trial of its own conducting it, and a patient following it
 * (`followingPatient` options). The test clock is left as the caller set it.
 */
export async function engineFollowingModules(
  dsl: Dsl,
  fixed: Fixed,
  modules: string[],
  points: (modules: string[]) => EngineControlPoint[],
  options: { invite?: boolean; signedIn?: boolean; anchor?: { eventType: string; subType: string | null } } = {},
): Promise<Engine> {
  const template = engineTemplate('Engine follow-up', points(modules), options.anchor)
  const trial = await engineTrial(dsl, [template])
  const p = await followingPatient(dsl, fixed, trial, template.name, { invite: options.invite, signedIn: options.signedIn })
  return { ...p, id: p.patient.trialIdentifier, modules, template, program: template.name }
}

/**
 * As `engineFollowing` with a signed-in patient, but with every browser of its own: the program team on a device of its own and the patient
 * activated (password set, consent accepted) on another one, so that a second patient can be set up beside the default browsers' one.
 */
export async function engineFollowingElsewhere(dsl: Dsl, fixed: Fixed, points: (modules: string[]) => EngineControlPoint[], options: { count?: number } = {}): Promise<Engine> {
  const modules: string[] = []
  for (const label of ['Morning check', 'Evening check', 'Night check'].slice(0, options.count ?? 1)) modules.push(await programModule(dsl, label))
  const template = engineTemplate('Engine follow-up', points(modules))
  const trial = await engineTrial(dsl, [template])
  const team = await programTeam(dsl, fixed, trial, { on: dsl.device(alias('other team')).practitioner })
  const p = await activatedPatient(dsl, fixed, { by: { practitioner: team, trial }, acceptConsent: true, on: dsl.device(alias('other patient')).patient })
  await team.app.useApp()
  expect(await team.app.activateProgram(p.patient.trialIdentifier, template.name), `the patient follows ${template.name}`).toBeNull()
  return { team, trial, patient: p.patient, email: p.email, phone: p.phone, app: p.app, id: p.patient.trialIdentifier, modules, template, program: template.name }
}

/** A Module of its own (aliased `label`) composing one Sensor of its own per entry of `sensors` (its questions, in order), each block required unless its index is in `optionalBlocks`. */
export async function questionnaireModule(dsl: Dsl, label: string, sensors: QuestionInput[][], optionalBlocks: number[] = []): Promise<string> {
  const blocks: ModuleBlockInput[] = []
  for (const [i, questions] of sensors.entries()) {
    const sensor = await ownSensor(dsl, { label: `${label} part ${i + 1}`, questions })
    blocks.push({ kind: 'question', sensor: sensor.name, required: !optionalBlocks.includes(i) })
  }
  return ownModule(dsl, blocks, { label })
}

export interface Answering extends Engine {
  /** The patient app, signed in on a new device at the instant `at`. */
  patientApp: Patient
  /** The Module the questionnaire requests (its name, as the Journal shows it). */
  module: string
}

/**
 * A signed-in patient following a template of its own whose one control point, on the treatment infusion posed on `anchorDay`, requests
 * `module` (a Module of its own built from these Sensors' questions, or the existing Module named) in a window opening at 10:00
 * (Europe/Paris) that day and closing `close` days after it (2 by default). The test clock is set to 08:00 three days before `anchorDay` for
 * the set-up, then to `at`, where the patient signs in on a new device; when `start`, the patient opens the questionnaire's card in the
 * Journal and starts it (T093).
 */
export async function answeringPatient(
  dsl: Dsl,
  fixed: Fixed,
  content: QuestionInput[][] | { module: string },
  options: { anchorDay: string; at: string; close?: number; start?: boolean },
): Promise<Answering> {
  await fixed.clock.set(parisAt(plusDays(options.anchorDay, -3), '08:00'))
  const module = Array.isArray(content) ? await questionnaireModule(dsl, 'Daily check', content) : content.module
  const g = await engineFollowingModules(dsl, fixed, [module], ([m]) => [{ offset: 0, requests: [engineRequest(m, { close: closeAfter(options.close ?? 2) })] }], { signedIn: true })
  await pose(g.team.app, g.id, options.anchorDay)
  await fixed.clock.set(options.at)
  const patient = await patientOnNewDevice(dsl, g.email!)
  if (options.start) {
    await patient.openJournalCard(module)
    await patient.startFromIntroduction()
  }
  return { ...g, patientApp: patient, module }
}

/** A counter or a fraction as read, lower-cased with every whitespace removed (to compare "Question 1/3" with "Question 1 / 3"). */
export function compact(text: string | null | undefined): string {
  return (text ?? '').replace(/\s+/g, '').toLowerCase()
}

/** One step of answering the question shown: an answer (several gestures on it, e.g. two options toggled), a "Skip", or nothing given. */
export type AnswerStep = QuestionAnswer | QuestionAnswer[] | 'skip' | 'nothing'

/**
 * On `patient`, opens the Journal card of `module`, starts it (T093) and goes through its questions with `steps`, one per question presented:
 * each step's answer (its gestures in order) then "Next" ('skip' triggers "Skip" instead; 'nothing' gives no answer); on the last step, gives its answer (or
 * nothing) and sends ("Send my answers", T095). Returns as `sendPreparedAnswers`.
 */
export async function answerWith(patient: Patient, module: string, steps: AnswerStep[]): Promise<Refusal> {
  await patient.openJournalCard(module)
  await patient.startFromIntroduction()
  for (const [i, step] of steps.entries()) {
    const last = i === steps.length - 1
    if (step === 'skip') {
      await patient.skipQuestion()
      continue
    }
    if (step !== 'nothing') for (const gesture of Array.isArray(step) ? step : [step]) await patient.answerQuestion(gesture)
    if (!last) await patient.nextQuestion()
  }
  return patient.sendPreparedAnswers()
}

/** The seeded Sensor `pain-24h` (catalogue §3.2), its three question ids and their patient wordings. */
export const PAIN_24H = 'General pain · 24 hours'
export const PAIN_WORDINGS = {
  frequency: 'In the last 24 hours, how frequently did you have pain?',
  severity: 'In the last 24 hours, how severe was your pain at its worst?',
  interference: 'In the last 24 hours, how much did your pain get in the way of your usual daily activities?',
}

/** The names a line of the evaluation views may read for a question of the seeded `pain-24h` (its internal name, or its patient wording). */
export function painQuestion(id: 'frequency' | 'severity' | 'interference'): string[] {
  return [id[0].toUpperCase() + id.slice(1), PAIN_WORDINGS[id]]
}

/** The seeded reusable response scales (catalogue §2) the questions of `pain-24h` link, by question id. */
const PAIN_SCALES = { frequency: 'Graded symptom · Frequency', severity: 'Graded symptom · Severity', interference: 'Graded symptom · Interference' } as const

/**
 * A Sensor of its own (unique name, T062) reproducing the seeded `pain-24h` (catalogue §3.2): measuring General pain, questions `frequency`,
 * `severity` and `interference`, each linking its seeded graded scale (whose options, published numbers and score rule
 * `published-number-score` it copies, catalogue §2 and §6), the last two shown only when `frequency` is not `never`. The shared seeded
 * Sensor itself is never given a rule, so that no other scenario sees one on it.
 */
export async function painReplica(dsl: Dsl): Promise<string> {
  const question = (id: keyof typeof PAIN_SCALES): QuestionInput => ({
    id,
    internalName: id[0].toUpperCase() + id.slice(1),
    wording: PAIN_WORDINGS[id],
    format: { kind: 'single choice', options: [], presentation: 'vertical list' },
    scale: PAIN_SCALES[id],
    ...(id === 'frequency' ? {} : { condition: { source: 'frequency', operator: 'not equals' as const, values: ['never'] } }),
  })
  const sensor = await ownSensor(dsl, { label: PAIN_24H, observable: 'General pain', questions: [question('frequency'), question('severity'), question('interference')] })
  return sensor.name
}

/**
 * Opens the record of the patient on `app`, its "Evaluation" tab (T128) and the `index`-th entry of `module` (T129), and returns that
 * module's evaluation once `ready` holds for it, polled for up to 30 seconds (the record reopened each time: the engine evaluates a capture
 * with no user gesture).
 */
export async function moduleEvaluationOf(
  app: Practitioner,
  trialIdentifier: string,
  module: string,
  ready: (view: ModuleEvaluationView) => boolean = () => true,
  index = 0,
): Promise<ModuleEvaluationView> {
  let last: ModuleEvaluationView | null = null
  await expect
    .poll(
      async () => {
        await app.openPatient(trialIdentifier)
        await app.openEvaluations()
        await app.openModuleEvaluation(module, index)
        last = await app.moduleEvaluation()
        return last !== null && ready(last)
      },
      { message: `the evaluation of ${module} is shown as expected`, timeout: 30_000 },
    )
    .toBe(true)
  return last!
}

/** As `moduleEvaluationOf`, then opens the answer of the question reading one of `names` (T132) and returns it once `ready` holds for it. */
export async function answerEvaluationOf(
  app: Practitioner,
  trialIdentifier: string,
  module: string,
  names: string[],
  ready: (view: AnswerEvaluationView) => boolean = () => true,
): Promise<AnswerEvaluationView> {
  let last: AnswerEvaluationView | null = null
  await expect
    .poll(
      async () => {
        await app.openPatient(trialIdentifier)
        await app.openEvaluations()
        await app.openModuleEvaluation(module)
        await app.openAnswerEvaluation(names)
        last = await app.answerEvaluation()
        return last !== null && ready(last)
      },
      { message: `the answer to ${names[0]} in ${module} is shown as expected`, timeout: 30_000 },
    )
    .toBe(true)
  return last!
}

/** The entries of the open evaluation list (T128) of the patient, read on `app` from the record. */
export async function evaluationEntriesOf(app: Practitioner, trialIdentifier: string): Promise<EvaluationEntry[]> {
  await app.openPatient(trialIdentifier)
  await app.openEvaluations()
  return app.evaluationEntries()
}

/** The signals of an evaluation section raised on the element whose name `raisedBy` holds (folded comparison), with their grades. */
export function signalsNaming(view: EvaluationSignalsView, name: string): EvaluationSignal[] {
  return view.signals.filter((s) => fold(s.raisedBy).includes(fold(name)))
}

/** A single-choice question of its own (Never / Sometimes / Often, stored as such) whose name for the practitioner is `name`. */
export function namedChoice(id: string, name: string, overrides: Partial<QuestionInput> = {}): QuestionInput {
  return choiceQuestion(id, { practitionerName: name, wording: `How often did you notice ${name.toLowerCase()}?`, ...overrides })
}

/** Scores the options of the choice question `question` of `sensor` Never 0, Sometimes 1, Often 2 (T104); expects it accepted. */
export async function scoreChoice(dsl: Dsl, sensor: string, question: string): Promise<void> {
  const scores = [
    { value: 'never', score: 0 },
    { value: 'sometimes', score: 1 },
    { value: 'often', score: 2 },
  ]
  expect(await dsl.developer.setOptionScores(sensor, question, scores), `the options of ${question} are scored 0, 1 and 2`).toBeNull()
}

/**
 * A Module of its own composing these Sensors (each block required), and a signed-in patient whose questionnaire it is (`answeringPatient`):
 * its one control point is on `anchorDay` (the treatment infusion), its window opening at 10:00 that day and closing `close` days after it
 * (2 by default); the patient signed in on a new device at `at`.
 */
export async function ownQuestionnaire(
  dsl: Dsl,
  fixed: Fixed,
  sensors: string[],
  options: { anchorDay: string; at: string; close?: number; label?: string },
): Promise<Answering> {
  const module = await ownModule(dsl, sensors.map((sensor) => ({ kind: 'question' as const, sensor, required: true })), { label: options.label ?? 'Scored check' })
  return answeringPatient(dsl, fixed, { module }, { anchorDay: options.anchorDay, at: options.at, close: options.close })
}

/** A condition on the answer's score at the current capture: "Answer · score · current capture · Is `score`" (T108 grammar). */
export function answerScoreIs(score: string): SignalCondition {
  return { source: 'Answer', attribute: 'score', period: 'current capture', operator: 'Is', value: score }
}

/** A condition on the collection status at the current capture: "Collection · status · current capture · Is `status`" (T108 grammar). */
export function collectionStatusIs(status: string): SignalCondition {
  return { source: 'Collection', attribute: 'status', period: 'current capture', operator: 'Is', value: status }
}

/** A signal rule of its own (unique key and name, aliased `label`) written for `writtenFor`, raising `raise` when `condition` holds. */
export function ownSignalRule(label: string, writtenFor: SignalRuleInput['writtenFor'], condition: SignalCondition, raise: Grade): SignalRuleInput {
  return { key: libraryKey(label), name: alias(label), writtenFor, clauses: [{ conditions: [condition], raise }] }
}

/** Defines `rule` (T108) and associates it with each of `elements`; expects every operation accepted. */
export async function ruleOn(dsl: Dsl, rule: SignalRuleInput, elements: SignalElement[]): Promise<void> {
  expect(await dsl.developer.defineSignalRule(rule), `the rule ${rule.name} is defined`).toBeNull()
  for (const element of elements) expect(await dsl.developer.associateSignalRule(rule.key, element), `the rule ${rule.name} is associated with ${JSON.stringify(element)}`).toBeNull()
}

/** A Sensor of its own (aliased `label`) with these choice questions, each scored Never 0, Sometimes 1, Often 2 (T104). */
export async function scoredSensor(dsl: Dsl, questions: QuestionInput[], label = 'Signal check'): Promise<string> {
  const sensor = (await ownSensor(dsl, { label, questions })).name
  for (const q of questions) await scoreChoice(dsl, sensor, q.id)
  return sensor
}

/** A catalog trial of its own (aliased `label`, ACTIVE, Oncology, arms "Arm A" and "Arm B" unless overridden) conducting these Program Templates, provisioned here (T067, T078). */
export async function monitoringTrial(dsl: Dsl, templates: ProgramTemplateInput[], overrides: Partial<import('../dsl').CatalogTrial> = {}, label = 'AURORA-2'): Promise<string> {
  for (const template of templates) expect(await dsl.developer.provisionProgramTemplate(template), `template ${template.name} is provisioned`).toBeNull()
  const trial = await catalogTrial(dsl, label, overrides)
  expect(await dsl.developer.associateProgramTemplates(trial, templates.map((t) => t.name))).toBeNull()
  return trial
}

export interface ListTeam {
  /** The program team: an ACTIVE practitioner of one Oncology structure and of the trial's ACTIVE deployment in its organization (T079). */
  team: Enroller
  trial: string
}

/**
 * These Program Templates, a catalog trial of its own conducting them (`trialOverrides` applied), and a program team on it (`programTeam`,
 * in `on` or the default browser) on `organization` (a new ACTIVE one when absent).
 */
export async function listTeam(
  dsl: Dsl,
  fixed: Fixed,
  templates: ProgramTemplateInput[],
  options: { organization?: string; trialOverrides?: Partial<import('../dsl').CatalogTrial>; on?: Practitioner } = {},
): Promise<ListTeam> {
  const trial = await monitoringTrial(dsl, templates, options.trialOverrides)
  const team = await programTeam(dsl, fixed, trial, { organization: options.organization, on: options.on })
  return { team, trial }
}

export interface MonitoredPatient {
  patient: NewPatient
  /** Its clinical trial identifier. */
  id: string
  /** Its e-mail address (the patient app is activated with it), or null when not invited. */
  email: string | null
}

/**
 * A patient enrolled by the team of `given` under its trial (a whole identity with these overrides, or a reduced one when `reduced`; "Arm A"),
 * following `program` (activated from the record, T079; none when null). When `signedIn`, the patient is first invited with a unique e-mail
 * address and phone number and activates the patient app on a browser of its own (password set, consent accepted), to answer later on a new
 * device (`patientOnNewDevice`).
 */
export async function monitoredPatient(
  dsl: Dsl,
  fixed: Fixed,
  given: ListTeam,
  program: string | null,
  options: { identity?: Partial<PatientIdentityInput>; enrollment?: Partial<PatientEnrollmentInput>; reduced?: boolean; signedIn?: boolean } = {},
): Promise<MonitoredPatient> {
  const app = given.team.app
  await app.useApp()
  const patient = await enrol(app, (options.reduced ? reducedPatient : wholePatient)(given.trial, options.identity, options.enrollment))
  let email: string | null = null
  if (options.signedIn) {
    email = aliasEmail('jane.doe')
    expect(await app.invitePatient(patient.trialIdentifier, { email, phoneNumber: aliasPhone().national }, ['e-mail']), 'the patient is invited').toBeNull()
    const device = dsl.device(alias('patient browser')).patient
    await device.followLink(await lastLinkTo(fixed, email))
    expect(await device.setPassword(PASSWORD, PASSWORD), 'the patient sets a password').toBeNull()
    await device.acceptConsent()
    await app.useApp()
  }
  if (program !== null) expect(await app.activateProgram(patient.trialIdentifier, program), `the patient follows ${program}`).toBeNull()
  return { patient, id: patient.trialIdentifier, email }
}

/** Opens the Signals list on `app` (T115) and reads it, scrolled until every row is loaded. */
export async function wholeSignalsList(app: Practitioner): Promise<SignalsListView> {
  await app.openSignalsList()
  for (let i = 0; i < 20; i += 1) {
    const view = await app.signalsList()
    if (view.emptyState) return view
    if ((await app.scrollSignalsList()).allLoaded) break
  }
  return app.signalsList()
}

/** The row showing the identifier `id`, or undefined. */
export function rowOf(rows: SignalsListRow[], id: string): SignalsListRow | undefined {
  return rows.find((r) => r.identifiers.includes(id))
}

/** Which of `ids` the rows show, in display order. */
export function idsShown(rows: SignalsListRow[], ids: string[]): string[] {
  return rows.flatMap((r) => ids.filter((id) => r.identifiers.includes(id)))
}

/**
 * Reopens the Signals list on `app` (scrolled until every row is loaded) until the row of `id` satisfies `ready`, for up to 30 seconds (the
 * engine evaluates captures with no user gesture), and returns that row.
 */
export async function signalsRowWhen(app: Practitioner, id: string, ready: (row: SignalsListRow) => boolean, message: string): Promise<SignalsListRow> {
  let last: SignalsListRow | undefined
  try {
    await expect
      .poll(
        async () => {
          last = rowOf((await wholeSignalsList(app)).rows, id)
          return last !== undefined && ready(last)
        },
        { message, timeout: 30_000 },
      )
      .toBe(true)
  } catch (e) {
    // the poll's message is fixed before it runs: the last value read is only known once it gave up
    throw new Error(`${message}; last read ${JSON.stringify(last)}\n${(e as Error).message}`)
  }
  return last!
}

/** The signals of a row raised on an answer (T116). */
export function answerSignals(row: SignalsListRow): ListSignal[] {
  return row.signals.signals.filter((s) => s.kind === 'answer')
}

/** The grades of a row's signals of this kind, in display order. */
export function gradesOf(row: SignalsListRow, kind: ListSignal['kind']): (Grade | null)[] {
  return row.signals.signals.filter((s) => s.kind === kind).map((s) => s.grade)
}

/** Whether `text` names the day `iso` (yyyy-mm-dd): as dd/mm/yyyy, yyyy-mm-dd, or with its day number, English month name and year. */
export function namesDay(text: string | null | undefined, iso: string): boolean {
  if (!text) return false
  const [y, m, d] = iso.split('-')
  const month = new Date(`${iso}T12:00:00Z`).toLocaleString('en-GB', { month: 'long', timeZone: 'UTC' }).toLowerCase()
  const t = text.toLowerCase()
  return t.includes(`${d}/${m}/${y}`) || t.includes(iso) || (t.includes(y) && t.includes(month.slice(0, 3)) && new RegExp(`\\b0?${Number(d)}\\b`).test(t))
}

/**
 * Waits `seconds` seconds of real time, the test clock untouched, so that what the platform does on its own shortly after a gesture or an
 * evaluation (T123) has happened before a scenario reads that it did not happen.
 */
export async function pause(seconds: number): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, seconds * 1000))
}

/** Changes, from the back-office General tab (T013), these fields of the practitioner with login email `email`; expects them saved. */
export async function editPractitioner(dsl: Dsl, email: string, changes: Partial<import('../dsl').PractitionerFields>): Promise<void> {
  await dsl.backOffice.openPractitioner(email)
  await dsl.backOffice.editPractitionerGeneral(changes)
  expect(await dsl.backOffice.savePractitionerGeneral(), `the practitioner ${email} is saved with ${JSON.stringify(changes)}`).toBeNull()
}

/** "<first name> <last name>, <profession>": a practitioner named with profession (T012, T122). */
export function namedWithProfession(p: { firstName: string; lastName: string }, profession: string): string {
  return `${p.firstName} ${p.lastName}, ${profession}`
}

export interface SignalTeam extends ListTeam {
  /** The (first) Module of its own every control point requests: questions "Nausea" (q1) then "Appetite" (q2), Never / Sometimes / Often. */
  module: string
  /** Every Module of its own the control points request, in order (the first is `module`). */
  modules: string[]
  /** The program's name (its template's). */
  program: string
  template: ProgramTemplateInput
}

/**
 * A Module of its own whose two choice questions, "Nausea" (q1) and "Appetite" (q2), each scored Never 0, Sometimes 1, Often 2, carry one
 * rule of its own raising MODERATE on "Sometimes" and SEVERE on "Often" (so an answer raises one signal per question answered above
 * "Never"); `count` such Modules (1 by default) composing that same Sensor; a template of its own whose control points, on these offsets
 * (days) from the treatment infusion, request each of them in a window opening at 10:00 (Europe/Paris) and closing one day after the
 * control point; a trial of its own conducting it, and a program team on it (`listTeam`). The test clock is left as the caller set it.
 */
export async function signalTeam(dsl: Dsl, fixed: Fixed, offsets: number[], options: { organization?: string; on?: Practitioner; count?: number } = {}): Promise<SignalTeam> {
  const sensor = await scoredSensor(dsl, [namedChoice('q1', 'Nausea'), namedChoice('q2', 'Appetite')])
  const rule = ownSignalRule('Graded check', 'question', answerScoreIs('1'), 'MODERATE')
  rule.clauses.push({ conditions: [answerScoreIs('2')], raise: 'SEVERE' })
  await ruleOn(dsl, rule, [
    { kind: 'question', sensor, question: 'q1' },
    { kind: 'question', sensor, question: 'q2' },
  ])
  const modules: string[] = []
  for (let i = 0; i < (options.count ?? 1); i += 1) modules.push(await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Graded check' }))
  const template = engineTemplate('Review follow-up', offsets.map((offset) => ({ offset, requests: modules.map((m) => engineRequest(m, { close: closeAfter(1) })) })))
  const given = await listTeam(dsl, fixed, [template], { organization: options.organization, on: options.on })
  return { ...given, module: modules[0], modules, program: template.name, template }
}

/** A patient of the team following its program (`monitoredPatient` options, signed in by default), the treatment infusion posed on `anchorDay` unless null. */
export async function signalPatient(
  dsl: Dsl,
  fixed: Fixed,
  g: SignalTeam,
  anchorDay: string | null,
  options: { identity?: Partial<PatientIdentityInput>; signedIn?: boolean } = {},
): Promise<MonitoredPatient> {
  const p = await monitoredPatient(dsl, fixed, g, g.program, { identity: options.identity, signedIn: options.signedIn ?? true })
  if (anchorDay !== null) await pose(g.team.app, p.id, anchorDay)
  return p
}

/** At the instant `instant`, the patient (on a new device) answers the team's Module: `nausea` then `appetite` ("Never", "Sometimes" or "Often"). */
export async function answerAt(dsl: Dsl, fixed: Fixed, p: MonitoredPatient, module: string, instant: string, nausea: string, appetite: string): Promise<void> {
  await fixed.clock.set(instant)
  expect(await answerWith(await patientOnNewDevice(dsl, p.email!), module, [{ choose: nausea }, { choose: appetite }]), `the patient answers ${nausea} and ${appetite}`).toBeNull()
}

/** Opens the Signals list on `app` (scrolled until every row is loaded) and reads the review of the row of `id` (T122, T124). */
export async function reviewOf(app: Practitioner, id: string): Promise<import('../dsl').SignalsListReview | null> {
  await wholeSignalsList(app)
  return app.signalsListReview(id)
}

/** Reopens the Signals list on `app` until the review of the row of `id` satisfies `ready`, for up to 30 seconds, and returns it. */
export async function reviewWhen(
  app: Practitioner,
  id: string,
  ready: (review: import('../dsl').SignalsListReview) => boolean,
  message: string,
): Promise<import('../dsl').SignalsListReview> {
  let last: import('../dsl').SignalsListReview | null = null
  try {
    await expect
      .poll(
        async () => {
          last = await reviewOf(app, id)
          return last !== null && ready(last)
        },
        { message, timeout: 30_000 },
      )
      .toBe(true)
  } catch (e) {
    // the poll's message is fixed before it runs: the last value read is only known once it gave up
    throw new Error(`${message}; last read ${JSON.stringify(last)}\n${(e as Error).message}`)
  }
  return last!
}

/** The review status a row reads, or null. */
export function statusOf(review: import('../dsl').SignalsListReview | null): string | null {
  return review?.review?.status ?? null
}

/** Opens the Signals list on `app` and sets the patient `id` to `status` from its row; expects the gesture not refused and nothing asked. */
export async function setFromList(app: Practitioner, id: string, status: import('../dsl').ReviewStatus): Promise<void> {
  await wholeSignalsList(app)
  const gesture = await app.setReviewStatusFromSignalsList(id, status)
  expect(gesture.refusal, `the patient ${id} is set to ${status}`).toBeNull()
}

/** As `trialColleagueOf`, returning the colleague's names and login email with its app. */
export async function trialColleague(dsl: Dsl, fixed: Fixed, of: Enroller, trial: string): Promise<GivenPractitioner & { app: Practitioner }> {
  const p = await newPractitioner(dsl, 'Martin', 'Paul')
  await dsl.backOffice.associateStructures(p.email, [{ organization: of.organizations[0], structure: of.structures[0], roles: ['Telemonitoring operator'] }])
  await affiliateToTrials(dsl, p.email, [{ trial, organization: of.organizations[0], roles: ['Telemonitoring operator'] }])
  await dsl.backOffice.invitePractitioner(p.email)
  const app = dsl.device(alias('trial colleague')).practitioner
  expect(await app.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
  await app.acceptConsent()
  return { ...p, app }
}

/**
 * Waits (Signals list reopened on `app`) until the row of `id` reads `count` signals of its latest answers, lets the platform's follow-up
 * happen (T123), then moves the test clock 5 minutes on, so that a view loaded next is loaded strictly after those signals were emitted.
 */
export async function afterSignals(fixed: Fixed, app: Practitioner, id: string, count: number): Promise<void> {
  await signalsRowWhen(app, id, (r) => answerSignals(r).length === count, `precondition: the row of ${id} reads ${count} signals`)
  await pause(5)
  await fixed.clock.advance(5)
}

/**
 * Signs the practitioner of `team` in on a new device, which the scenario uses as the team's app from then on: after the test clock moved
 * more than 24 hours past the team app's last use, its session there has ended (idle limit, T023).
 */
export async function teamOnNewDevice(dsl: Dsl, team: { email: string; app: Practitioner }): Promise<Practitioner> {
  team.app = await practitionerOnNewDevice(dsl, team.email)
  return team.app
}

/**
 * An ACTIVE practitioner (consent accepted, in `on` or the default browser) whose profession is `profession` (T013), affiliated to the
 * ACTIVE structure `structure` of `organization` when given, otherwise to a new ACTIVE Oncology structure of a new ACTIVE organization.
 */
export async function professional(
  dsl: Dsl,
  fixed: Fixed,
  profession: string,
  options: { organization?: string; structure?: string; on?: Practitioner; last?: string; first?: string } = {},
): Promise<Enroller> {
  const organization = options.organization ?? (await activeOrganization(dsl))
  const structure = options.structure ?? (await activeStructure(dsl, organization, 'Day hospital', 'Oncology'))
  const p = await newPractitioner(dsl, options.last, options.first)
  await editPractitioner(dsl, p.email, { profession })
  await dsl.backOffice.associateStructures(p.email, [{ organization, structure, roles: ['Telemonitoring operator'] }])
  await dsl.backOffice.invitePractitioner(p.email)
  const app = options.on ?? dsl.practitioner
  expect(await app.activateAccount(await lastLinkTo(fixed, p.email), PASSWORD)).toBeNull()
  await app.acceptConsent()
  return { ...p, app, organizations: [organization], structures: [structure] }
}

export interface NotedPatient {
  /** The practitioner writing in the record: profession "Nurse" unless told otherwise (default browser). */
  me: Enroller
  /** A colleague of the same structure (profession "Physician"), in a browser of its own, reaching the same patient. */
  colleague: Enroller
  trial: string
  patient: NewPatient
  /** The patient's clinical trial identifier. */
  id: string
}

/**
 * A patient (whole identity) enrolled under a trial of its own deployed and ACTIVE in the organization of a practitioner of its own
 * (`professional`, profession `profession`), and a colleague of the same structure (profession "Physician"); the record of the patient is
 * open in my app.
 */
export async function notedPatient(dsl: Dsl, fixed: Fixed, profession = 'Nurse'): Promise<NotedPatient> {
  const me = await professional(dsl, fixed, profession)
  const colleague = await professional(dsl, fixed, 'Physician', {
    organization: me.organizations[0],
    structure: me.structures[0],
    on: dsl.device(alias('colleague')).practitioner,
    last: 'Martin',
    first: 'Paul',
  })
  const trial = await openTrial(dsl, me.organizations, 'AURORA-2')
  await me.app.useApp()
  const patient = await enrol(me.app, wholePatient(trial))
  await me.app.openPatient(patient.trialIdentifier)
  return { me, colleague, trial, patient, id: patient.trialIdentifier }
}

/** Opens the record of the patient `id` on `app` and returns the note whose text holds `text` (folded comparison), or undefined. */
export async function noteOf(app: Practitioner, id: string, text: string): Promise<import('../dsl').NoteView | undefined> {
  await app.openPatient(id)
  return (await app.recordNotes()).find((n) => fold(n.text).includes(fold(text)))
}

/** Opens the record of the patient `id` on `app` and adds a note with this text from it (T135); expects it saved. */
export async function noteOn(app: Practitioner, id: string, text: string): Promise<void> {
  await app.openPatient(id)
  expect(await app.addNote(text), `the note "${text}" is saved`).toBeNull()
}

/** Opens the record of the patient `id` on `app` and changes the note whose text holds `from` to `to` (T136); expects it saved. */
export async function editNoteOn(app: Practitioner, id: string, from: string, to: string): Promise<void> {
  await app.openPatient(id)
  await app.startEditingNote(from)
  await app.writeNote(to)
  expect((await app.saveNoteEdit()).refusal, `the note "${from}" is changed to "${to}"`).toBeNull()
}

/**
 * As `signalTeam`, with a Sensor of its own whose choice questions are named `names` (q1, q2...; "Nausea" then "Appetite" by default),
 * each scored Never 0, Sometimes 1, Often 2 and carrying one rule of its own raising MODERATE on "Sometimes" and SEVERE on "Often"; the
 * rule (its name as the engine names it) and the Sensor are returned too.
 */
export async function emissionTeam(
  dsl: Dsl,
  fixed: Fixed,
  offsets: number[],
  options: { names?: string[]; count?: number; on?: Practitioner } = {},
): Promise<SignalTeam & { sensor: string; rule: SignalRuleInput }> {
  const names = options.names ?? ['Nausea', 'Appetite']
  const sensor = await scoredSensor(dsl, names.map((name, i) => namedChoice(`q${i + 1}`, name)))
  const rule = ownSignalRule('Graded check', 'question', answerScoreIs('1'), 'MODERATE')
  rule.clauses.push({ conditions: [answerScoreIs('2')], raise: 'SEVERE' })
  await ruleOn(dsl, rule, names.map((_, i) => ({ kind: 'question' as const, sensor, question: `q${i + 1}` })))
  const modules: string[] = []
  for (let i = 0; i < (options.count ?? 1); i += 1) modules.push(await ownModule(dsl, [{ kind: 'question', sensor, required: true }], { label: 'Graded check' }))
  const template = engineTemplate('Emission follow-up', offsets.map((offset) => ({ offset, requests: modules.map((m) => engineRequest(m, { close: closeAfter(1) })) })))
  const given = await listTeam(dsl, fixed, [template], { on: options.on })
  return { ...given, module: modules[0], modules, program: template.name, template, sensor, rule }
}

/** The test clock runs on after a set and the evaluation is asynchronous, so a status lands a few seconds past its minute: reading half a minute later keeps a floored and a rounded count equal. */
export const midMinute = (iso: string) => new Date(Date.parse(iso) + 30_000).toISOString()
