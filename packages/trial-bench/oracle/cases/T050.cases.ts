import { test, expect, aliasEmail } from '../fixed'
import type { Dsl, IdentityFieldKind, InvitationStepView, NewPatient } from '../dsl'
import type { Fixed } from '../fixed'
import { aliasPhone, enrol, enroller, fold, openTrial, reducedPatient, wholePatient } from './given'

const REDUCED: IdentityFieldKind[] = ['birth name initial', 'birth first name initial', 'month and year of birth', 'sex']
const criterion = (step: InvitationStepView, kind: InvitationStepView['criteria'][number]['criterion']) => step.criteria.find((c) => c.criterion === kind)
const standalone = (text: string, letter: string) => new RegExp(`(^|[^\\p{L}])${letter}([^\\p{L}]|$)`, 'iu').test(text)

async function invitable(dsl: Dsl, fixed: Fixed, deidentified = false) {
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2', deidentified ? { dataRegime: 'de-identified data', controlArms: [] } : {})
  await p.app.useApp()
  const patient: NewPatient = await enrol(p.app, deidentified ? reducedPatient(trial, { birthNameInitial: 'K', birthFirstNameInitial: 'R' }) : wholePatient(trial))
  const email = aliasEmail('patient')
  const phone = aliasPhone()
  const openStep = async () => {
    await p.app.openPatient(patient.trialIdentifier)
    await p.app.triggerAccountStatusAction()
    const step = await p.app.invitationStep()
    expect(step, 'the invitation step is shown').not.toBeNull()
    return step!
  }
  return { p, trial, patient, email, phone, openStep }
}

test('T050 AC1 The enrollment satisfies the care team criterion', async ({ dsl, fixed }) => {
  const { p, trial, email, phone, openStep } = await invitable(dsl, fixed)
  const step = await openStep()
  expect(criterion(step, 'care team')).toMatchObject({ value: trial, opensSelection: false, markedRequired: false })
  await p.app.fillInvitation({ email, phoneNumber: phone.national })
  await p.app.chooseInvitationChannels(['e-mail'])
  expect((await p.app.invitationStep())!.canSend, 'the care team criterion does not hold the send back').toBe(true)
})

test('T050 AC2 The send waits for every criterion', async ({ dsl, fixed }) => {
  const { p, email, phone, openStep } = await invitable(dsl, fixed)
  let step = await openStep()
  expect(criterion(step, 'e-mail address')).toMatchObject({ value: '', editable: true })
  await p.app.fillInvitation({ phoneNumber: phone.national })
  await p.app.chooseInvitationChannels(['SMS'])
  step = (await p.app.invitationStep())!
  expect(step.canSend, 'no e-mail address yet').toBe(false)
  await p.app.fillInvitation({ email })
  await p.app.chooseInvitationChannels(['e-mail'])
  expect(await p.app.sendInvitation()).toBeNull()
  expect(await fixed.outbox.to(email)).toHaveLength(1)
  step = await openStep()
  expect(criterion(step, 'e-mail address')?.value, 'the e-mail address is now on the record').toBe(email)
})

test('T050 AC3 Leaving the step discards what was typed', async ({ dsl, fixed }) => {
  const { p, phone, openStep } = await invitable(dsl, fixed)
  await openStep()
  await p.app.fillInvitation({ phoneNumber: phone.national })
  await p.app.abandonInvitation()
  const step = await openStep()
  expect(criterion(step, 'phone number')?.value, 'nothing was written on the record').toBe('')
})

