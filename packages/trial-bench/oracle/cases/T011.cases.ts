import { test, expect, alias, aliasEmail, judgedFrom } from '../fixed'
import { newPractitioner } from './given'

test('T011 AC1 Default listing', async ({ dsl }) => {
  judgedFrom('T012')
  const bo = dsl.backOffice
  const zimmer = await newPractitioner(dsl, 'Zimmer', 'Paul')
  const abbott = await newPractitioner(dsl, 'Abbott', 'Lea')
  const martin = await newPractitioner(dsl, 'Martin', 'Karim')
  await bo.openPractitionersList()
  const view = await bo.practitionersList()
  expect(view.columns).toEqual(['Full name', 'National identifier', 'Email', 'Status'])
  expect(view.canAdd).toBe(true)
  const rows = await bo.allPractitionerRows()
  const mine = rows.filter((r) => [zimmer.email, abbott.email, martin.email].includes(r.email))
  expect(mine.map((r) => r.email)).toEqual([abbott.email, martin.email, zimmer.email])
  for (const p of [zimmer, abbott, martin]) {
    const row = mine.find((r) => r.email === p.email)!
    expect(row.fullName.indexOf(p.lastName)).toBeGreaterThanOrEqual(0)
    expect(row.fullName.indexOf(p.firstName)).toBeGreaterThan(row.fullName.indexOf(p.lastName))
    expect(row.nationalIdentifier).toBe('')
    expect(row.status).toBe('NOT_INVITED')
  }
})

test('T011 AC2 Open a practitioner', async ({ dsl }) => {
  judgedFrom('T012')
  const bo = dsl.backOffice
  const p = await newPractitioner(dsl)
  await bo.findPractitionerRow(p.email)
  await bo.openPractitionerFromList(p.email)
  const here = await bo.location()
  expect(here.page).toBe('practitioner')
  expect(here.practitioner).toBe(p.email)
})

// not observable: T011 AC3 (Empty state) - it needs a platform with no practitioner, while scenarios share one platform

test('T011 AC4 Load more on scroll', async ({ dsl }) => {
  judgedFrom('T012')
  test.setTimeout(600_000)
  const bo = dsl.backOffice
  const emails: string[] = []
  for (let i = 0; i < 26; i++) {
    const email = aliasEmail('batch.practitioner')
    emails.push(email)
    await bo.openPractitionersList()
    expect(await bo.addPractitioner({ lastName: alias('Batch'), firstName: 'Ana', loginEmail: email, favoriteLanguage: 'French (France)' })).toBeNull()
  }
  await bo.openPractitionersList()
  const first = await bo.practitionersList()
  expect(first.rows).toHaveLength(25)
  expect(first.paginationControl).toBe(false)
  const load = await bo.scrollPractitionersList()
  expect(load.appended).toBeGreaterThan(0)
  expect(load.appended).toBeLessThanOrEqual(25)
  expect(load.loadingIndicatorShown).toBe(true)
  let done = load.allLoaded
  while (!done) done = (await bo.scrollPractitionersList()).allLoaded
  const all = await bo.practitionersList()
  expect(all.paginationControl).toBe(false)
  for (const email of emails) expect(all.rows.map((r) => r.email)).toContain(email)
})
