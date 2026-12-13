import { test, expect, judgedFrom } from '../fixed'
import type { Dsl } from '../dsl'
import type { Fixed } from '../fixed'
import { enrol, enroller, fold, openTrial, wholePatient } from './given'

async function notInvited(dsl: Dsl, fixed: Fixed) {
  const p = await enroller(dsl, fixed)
  const trial = await openTrial(dsl, p.organizations, 'AURORA-2')
  await p.app.useApp()
  const patient = await enrol(p.app, wholePatient(trial))
  await p.app.openPatient(patient.trialIdentifier)
  return { app: p.app, patient }
}

test('T049 AC1 A patient nobody has invited', async ({ dsl, fixed }) => {
  const { app } = await notInvited(dsl, fixed)
  fixed.text.same(await app.accountStatus(), 'Not invited')
  const opened = await app.openAccountStatus()
  expect(opened.text, `the opened status speaks of the invitation: ${opened.text}`).toMatch(/invit/i)
  expect(opened.actions.map(fold)).toEqual([fold('Invite the patient')])
})

test('T049 AC2 The action leads to the step the invitation is conducted in', async ({ dsl, fixed }) => {
  judgedFrom('T050')
  const { app } = await notInvited(dsl, fixed)
  await app.triggerAccountStatusAction()
  expect(await app.invitationStep(), 'the invitation step is shown at once').not.toBeNull()
})

test('T049 AC3 The action is offered whatever the invitation criteria say', async ({ dsl, fixed }) => {
  const { app } = await notInvited(dsl, fixed)
  expect((await app.openAccountStatus()).actions.map(fold), 'no e-mail address nor phone number is recorded, the action is offered all the same').toEqual([fold('Invite the patient')])
})

test('T049 AC3 The action is offered whatever the invitation criteria say (the step asks for the missing fields)', async ({ dsl, fixed }) => {
  judgedFrom('T050')
  const { app } = await notInvited(dsl, fixed)
  await app.triggerAccountStatusAction()
  const step = await app.invitationStep()
  expect(step).not.toBeNull()
  for (const criterion of ['e-mail address', 'phone number'] as const) {
    const asked = step!.criteria.find((c) => c.criterion === criterion)
    expect(asked, `${criterion} is asked for`).toBeDefined()
    expect(asked!.value).toBe('')
    expect(asked!.editable).toBe(true)
  }
})

test('T049 AC4 The status is the only entry point', async ({ dsl, fixed }) => {
  const { app } = await notInvited(dsl, fixed)
  const record = (await app.patientRecord())!
  expect(record.actions.filter((a) => /invit/i.test(a)), `actions beside the status: ${JSON.stringify(record.actions)}`).toEqual([])
  await app.openPatientInformation()
  expect((await app.patientRecord())!.actions.filter((a) => /invit/i.test(a))).toEqual([])
})
