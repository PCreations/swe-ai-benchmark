import { test, expect, alias, aliasEmail, judgedFrom } from '../fixed'
import { catalogTrial, deployedTrial, draftOrganization, newPractitioner } from './given'

test('T030 AC1 See the associated practitioners', async ({ dsl, fixed }) => {
  judgedFrom('T031')
  const bo = dsl.backOffice
  await fixed.clock.set('2026-03-10T12:00:00Z')
  const org = await draftOrganization(dsl)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial)
  const jane = await newPractitioner(dsl, 'Doe', 'Jane')
  const karim = await newPractitioner(dsl, 'Benali', 'Karim')
  await bo.openPractitioner(karim.email, 'General')
  await bo.editPractitionerGeneral({ country: 'France', nationalIdentifier: '12345678901' })
  expect(await bo.savePractitionerGeneral()).toBeNull()
  await bo.associatePractitioners(org, trial, [
    { email: jane.email, roles: ['Prescriber', 'Admin'] },
    { email: karim.email, roles: ['Telemonitoring operator'] },
  ])
  await bo.openTrialMembers(org, trial)
  const view = await bo.trialMembers()
  expect(view.subtitle).toMatch(/\b2\b/)
  const janeRow = view.rows.find((r) => r.email === jane.email)!
  expect(janeRow.fullName).toContain(jane.lastName)
  expect(janeRow.fullName).toContain(jane.firstName)
  expect(janeRow.nationalIdentifier).toBe('')
  expect([...janeRow.roles].sort()).toEqual(['Admin', 'Prescriber'])
  expect(janeRow.affiliationDate).toBe('10/03/2026')
  expect(janeRow.status).toBe('NOT_INVITED')
  const karimRow = view.rows.find((r) => r.email === karim.email)!
  expect(karimRow.nationalIdentifier).toBe('12345678901')
  expect(karimRow.roles).toEqual(['Telemonitoring operator'])
  const labels = (await bo.affiliationRowActions({ view: 'trial members', practitioner: jane.email })).map((a) => a.label)
  expect(labels).toContain('View profile')
})

test('T030 AC1 See the associated practitioners (affiliation actions)', async ({ dsl }) => {
  judgedFrom('T036')
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial)
  const jane = await newPractitioner(dsl, 'Doe', 'Jane')
  await bo.associatePractitioners(org, trial, [{ email: jane.email, roles: ['Prescriber'] }])
  await bo.openTrialMembers(org, trial)
  const labels = (await bo.affiliationRowActions({ view: 'trial members', practitioner: jane.email })).map((a) => a.label)
  expect(labels).toEqual(expect.arrayContaining(['View profile', 'Edit roles', 'Dissociate']))
  expect(labels.some((l) => l === 'Invite' || l === 'Resend')).toBe(true)
})

test('T030 AC2 Ordering and batches', async ({ dsl }) => {
  judgedFrom('T031')
  test.setTimeout(900_000)
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial)
  const token = alias('Member')
  const members: { email: string; lastName: string }[] = []
  for (let i = 26; i >= 1; i--) {
    const lastName = `${token} ${String(i).padStart(2, '0')}`
    const email = aliasEmail('member')
    await bo.openPractitionersList()
    expect(await bo.addPractitioner({ lastName, firstName: 'Ana', loginEmail: email, favoriteLanguage: 'French (France)' })).toBeNull()
    members.push({ email, lastName })
  }
  await bo.associatePractitioners(org, trial, members.map((m) => ({ email: m.email, roles: ['Admin'] })))
  const expected = [...members].sort((a, b) => (a.lastName < b.lastName ? -1 : 1)).map((m) => m.email)
  await bo.openTrialMembers(org, trial)
  const first = await bo.trialMembers()
  expect(first.rows.map((r) => r.email)).toEqual(expected.slice(0, 25))
  expect(first.subtitle).toMatch(/\b26\b/)
  expect(first.paginationControl).toBe(false)
  const load = await bo.scrollTrialMembers()
  expect(load.appended).toBe(1)
  expect(load.loadingIndicatorShown).toBe(true)
  const all = await bo.trialMembers()
  expect(all.rows.map((r) => r.email)).toEqual(expected)
  expect(all.subtitle).toMatch(/\b26\b/)
  expect(all.paginationControl).toBe(false)
})

test('T030 AC3 Open a practitioner', async ({ dsl }) => {
  judgedFrom('T031')
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial)
  const p = await newPractitioner(dsl)
  await bo.associatePractitioners(org, trial, [{ email: p.email, roles: ['Admin'] }])
  await bo.openTrialMembers(org, trial)
  await bo.openAffiliationRow({ view: 'trial members', practitioner: p.email })
  const here = await bo.location()
  expect(here.page).toBe('practitioner')
  expect(here.practitioner).toBe(p.email)
})

test('T030 AC4 Actions on a member', async ({ dsl }) => {
  judgedFrom('T036')
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial)
  const p = await newPractitioner(dsl)
  await bo.associatePractitioners(org, trial, [{ email: p.email, roles: ['Admin'] }])
  await bo.openTrialMembers(org, trial)
  const labels = (await bo.affiliationRowActions({ view: 'trial members', practitioner: p.email })).map((a) => a.label)
  expect(labels[0]).toBe('View profile')
  expect(labels.slice(1)).toEqual(['Invite', 'Edit roles', 'Dissociate'])
})

test('T030 AC5 Empty state', async ({ dsl, fixed }) => {
  const bo = dsl.backOffice
  const org = await draftOrganization(dsl)
  const trial = await catalogTrial(dsl, 'CARDINAL-3')
  await deployedTrial(dsl, org, trial)
  await bo.openTrialMembers(org, trial)
  const view = await bo.trialMembers()
  expect(view.rows).toEqual([])
  fixed.text.same(view.emptyMessage, 'No practitioner associated yet. No practitioner is yet associated with this trial.')
})
