import type { Dsl, Practitioner, ReviewStatus } from '../dsl'
import { test, expect, alias, type Fixed, type SentMessage } from '../fixed'
import {
  activeStructure,
  affiliateToTrials,
  answerAt,
  closeAfter,
  deployedTrial,
  dissociateTrial,
  editPractitioner,
  type Enroller,
  engineRequest,
  engineTemplate,
  holds,
  monitoringTrial,
  organizationIn,
  parisAt,
  PASSWORD,
  plusDays,
  practitionerOnNewDevice,
  programModule,
  programTeam,
  reviewWhen,
  setFromList,
  signalPatient,
  signalTeam,
  suspendOrganization,
  wholePatient,
  zonedInstant,
} from './given'

// The daily summary (T126) is read in the outbox of the practitioner's login e-mail address: the messages it received after the set-up
// (invitation excluded). Each scenario has a practitioner of its own (English, so that the summary follows that language), affiliated to
// clinical trials of its own deployed ACTIVE in an organization of its own (Timezone Europe/Paris unless stated), each conducting a template
// of its own; a trial's monitored patients follow its program (T115). Statuses are set by hand from the Signals list (T122). The test clock
// runs the due jobs each time it is set: the set-up runs before 8:00 (or at the weekend), then the clock is moved to the morning tested.
// 2027-01-09 is a Saturday, 2027-01-11 a Monday.
// Not observable throughout: the trace of each send (recipient, organization, blocks, counts, moment, outcome, late) - no screen or
// developer operation reads it.
const SATURDAY = '2027-01-09'
const MONDAY = '2027-01-11'
const TUESDAY = '2027-01-12'
const ENGLISH = 'English (United Kingdom)'

interface SummaryTrial {
  trial: string
  program: string
}

interface SummaryTeam {
  team: Enroller
  organization: string
  trials: SummaryTrial[]
}

/** `count` trials of their own, each conducting a template of its own; the first deployed through a program team (T079) on `organization` (a new ACTIVE one when absent), the others deployed ACTIVE there and affiliated to the same practitioner, set to English. */
async function summaryTeam(dsl: Dsl, fixed: Fixed, count: number, options: { organization?: string; on?: Practitioner } = {}): Promise<SummaryTeam> {
  const trials: SummaryTrial[] = []
  for (let i = 0; i < count; i += 1) {
    const template = engineTemplate('Summary follow-up', [{ offset: 0, requests: [engineRequest(await programModule(dsl), { close: closeAfter(1) })] }])
    trials.push({ trial: await monitoringTrial(dsl, [template]), program: template.name })
  }
  const team = await programTeam(dsl, fixed, trials[0].trial, { organization: options.organization, on: options.on })
  const [organization] = team.organizations
  for (const t of trials.slice(1)) {
    await deployedTrial(dsl, organization, t.trial, true)
    await affiliateToTrials(dsl, team.email, [{ trial: t.trial, organization, roles: ['Telemonitoring operator'] }])
  }
  await editPractitioner(dsl, team.email, { favoriteLanguage: ENGLISH })
  return { team, organization, trials }
}

/** `count` patients enrolled under `t` in `organization` by `app` (bypassing the dialogs), each following its program unless `follow` is false. */
async function patientsOf(app: Practitioner, organization: string, t: SummaryTrial, count: number, follow = true): Promise<string[]> {
  await app.useApp()
  const ids: string[] = []
  for (let i = 0; i < count; i += 1) {
    const patient = wholePatient(t.trial)
    expect(await app.requestPatientCreation({ ...patient, organization, trial: t.trial }), `a patient of ${t.trial} is enrolled`).toBeNull()
    if (follow) expect(await app.requestProgramActivation(patient.trialIdentifier, t.program), `the patient follows ${t.program}`).toBeNull()
    ids.push(patient.trialIdentifier)
  }
  return ids
}

/** Sets each of `ids` to `status` from the Signals list of `app`. */
async function setAll(app: Practitioner, ids: string[], status: ReviewStatus): Promise<void> {
  for (const id of ids) await setFromList(app, id, status)
}

/** The messages received at `email` since `from` (a count of messages already received). */
async function since(fixed: Fixed, email: string, from: number): Promise<SentMessage[]> {
  return (await fixed.outbox.to(email)).slice(from)
}

/** A message's text: subject and body, markup removed, whitespace collapsed. */
function textOf(m: SentMessage): string {
  return `${m.subject ?? ''} ${m.body}`.replace(/<[^>]+>/g, ' ').replace(/&nbsp;/g, ' ').replace(/\s+/g, ' ').trim()
}

