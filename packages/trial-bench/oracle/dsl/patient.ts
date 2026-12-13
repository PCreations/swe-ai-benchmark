import type { Refusal } from './common'

/** The screens of the patient web app, as recognised by what they show. */
export type PatientScreenKind =
  /** The patient sign-in page (e-mail address and password), whoever serves it (the identity provider's page included). */
  | 'sign-in'
  /** The page saying an invitation link can no longer be used (already used, or matching no invitation). */
  | 'link no longer valid'
  /** The password step of the first session (a "Password" field and its confirmation), reached after following the invitation link. */
  | 'set password'
  /** The terms of service and privacy policy consent screen. */
  | 'consent gate'
  /** The "forgot password" request page (an e-mail address to type). */
  | 'forgot password'
  /** The confirmation shown after a password reset request. */
  | 'reset requested'
  /** The page setting a new password from a reset link (password and confirmation). */
  | 'reset password'
  /** The patient's space proper, past the password step and the consent gate (from T092 the Journal), whatever it shows. */
  | 'space'
  | 'other'

/** What the patient currently sees. */
export interface PatientScreen {
  screen: PatientScreenKind
  /** Main message or explanation shown on the screen, verbatim, or null. */
  message: string | null
  /** Labels of the actions and links offered on the screen, verbatim. */
  actions: string[]
}

/** The patient consent screen as shown. */
export interface PatientConsentGate {
  /** Names of the documents it presents, verbatim, in order. */
  documents: string[]
  /** Whether the explicit acceptance control currently reads as given (e.g. its checkbox ticked). */
  acceptanceGiven: boolean
  /** Label of the action that completes activation, verbatim. */
  completeLabel: string
  /** Whether that action can be triggered. */
  completeEnabled: boolean
}

/** One document entry of the consent state, as the API returns it. */
export interface ConsentDocumentEntry {
  /** The name or key the entry carries, verbatim (e.g. "TERMS_OF_SERVICE" or "Terms of service"). */
  name: string
  /** The link it carries ('' when none). */
  link: string
}

/** The terms of service and privacy policy consent as the API returns it with the patient profile. */
export interface PatientConsentState {
  /** The consent type, verbatim (e.g. "TERMS_AND_PRIVACY"). */
  type: string
  /** The status, verbatim (e.g. "PENDING", "ACCEPTED"). */
  status: string
  /** The document entries, in the order returned. */
  documents: ConsentDocumentEntry[]
}

/** Patient-app verbs about activation, password, consent, sign-in, reset and sign-out (T053-T060). */
export interface PatientAccess {
  /** What the patient currently sees. */
  screen(): Promise<PatientScreen>
  /** Opens, in this browser, a link received by e-mail or SMS (an invitation or a reset link), and waits until the page it leads to has settled. */
  followLink(link: string): Promise<void>
  /**
   * On the page saying a link can no longer be used, goes on the way the page offers: follows its action or link (the one leading on, when
   * it offers several, never a browser back navigation), or, when the page moves on by itself, waits until it has.
   */
  goOnFromLinkPage(): Promise<void>
  /** Opens the patient app at its home address in this browser, as a patient typing its address, and waits until the page has settled (whatever it shows: sign-in, a step, a gate or the space). */
  openApp(): Promise<void>
  /**
   * On the open password step of the first session, types `password` and `confirmation` and submits (also when the submit is disabled).
   * Returns what the step then says about why the password is refused (an error, or the unmet rules of a checklist, verbatim, joined),
   * or null when it was accepted and the step was left.
   */
  setPassword(password: string, confirmation: string): Promise<Refusal>
  /**
   * From the step or gate currently shown (password step, consent screen), tries every way to reach the space other than completing
   * that step: the app's own navigation and links, dismiss or close controls, and opening the space's addresses directly in this browser.
   * Leaves the browser wherever the app then puts it.
   */
  tryToGetPast(): Promise<void>
  /** Reads the consent screen, or null when it is not shown. */
  consentGate(): Promise<PatientConsentGate | null>
  /**
   * On the consent screen, opens `document` the way the screen offers, reads it, and comes back to the consent screen the way the app
   * offers (closing the document view or its window, never a browser back navigation). Returns the document's title and its whole text.
   */
  readConsentDocument(document: 'terms of service' | 'privacy policy'): Promise<{ title: string; text: string }>
  /** On the consent screen, gives the explicit acceptance (ticks its acceptance control) without completing activation. */
  giveConsent(): Promise<void>
  /** On the consent screen, triggers the action that completes activation, also when it is disabled; waits until the page has settled. */
  completeActivation(): Promise<void>
  /** On the consent screen, gives the explicit acceptance and completes activation. */
  acceptConsent(): Promise<void>
  /**
   * Opens the patient app in this browser (which holds no open session), reaches its sign-in page and signs in with these credentials.
   * Returns the error shown, verbatim, or null when authenticated, whatever screen follows (password step, consent screen or the space).
   */
  signIn(email: string, password: string): Promise<Refusal>
  /** From the sign-in page, takes the "Forgot password" action, submits `email` and returns the confirmation text shown, verbatim. */
  requestPasswordReset(email: string): Promise<string>
  /**
   * On the open reset page, types `password` and `confirmation` and submits (also when the submit is disabled). Returns what the page
   * then says about why it is refused (verbatim, joined), or null when the new password was set.
   */
  setNewPassword(password: string, confirmation: string): Promise<Refusal>
  /** Signs out through the app's own sign-out, answering any confirmation it asks by confirming; waits until the page has settled. */
  signOut(): Promise<void>
  /** Performs a meaningful interaction sending authenticated requests to the API (moving to another screen of the app and back, or reloading the step or gate shown). When the session has ended, the app then shows the sign-in page. */
  useApp(): Promise<void>
  /** Copies the credentials this browser currently holds for its patient session (session tokens), as an opaque value. */
  retainSessionCredentials(): Promise<string>
  /** Calls the API with the access token of retained credentials; true when accepted, false when rejected as unauthenticated. */
  apiAcceptsCredentials(credentials: string): Promise<boolean>
  /** Whether this browser (cookies, local and session storage of the patient app) still holds any token value of the retained credentials. */
  browserHoldsCredentials(credentials: string): Promise<boolean>
  /**
   * Reads, bypassing the screens, with this browser's patient session, the patient profile the patient app reads, asking for `language`
   * (e.g. "en-GB", "fr-FR", sent as the request's language), and returns its terms of service and privacy policy consent, or null when the
   * profile carries none.
   */
  requestConsentState(language: string): Promise<PatientConsentState | null>
  /**
   * Calls, bypassing the screens, with this browser's patient session, the consent acceptance operation with the TERMS_AND_PRIVACY type.
   * `moment` adds a moment of acceptance to the call; `withPatientIdentifier` adds the identifier of the session's own patient (each under
   * the name the API uses for it where it exposes it, otherwise `acceptedAt` and `patientId`). Returns the rejection error (null when the
   * call succeeded) and the consent state the call returned (null when it returned none or was rejected).
   */
  requestConsentAcceptance(extra?: { moment?: string; withPatientIdentifier?: boolean }): Promise<{ error: string | null; consent: PatientConsentState | null }>
}