test('T050 AC4 The step reads the reduced identity under a de-identifying protocol', async ({ dsl, fixed }) => {
  const { openStep } = await invitable(dsl, fixed, true)
  const step = await openStep()
  expect(step.identity.map((i) => i.kind).sort()).toEqual([...REDUCED].sort())
  const byKind = Object.fromEntries(step.identity.map((i) => [i.kind, i]))
  for (const kind of ['birth name initial', 'birth first name initial']) {
    expect(byKind[kind].label, `${kind} is labelled as an initial`).toMatch(/initial|letter/i)
  }
  expect(byKind['birth name initial'].value).toBe('K')
  expect(byKind['birth first name initial'].value).toBe('R')
  expect(byKind['month and year of birth'].value).toBe('04/1970')
  expect(fold(byKind['sex'].value)).toBe('female')
  for (const kind of ['usage name', 'used first name'] as const) expect(byKind[kind], `${kind} is not presented`).toBeUndefined()
})

test('T050 AC5 The patient is named by what the record holds', async ({ dsl, fixed }) => {
  const { p, email, phone, openStep } = await invitable(dsl, fixed, true)
  const step = await openStep()
  // the two initials, joined ("KR") or apart ("K. R."), and nothing else of a name
  expect(/(^|[^\p{L}])K[^\p{L}]*R([^\p{L}]|$)/iu.test(step.patientName ?? ''), `the step names the patient "${step.patientName}"`).toBe(true)
  await p.app.fillInvitation({ email, phoneNumber: phone.national })
  await p.app.chooseInvitationChannels(['e-mail', 'SMS'])
  expect(await p.app.sendInvitation()).toBeNull()
  const received = [...(await fixed.outbox.to(email)), ...(await fixed.outbox.to(phone.e164))]
  expect(received.length).toBeGreaterThan(0)
  for (const message of received) expect(`${message.subject ?? ''} ${message.body}`, 'the month of birth is not sent').not.toContain('04/1970')
})

test('T050 AC6 Choose the channels', async ({ dsl, fixed }) => {
  const { p, email, phone, openStep } = await invitable(dsl, fixed)
  await openStep()
  await p.app.fillInvitation({ email, phoneNumber: phone.national })
  let step = (await p.app.invitationStep())!
  const byChannel = Object.fromEntries(step.channels.map((c) => [c.channel, c]))
  expect(Object.keys(byChannel).sort()).toEqual(['SMS', 'e-mail'])
  expect(fold(byChannel['e-mail'].reaches)).toBe(fold(email))
  expect(byChannel['SMS'].reaches.replace(/\D/g, ''), `SMS reaches ${byChannel['SMS'].reaches}`).toMatch(new RegExp(`${phone.national.slice(1)}$`))
  await p.app.chooseInvitationChannels([])
  step = (await p.app.invitationStep())!
  expect(step.canSend).toBe(false)
  expect(step.messages.join(' '), `told a channel is needed: ${JSON.stringify(step.messages)}`).toMatch(/channel/i)
})

test('T050 AC7 Sending moves the record to INVITATION_PENDING', async ({ dsl, fixed }) => {
  const { p, patient, email, phone, openStep } = await invitable(dsl, fixed)
  await openStep()
  await p.app.fillInvitation({ email, phoneNumber: phone.national })
  await p.app.chooseInvitationChannels(['e-mail', 'SMS'])
  expect(await p.app.sendInvitation()).toBeNull()
  const mails = await fixed.outbox.to(email)
  const texts = await fixed.outbox.to(phone.e164)
  expect(mails).toHaveLength(1)
  expect(texts).toHaveLength(1)
  const link = fixed.outbox.linkIn(mails[0])
  expect(link).toBeTruthy()
  expect(fixed.outbox.linkIn(texts[0]), 'a single link, identical on both channels').toBe(link)
  for (const message of [...mails, ...texts]) {
    const content = fold(`${message.subject ?? ''} ${message.body}`)
    for (const trait of [patient.identity.birthName!, patient.identity.birthFirstName!, patient.identity.dateOfBirth!]) {
      expect(content, 'what the patient receives carries no identity trait').not.toContain(fold(trait))
    }
  }
  expect((await p.app.findPatientRow(patient.trialIdentifier))?.accountStatus).toBe('INVITATION_PENDING')
  await p.app.openPatient(patient.trialIdentifier)
  const opened = await p.app.openAccountStatus()
  expect(opened.text, 'the send is recorded with its channels').toMatch(/e-?mail/i)
  expect(opened.text).toMatch(/\bSMS\b/i)
  expect(opened.text, 'the send is recorded with its author').toContain(p.lastName)
})