/** The part of `text` from the name `trial` up to the next of `others` (or its end), or null when it does not name `trial`. */
function blockOf(text: string, trial: string, others: string[]): string | null {
  const lower = text.toLowerCase()
  const start = lower.indexOf(trial.toLowerCase())
  if (start < 0) return null
  const ends = others.map((o) => lower.indexOf(o.toLowerCase(), start + trial.length)).filter((i) => i > start)
  return text.slice(start, ends.length ? Math.min(...ends) : undefined)
}

/** The count a block gives for `label` ("to review", "under follow-up"): a number written beside it ("5 to review", "To review: 5", "zero"), or null. */
function countIn(block: string | null, label: string): number | null {
  if (!block) return null
  const l = label.replace(/-/g, '[- ]?')
  const m = block.match(new RegExp(`\\b(\\d+|zero)\\s+(?:patients?\\s+)?${l}`, 'i')) ?? block.match(new RegExp(`${l}\\W{0,3}(\\d+|zero)\\b`, 'i'))
  if (!m) return null
  return m[1].toLowerCase() === 'zero' ? 0 : Number(m[1])
}

const counts = (m: SentMessage, trial: string, others: string[]) => {
  const block = blockOf(textOf(m), trial, others)
  return { block: block !== null, toReview: countIn(block, 'to review'), following: countIn(block, 'under follow-up') }
}

test('T126 AC1 A practitioner of two clinical trials receives one e-mail', async ({ dsl, fixed }) => {
  test.setTimeout(900_000)
  await fixed.clock.set(parisAt(TUESDAY, '06:00'))
  const s = await summaryTeam(dsl, fixed, 2)
  const [a, b] = s.trials
  const app = s.team.app
  const aIds = await patientsOf(app, s.organization, a, 8)
  const bIds = await patientsOf(app, s.organization, b, 2)
  await setAll(app, aIds.slice(0, 5), 'NEED_REVIEW')
  await setAll(app, aIds.slice(5), 'FOLLOWING')
  await setAll(app, bIds, 'NEED_REVIEW')
  const before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(TUESDAY, '07:59'))
  expect(await since(fixed, s.team.email, before), 'nothing is sent before 8:00').toEqual([])
  await fixed.clock.set(parisAt(TUESDAY, '08:00'))
  const sent = await since(fixed, s.team.email, before)
  expect(sent, `at 8:00 on Tuesday I receive one e-mail, read ${JSON.stringify(sent.map((m) => m.subject))}`).toHaveLength(1)
  expect(holds(sent[0].subject, 'Your summary for'), `its subject names my summary for the day, read "${sent[0].subject}"`).toBe(true)
  expect(holds(textOf(sent[0]), s.team.firstName), 'it greets me by first name').toBe(true)
  expect(counts(sent[0], a.trial, [b.trial]), 'the block of Clinical Trial A reads 5 to review and 3 under follow-up').toEqual({ block: true, toReview: 5, following: 3 })
  expect(counts(sent[0], b.trial, [a.trial]), 'the block of Clinical Trial B reads 2 to review and 0 under follow-up, the zero written out').toEqual({ block: true, toReview: 2, following: 0 })
})

test('T126 AC2 Sent even when there is nothing to count', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  await fixed.clock.set(parisAt(TUESDAY, '06:00'))
  const s = await summaryTeam(dsl, fixed, 1)
  await patientsOf(s.team.app, s.organization, s.trials[0], 1)
  const before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(TUESDAY, '08:00'))
  const sent = await since(fixed, s.team.email, before)
  expect(sent, 'the summary is still sent').toHaveLength(1)
  expect(counts(sent[0], s.trials[0].trial, []), 'reading zero to review and zero under follow-up').toEqual({ block: true, toReview: 0, following: 0 })
})

test('T126 AC3 Up-to-date patients are not counted', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  await fixed.clock.set(parisAt(TUESDAY, '06:00'))
  const s = await summaryTeam(dsl, fixed, 1)
  const ids = await patientsOf(s.team.app, s.organization, s.trials[0], 4)
  // two never set, two set to UP_TO_DATE after FOLLOWING
  await setAll(s.team.app, ids.slice(2), 'FOLLOWING')
  await setAll(s.team.app, ids.slice(2), 'UP_TO_DATE')
  const before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(TUESDAY, '08:00'))
  const sent = await since(fixed, s.team.email, before)
  expect(sent, 'the summary is sent').toHaveLength(1)
  expect(counts(sent[0], s.trials[0].trial, []), 'the four UP_TO_DATE patients are not counted').toEqual({ block: true, toReview: 0, following: 0 })
})

