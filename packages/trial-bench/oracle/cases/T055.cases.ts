import { test, expect } from '../fixed'
import type { PatientConsentState } from '../dsl'
import { activatedPatient } from './given'

const TYPE = 'TERMS_AND_PRIVACY'

function documentsOf(consent: PatientConsentState | null) {
  const documents = consent?.documents ?? []
  return {
    terms: documents.filter((d) => /terms/i.test(d.name)),
    privacy: documents.filter((d) => /privacy/i.test(d.name)),
  }
}

test('T055 AC1 A pending record exists from profile creation', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed)
  const consent = await jane.app.requestConsentState('en-GB')
  expect(consent, 'the profile carries the consent').not.toBeNull()
  expect(consent!.type).toBe(TYPE)
  expect(consent!.status).toBe('PENDING')
  expect((await jane.app.requestConsentState('en-GB'))?.status, 'read again: still PENDING').toBe('PENDING')
  // not observable: the records themselves (one pending record, none stacked on a second read) - the consent history is exposed to no client
  // not observable: a patient added before this ticket was delivered - such data cannot be built once the ticket is delivered
})

test('T055 AC2 Consent state and documents are exposed on the profile', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed)
  for (const language of ['en-GB', 'fr-FR']) {
    const consent = await jane.app.requestConsentState(language)
    expect(consent?.type, language).toBe(TYPE)
    expect(consent?.status, language).toBe('PENDING')
    const { terms, privacy } = documentsOf(consent)
    expect(terms, `${language}: one terms of service entry in ${JSON.stringify(consent?.documents)}`).toHaveLength(1)
    expect(privacy, `${language}: one privacy policy entry in ${JSON.stringify(consent?.documents)}`).toHaveLength(1)
    expect(terms[0].link, `${language}: the terms of service carry a link`).toBeTruthy()
    expect(privacy[0].link, `${language}: the privacy policy carries a link`).toBeTruthy()
  }
  // not observable: which document text a language's link points to - the ticket names no document per language
})

test('T055 AC3 Acceptance is recorded by the system', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed)
  const accepted = await jane.app.requestConsentAcceptance()
  expect(accepted.error).toBeNull()
  expect((await jane.app.requestConsentState('en-GB'))?.status).toBe('ACCEPTED')
  // not observable: the moment and the patient identifier on the record, and the retained previous records - the history is exposed to no client
})

test('T055 AC4 The client cannot supply the moment or the identifier', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed)
  const withMoment = await jane.app.requestConsentAcceptance({ moment: '2026-01-15T10:00:00Z' })
  expect(withMoment.error, 'a call carrying a moment is rejected').toBeTruthy()
  const withIdentifier = await jane.app.requestConsentAcceptance({ withPatientIdentifier: true })
  expect(withIdentifier.error, 'a call carrying a patient identifier is rejected').toBeTruthy()
  expect((await jane.app.requestConsentState('en-GB'))?.status, 'the rejected calls recorded nothing').toBe('PENDING')
})

test('T055 AC5 Repeating the acceptance is safe', async ({ dsl, fixed }) => {
  const jane = await activatedPatient(dsl, fixed)
  expect((await jane.app.requestConsentAcceptance()).error).toBeNull()
  const again = await jane.app.requestConsentAcceptance()
  expect(again.error, 'the repeated call succeeds').toBeNull()
  expect(again.consent?.status, 'the current state is returned').toBe('ACCEPTED')
  // not observable: that no new record was written - the history is exposed to no client
})