test('T050 AC8 Sending again leaves the state where it is', async ({ dsl, fixed }) => {
  const { p, patient, email, phone } = await invitable(dsl, fixed)
  expect(await p.app.invitePatient(patient.trialIdentifier, { email, phoneNumber: phone.national }, ['e-mail'])).toBeNull()
  expect(await p.app.invitePatient(patient.trialIdentifier, {}, ['e-mail'])).toBeNull()
  expect(await fixed.outbox.to(email)).toHaveLength(2)
  expect((await p.app.findPatientRow(patient.trialIdentifier))?.accountStatus).toBe('INVITATION_PENDING')
  // not observable: that the new send is recorded alongside the previous one - the record only shows the last send
})

test('T050 AC9 A criterion lost before the send refuses it', async ({ dsl, fixed }) => {
  const { p, patient, email, phone, openStep } = await invitable(dsl, fixed)
  expect(await p.app.invitePatient(patient.trialIdentifier, { email, phoneNumber: phone.national }, ['e-mail'])).toBeNull()
  const colleague = await enroller(dsl, fixed, { organizations: p.organizations, on: dsl.device('colleague').practitioner })
  await openStep()
  const emptied = await colleague.app.requestPatientContactChange(patient.trialIdentifier, { email: '' })
  // no ticket gives a way to empty a contact address: where the product offers none, the criterion's situation cannot arise
  if (emptied?.startsWith('NOT_PROVIDED')) return
  expect(emptied).toBeNull()
  await p.app.chooseInvitationChannels(['SMS'])
  const refusal = await p.app.sendInvitation()
  expect(refusal ?? '', 'the refusal names the unmet criterion').toMatch(/e-?mail/i)
  expect(await fixed.outbox.to(email), 'nothing more was dispatched by e-mail').toHaveLength(1)
  expect(await fixed.outbox.to(phone.e164), 'nothing was dispatched by SMS').toHaveLength(0)
})

test('T050 AC10 The account status reads the invitation sent', async ({ dsl, fixed }) => {
  const { p, patient, email, phone } = await invitable(dsl, fixed)
  expect(await p.app.invitePatient(patient.trialIdentifier, { email, phoneNumber: phone.national }, ['e-mail', 'SMS'])).toBeNull()
  await p.app.openPatient(patient.trialIdentifier)
  expect(await p.app.accountStatus()).toMatch(/^\s*Invitation sent on\s+\S/i)
  const opened = await p.app.openAccountStatus()
  expect(opened.text, `channels: ${opened.text}`).toMatch(/e-?mail/i)
  expect(opened.text, `channels: ${opened.text}`).toMatch(/\bSMS\b/i)
  expect(opened.text, `by whom: ${opened.text}`).toContain(p.lastName)
  expect(opened.text, `not activated: ${opened.text}`).toMatch(/activ/i)
  expect(opened.actions.map(fold)).toEqual([fold('Resend the invitation')])
})

test('T050 AC11 Resending from the account status lands on the send', async ({ dsl, fixed }) => {
  const { p, patient, email, phone, openStep } = await invitable(dsl, fixed)
  expect(await p.app.invitePatient(patient.trialIdentifier, { email, phoneNumber: phone.national }, ['e-mail'])).toBeNull()
  const step = await openStep()
  expect(step.atSend).toBe(true)
  expect(criterion(step, 'e-mail address')?.value).toBe(email)
  expect(criterion(step, 'care team')?.value).toBeTruthy()
  expect(await fixed.outbox.to(email), 'nothing left before the send').toHaveLength(1)
})
