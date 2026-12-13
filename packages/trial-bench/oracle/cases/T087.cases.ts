import type { Dsl } from '../dsl'
import { test, expect, type Fixed } from '../fixed'
import {
  type EngineControlPoint,
  engineRequest,
  engineTemplate,
  engineTrial,
  fold,
  type FollowingPatient,
  followingPatient,
  messagesBetween,
  parisAt,
  plusDays,
  pose,
  programModule,
  statusOn,
  withoutLinks,
} from './given'

const X = '2027-01-11'
const T0 = parisAt(plusDays(X, -3), '08:00')
const at = (n: number, time: string) => parisAt(plusDays(X, n), time)

interface Notified extends FollowingPatient {
  id: string
  modules: string[]
  program: string
}

/** Clock at T0; Modules of their own; a template of its own with these control points around the infusion; a patient following it, the infusion posed on X. */
async function notified(dsl: Dsl, fixed: Fixed, points: (modules: string[]) => EngineControlPoint[], options: { count?: number; invite?: boolean } = {}): Promise<Notified> {
  await fixed.clock.set(T0)
  const modules: string[] = []
  for (const label of ['Morning check', 'Evening check'].slice(0, options.count ?? 1)) modules.push(await programModule(dsl, label))
  const template = engineTemplate('Notified follow-up', points(modules))
  const trial = await engineTrial(dsl, [template])
  const p = await followingPatient(dsl, fixed, trial, template.name, { invite: options.invite })
  await pose(p.team.app, p.patient.trialIdentifier, X)
  return { ...p, id: p.patient.trialIdentifier, modules, program: template.name }
}

const oneRequest = ([m]: string[]): EngineControlPoint[] => [{ offset: 0, requests: [engineRequest(m)] }]

test('T087 AC1 An opening capture sends an SMS instead of an e-mail', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const g = await notified(dsl, fixed, oneRequest)
  await fixed.clock.set(at(0, '10:05'))
  const sms = await messagesBetween(fixed, g.phone!.e164, at(0, '00:00'), at(0, '10:05'))
  expect(sms.map((m) => m.channel), `they receive one SMS, read ${JSON.stringify(sms)}`).toEqual(['sms'])
  expect(fixed.outbox.linkIn(sms[0]), `it carries a link (to their Journal), read "${sms[0].body}"`).toBeTruthy()
  const mails = await messagesBetween(fixed, g.email!, at(0, '00:00'), at(0, '10:05'))
  expect(mails, 'they receive no e-mail for that capture').toEqual([])
  const body = fold(sms[0].body)
  const named = [g.modules[0], g.program, g.trial, g.team.organizations[0], 'infusion'].filter((word) => body.includes(fold(word)))
  expect(named, `the message names no questionnaire, condition, treatment, program or care team, read "${sms[0].body}"`).toEqual([])
})

test('T087 AC1 An opening capture sends an SMS instead of an e-mail (the capture is SENT)', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const g = await notified(dsl, fixed, oneRequest)
  await fixed.clock.set(at(0, '10:05'))
  expect(await statusOn(dsl, g.id, X), 'sending the SMS made the capture SENT').toBe('SENT')
})

test('T087 AC2 Captures opening at the same instant send a single SMS', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const g = await notified(dsl, fixed, ([a, b]) => [{ offset: 0, requests: [engineRequest(a), engineRequest(b)] }], { count: 2 })
  await fixed.clock.set(at(0, '10:05'))
  expect([await statusOn(dsl, g.id, X, g.modules[0]), await statusOn(dsl, g.id, X, g.modules[1])], 'precondition: both captures opened').toEqual(['SENT', 'SENT'])
  const sms = await messagesBetween(fixed, g.phone!.e164, at(0, '00:00'), at(0, '10:05'))
  // the ticket accepts, for a first iteration, one identical SMS per capture; the target is a single SMS
  const single = sms.length === 1
  const identicalPerCapture = sms.length === 2 && withoutLinks(sms[0].body) === withoutLinks(sms[1].body)
  expect(single || identicalPerCapture, `they receive a single SMS (or one identical SMS per capture), read ${JSON.stringify(sms.map((m) => m.body))}`).toBe(true)
})

test('T087 AC3 A redelivered opening does not send twice', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  const g = await notified(dsl, fixed, oneRequest)
  await fixed.clock.set(at(0, '10:05'))
  expect((await messagesBetween(fixed, g.phone!.e164, at(0, '00:00'), at(0, '10:05'))).length, 'precondition: the SMS of the opening has been sent').toBe(1)
  // the due pass runs again on the same opening: the clock is set to the same instant again, then moved on a few minutes
  await fixed.clock.set(at(0, '10:05'))
  await fixed.clock.advance(5)
  const sms = await messagesBetween(fixed, g.phone!.e164, at(0, '00:00'), at(0, '11:00'))
  expect(sms.length, `no second SMS is sent, read ${JSON.stringify(sms.map((m) => m.sentAt))}`).toBe(1)
})

test('T087 AC4 No phone number, no SMS', async ({ dsl, fixed }) => {
  test.setTimeout(120_000)
  // a patient never invited has no phone number (nor any contact) on record
  const g = await notified(dsl, fixed, oneRequest, { invite: false })
  await fixed.clock.set(at(0, '10:05'))
  expect(await statusOn(dsl, g.id, X), 'the capture stays PENDING').toBe('PENDING')
  await fixed.clock.set(at(2, '08:00'))
  expect(await statusOn(dsl, g.id, X), 'once its window closed and the expiry pass ran, the capture is MISSED').toBe('MISSED')
  // not observable: "no SMS is sent" (the patient has no number the outbox could be read for) and the failure report (internal)
})