test("T126 AC4 Not sent at the weekend, Monday shows Monday's state", async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  await fixed.clock.set(parisAt(SATURDAY, '06:00'))
  const s = await summaryTeam(dsl, fixed, 1)
  const ids = await patientsOf(s.team.app, s.organization, s.trials[0], 3)
  const before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(SATURDAY, '07:00'))
  await setFromList(s.team.app, ids[0], 'NEED_REVIEW')
  await fixed.clock.set(parisAt(SATURDAY, '08:00'))
  await fixed.clock.set(parisAt(plusDays(SATURDAY, 1), '07:00'))
  await setFromList(await practitionerOnNewDevice(dsl, s.team.email), ids[1], 'NEED_REVIEW')
  await fixed.clock.set(parisAt(plusDays(SATURDAY, 1), '08:00'))
  await fixed.clock.set(parisAt(plusDays(SATURDAY, 1), '20:00'))
  expect(await since(fixed, s.team.email, before), 'no summary is sent on Saturday nor Sunday').toEqual([])
  await fixed.clock.set(parisAt(MONDAY, '08:00'))
  const sent = await since(fixed, s.team.email, before)
  expect(sent, 'the summary is sent on Monday at 8:00').toHaveLength(1)
  expect(counts(sent[0], s.trials[0].trial, []).toReview, "it counts the patients NEED_REVIEW on Monday morning, the weekend's included").toBe(2)
})

test('T126 AC5 No patient data in the e-mail', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  // the patient's answer raises a SEVERE signal on "Nausea": the platform sets them to NEED_REVIEW (T123)
  await fixed.clock.set(parisAt(TUESDAY, '06:00'))
  const g = await signalTeam(dsl, fixed, [0])
  await editPractitioner(dsl, g.team.email, { favoriteLanguage: ENGLISH })
  const p = await signalPatient(dsl, fixed, g, TUESDAY)
  await answerAt(dsl, fixed, p, g.module, parisAt(TUESDAY, '10:05'), 'Often', 'Never')
  await reviewWhen(g.team.app, p.id, (r) => r.review?.status === 'NEED_REVIEW', 'precondition: the patient is NEED_REVIEW')
  const before = (await fixed.outbox.to(g.team.email)).length
  await fixed.clock.set(parisAt(plusDays(TUESDAY, 1), '08:00'))
  const sent = await since(fixed, g.team.email, before)
  expect(sent, 'the summary is sent').toHaveLength(1)
  const text = textOf(sent[0])
  expect(holds(text, g.team.firstName) && holds(text, g.trial), 'it carries my first name and the clinical trial name').toBe(true)
  expect(counts(sent[0], g.trial, []).toReview, 'and the counts').toBe(1)
  const identity = p.patient.identity
  const leaked = [identity.birthName!, identity.birthFirstName!, p.id, 'Nausea', 'severe', 'moderate', 'extreme'].filter((v) => holds(text, v))
  expect(leaked, `it carries no patient name, identifier, symptom or grade, read "${text}"`).toEqual([])
})

test('T126 AC6 What the e-mail states', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  await fixed.clock.set(parisAt(TUESDAY, '06:00'))
  const s = await summaryTeam(dsl, fixed, 1)
  await patientsOf(s.team.app, s.organization, s.trials[0], 1)
  const before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(TUESDAY, '08:00'))
  const [sent] = await since(fixed, s.team.email, before)
  const text = textOf(sent)
  expect(/emergenc/i.test(text), `it states that the platform is not an emergency service, read "${text}"`).toBe(true)
  expect(/(patient|personal|health)\W+(data|information)/i.test(text), `it states that it carries no patient data, read "${text}"`).toBe(true)
  // not observable: the platform brand against an internal project name - no ticket names either
})

test('T126 AC7 A practitioner with no monitored clinical trial receives nothing', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  await fixed.clock.set(parisAt(TUESDAY, '06:00'))
  const s = await summaryTeam(dsl, fixed, 1)
  await patientsOf(s.team.app, s.organization, s.trials[0], 1, false)
  const before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(TUESDAY, '08:00'))
  await fixed.clock.set(parisAt(TUESDAY, '12:00'))
  expect(await since(fixed, s.team.email, before), 'Clinical Trial B has no monitored patient: I receive no summary').toEqual([])
})

test('T126 AC8 A clinical trial with no monitored patient, or an inactive deployment, has no block', async ({ dsl, fixed }) => {
  test.setTimeout(900_000)
  await fixed.clock.set(parisAt(TUESDAY, '06:00'))
  // Clinical Trial C is deployed and given a monitored patient first; suspending then reactivating the organization leaves its deployment
  // SUSPENDED (T026, T010), the structure reactivated (T009); Clinical Trials A and B are deployed ACTIVE afterwards
  const s = await summaryTeam(dsl, fixed, 1)
  const c = s.trials[0]
  await patientsOf(s.team.app, s.organization, c, 1)
  await suspendOrganization(dsl, s.organization)
  await dsl.backOffice.openOrganization(s.organization)
  await dsl.backOffice.triggerOrganizationLifecycle('reactivate')
  expect(await dsl.backOffice.confirm(), 'the organization is reactivated').toBeNull()
  await dsl.backOffice.changeStructureLifecycle(s.organization, s.team.structures[0], 'reactivate')
  const trials: SummaryTrial[] = []
  for (let i = 0; i < 2; i += 1) {
    const template = engineTemplate('Summary follow-up', [{ offset: 0, requests: [engineRequest(await programModule(dsl), { close: closeAfter(1) })] }])
    const t = { trial: await monitoringTrial(dsl, [template]), program: template.name }
    await deployedTrial(dsl, s.organization, t.trial, true)
    await affiliateToTrials(dsl, s.team.email, [{ trial: t.trial, organization: s.organization, roles: ['Telemonitoring operator'] }])
    trials.push(t)
  }
  const [a, b] = trials
  await patientsOf(await practitionerOnNewDevice(dsl, s.team.email), s.organization, a, 1)
  const before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(TUESDAY, '08:00'))
  const sent = await since(fixed, s.team.email, before)
  expect(sent, 'the summary is sent').toHaveLength(1)
  const all = [a.trial, b.trial, c.trial]
  expect(
    all.map((t) => holds(textOf(sent[0]), t)),
    `my e-mail has a block for Clinical Trial A only, read "${textOf(sent[0])}"`,
  ).toEqual([true, false, false])
})

test('T126 AC9 A dissociated practitioner stops receiving the clinical trial', async ({ dsl, fixed }) => {
  test.setTimeout(900_000)
  await fixed.clock.set(parisAt(MONDAY, '06:00'))
  const s = await summaryTeam(dsl, fixed, 2)
  const [a, b] = s.trials
  await patientsOf(s.team.app, s.organization, a, 1)
  await patientsOf(s.team.app, s.organization, b, 1)
  let before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(MONDAY, '08:00'))
  const first = await since(fixed, s.team.email, before)
  expect(first.length === 1 && holds(textOf(first[0]), a.trial), 'precondition: on Monday my summary has a block for Clinical Trial A').toBe(true)
  await fixed.clock.set(parisAt(MONDAY, '12:00'))
  await dissociateTrial(dsl, s.team.email, s.organization, a.trial)
  before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(TUESDAY, '08:00'))
  const next = await since(fixed, s.team.email, before)
  expect(next.filter((m) => holds(textOf(m), a.trial)), `the next morning I receive no block for Clinical Trial A, read ${JSON.stringify(next.map(textOf))}`).toEqual([])
})

test('T126 AC10 A suspended practitioner receives nothing', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  await fixed.clock.set(parisAt(TUESDAY, '06:00'))
  const s = await summaryTeam(dsl, fixed, 1)
  await patientsOf(s.team.app, s.organization, s.trials[0], 1)
  await dsl.backOffice.changePractitionerLifecycle(s.team.email, 'suspend')
  const before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(TUESDAY, '08:00'))
  await fixed.clock.set(parisAt(TUESDAY, '12:00'))
  expect(await since(fixed, s.team.email, before), 'I receive no summary').toEqual([])
})

test('T126 AC11 A practitioner of two organizations in two time zones', async ({ dsl, fixed }) => {
  test.setTimeout(900_000)
  // the set-up runs on Sunday, so that no morning of either organization is due before the Monday tested
  await fixed.clock.set(parisAt(plusDays(MONDAY, -1), '06:00'))
  const paris = await organizationIn(dsl, 'Europe/Paris')
  const losAngeles = await organizationIn(dsl, 'America/Los_Angeles')
  const s = await summaryTeam(dsl, fixed, 1, { organization: paris })
  const [t] = s.trials
  await patientsOf(s.team.app, paris, t, 1)
  // in Organization B, I am affiliated to the trial's deployment; a program team of its own enrols its monitored patient
  const other = await programTeam(dsl, fixed, t.trial, { organization: losAngeles, on: dsl.device(alias('other team')).practitioner })
  await affiliateToTrials(dsl, s.team.email, [{ trial: t.trial, organization: losAngeles, roles: ['Telemonitoring operator'] }])
  await patientsOf(other.app, losAngeles, t, 1)
  const before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(MONDAY, '08:00'))
  expect(await since(fixed, s.team.email, before), 'at 8:00 Europe/Paris, I receive the summary of Organization A').toHaveLength(1)
  await fixed.clock.set(zonedInstant(MONDAY, '07:59', 'America/Los_Angeles'))
  expect(await since(fixed, s.team.email, before), 'nothing more before 8:00 America/Los_Angeles').toHaveLength(1)
  await fixed.clock.set(zonedInstant(MONDAY, '08:00', 'America/Los_Angeles'))
  expect(await since(fixed, s.team.email, before), 'at 8:00 America/Los_Angeles, I receive the summary of Organization B').toHaveLength(2)
})

test('T126 AC12 Never two summaries the same day', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  await fixed.clock.set(parisAt(TUESDAY, '06:00'))
  const s = await summaryTeam(dsl, fixed, 1)
  await patientsOf(s.team.app, s.organization, s.trials[0], 1)
  const before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(TUESDAY, '08:00'))
  expect(await since(fixed, s.team.email, before), 'precondition: the summary was sent this morning').toHaveLength(1)
  for (const time of ['08:00', '08:30', '13:00', '23:30']) await fixed.clock.set(parisAt(TUESDAY, time))
  expect(await since(fixed, s.team.email, before), 'the run started again the same day sends no second summary').toHaveLength(1)
})

test('T126 AC13 A missed run sends late, the same day', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  await fixed.clock.set(parisAt(TUESDAY, '06:00'))
  const s = await summaryTeam(dsl, fixed, 1)
  const [id] = await patientsOf(s.team.app, s.organization, s.trials[0], 1)
  await setFromList(s.team.app, id, 'FOLLOWING')
  const before = (await fixed.outbox.to(s.team.email)).length
  // no run happens at 8:00: the clock goes from 06:00 to 11:00 at once
  await fixed.clock.set(parisAt(TUESDAY, '11:00'))
  const sent = await since(fixed, s.team.email, before)
  expect(sent, 'I receive the summary that day, as soon as the run resumes').toHaveLength(1)
  expect(counts(sent[0], s.trials[0].trial, []), 'with the counts as they stand when it is sent').toEqual({ block: true, toReview: 0, following: 1 })
})

test('T126 AC14 The e-mail follows my language', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  await fixed.clock.set(parisAt(TUESDAY, '06:00'))
  const s = await summaryTeam(dsl, fixed, 1)
  await patientsOf(s.team.app, s.organization, s.trials[0], 1)
  const before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(TUESDAY, '08:00'))
  const [sent] = await since(fixed, s.team.email, before)
  expect(holds(sent?.subject, 'Your summary for') && holds(textOf(sent), 'to review') && holds(textOf(sent), 'under follow-up'), `my language is English: I receive it in English, read "${sent ? textOf(sent) : ''}"`).toBe(true)
})

// not observable: T126 AC15 (Every send is traced) - no screen or developer operation reads the trace of a send
// not observable: T126 AC16 (A failed send is traced as failed) - a failing send cannot be provoked from outside the product, and the trace
// is not read

test('T126 AC17 Open the Signals list from the e-mail', async ({ dsl, fixed }) => {
  test.setTimeout(600_000)
  await fixed.clock.set(parisAt(TUESDAY, '06:00'))
  const s = await summaryTeam(dsl, fixed, 1)
  await patientsOf(s.team.app, s.organization, s.trials[0], 1)
  const before = (await fixed.outbox.to(s.team.email)).length
  await fixed.clock.set(parisAt(TUESDAY, '08:00'))
  const [sent] = await since(fixed, s.team.email, before)
  const link = fixed.outbox.linkIn(sent)
  expect(link, 'the summary carries the "Open Signals" link').toBeTruthy()
  const signedOut = dsl.device(alias('signed out')).practitioner
  await signedOut.followLink(link!)
  expect((await signedOut.screen()).screen, 'not signed in, I am asked to sign in').toBe('sign-in')
  expect(await signedOut.signInHere(s.team.email, PASSWORD), 'I sign in').toBeNull()
  expect(await signedOut.signalsListShown(), 'then I land on the Signals list').toBe(true)
  const signedIn = await practitionerOnNewDevice(dsl, s.team.email)
  await signedIn.followLink(link!)
  expect(await signedIn.signalsListShown(), 'signed in, I land on the Signals list directly').toBe(true)
})
