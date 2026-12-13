import type { Refusal } from './common'
import type { PractitionerAgenda } from './practitioner-agenda'
import type { PractitionerAgendaEvents } from './practitioner-agenda-events'
import type { PractitionerPatientRecord } from './practitioner-patient-record'
import type { PractitionerPatients } from './practitioner-patients'
import type { PractitionerPatientAccount, PractitionerPatientSearch } from './practitioner-patient-search'
import type { PractitionerPrograms } from './practitioner-programs'
import type { PractitionerMonitoring } from './practitioner-monitoring'
import type { PractitionerEventFollowUp } from './practitioner-event-follow-up'
import type { PractitionerEvaluations } from './practitioner-evaluations'
import type { PractitionerEventDeletion } from './practitioner-event-deletion'
import type { PractitionerSignalsList } from './practitioner-signals-list'
import type { PractitionerSignalsListCriteria } from './practitioner-signals-list-criteria'
import type { PractitionerSignalsListGrades } from './practitioner-signals-list-grades'
import type { PractitionerLinkArrival, PractitionerReviewStatus, PractitionerSignalsListIppSort } from './practitioner-review-status'
import type { PractitionerEvaluationPanel } from './practitioner-evaluation-panel'
import type { PractitionerEvaluationResults } from './practitioner-evaluation-results'
import type { PractitionerNotes } from './practitioner-notes'
import type { PractitionerAgendaEmissions } from './practitioner-agenda-emissions'

/** The screens of the practitioner web app, as recognised by what they show. */
export type PractitionerScreenKind =
  /** The sign-in entry (email and password). */
  | 'sign-in'
  /** The welcome step of the activation pages opened from an invitation link. */
  | 'activation welcome'
  /** The "set password" step (password, confirmation, checklist), from an invitation link. */
  | 'set password'
  /** The page saying an invitation or reset link is no longer valid. */
  | 'link no longer valid'
  /** The "forgot password" request page. */
  | 'forgot password'
  /** The generic confirmation shown after a reset request. */
  | 'reset requested'
  /** The page setting a new password from a reset link. */
  | 'reset password'
  /** The terms of service and privacy policy consent gate. */
  | 'consent gate'
  /** The practitioner app's Patients view. */
  | 'patients view'
  | 'other'

/** What the practitioner currently sees. */
export interface PractitionerScreen {
  screen: PractitionerScreenKind
  /** Main message or explanation shown on the screen, verbatim, or null. */
  message: string | null
  /** Labels of the actions and links offered on the screen, verbatim. */
  actions: string[]
}

/** The place every screen carries that names the active therapeutic area (application header). */
export interface AreaPlace {
  /** Short label of the area the practitioner works in, or null when none is presented. */
  activeArea: string | null
  /** Whether a way to switch area is offered. */
  switchOffered: boolean
  /** Areas the switch offers, active one included, in order; empty when no switch is offered. */
  reachableAreas: string[]
  /** Text shown there when no area is active (e.g. "No active affiliation" and its explanation), verbatim, else null. */
  message: string | null
}

/** The practitioner web app, in one browser (device). */
export interface Practitioner extends PractitionerPatients, PractitionerPatientRecord, PractitionerPatientSearch, PractitionerPatientAccount, PractitionerAgenda, PractitionerAgendaEvents, PractitionerPrograms, PractitionerMonitoring, PractitionerEventFollowUp, PractitionerEvaluations, PractitionerEventDeletion, PractitionerSignalsList, PractitionerSignalsListCriteria, PractitionerSignalsListGrades, PractitionerReviewStatus, PractitionerSignalsListIppSort, PractitionerLinkArrival, PractitionerEvaluationPanel, PractitionerEvaluationResults, PractitionerNotes, PractitionerAgendaEmissions {
  /** What the practitioner currently sees. */
  screen(): Promise<PractitionerScreen>
  /** Opens a link received by e-mail. */
  followLink(link: string): Promise<void>
  /** Leaves the welcome step of the activation pages for the "set password" step. */
  continueActivation(): Promise<void>
  /** Types the password and its confirmation in the open password form (activation or reset). */
  typePassword(password: string, confirmation: string): Promise<void>
  /** Reads the live checklist of the open password form and whether submission is available. */
  passwordForm(): Promise<{ rules: { rule: string; met: boolean }[]; canSubmit: boolean }>
  /** Submits the open activation password form; returns the refusal message, or null when accepted. */
  submitPassword(): Promise<Refusal>
  /** Follows an invitation link, passes the welcome step, sets and confirms `password` and submits; returns the refusal message or the invalid-link message, or null when the password was set. */
  activateAccount(link: string, password: string): Promise<Refusal>
  /** Opens the sign-in entry in this browser (which holds no open session) and signs in with these credentials; returns the refusal message shown, or null when authenticated, whatever screen follows (consent gate or the app). */
  signIn(email: string, password: string): Promise<Refusal>
  /** From the sign-in entry, takes the "forgot password" path, submits `email` and returns the confirmation text shown. */
  requestPasswordReset(email: string): Promise<string>
  /** On the open reset page, types and confirms `password`, picks whether to sign out the other devices, and submits; returns the refusal message, or null when accepted. */
  setNewPassword(password: string, options: { signOutOtherDevices: boolean }): Promise<Refusal>
  /** Performs a meaningful interaction, sending authenticated requests to the API: navigates to another screen of the app and back, or, when a gate (consent) holds the app, reloads that gate. When the session has ended, the app then shows the sign-in entry. */
  useApp(): Promise<void>
  /** Triggers log-out from the app shell (avatar); returns whether a confirmation was asked. */
  startLogOut(): Promise<boolean>
  /** Confirms the pending log-out. */
  confirmLogOut(): Promise<void>
  /** Cancels the pending log-out. */
  cancelLogOut(): Promise<void>
  /** Signs out (log-out confirmed) when signed in; does nothing otherwise. */
  signOut(): Promise<void>
  /** Reads the consent gate, or null when it is not shown: the names of the documents it presents, verbatim, in order, and whether an acceptance action is offered. */
  consentGate(): Promise<{ documents: string[]; acceptOffered: boolean } | null>
  /** Tries every way past the consent gate other than accepting (dismiss controls, navigating to app screens). */
  tryToGetPastConsentGate(): Promise<void>
  /** Follows the gate's link to read a document; returns whether it opened in a separate browser window and that window's title. */
  readConsentDocument(document: 'terms of service' | 'privacy policy'): Promise<{ openedInSeparateWindow: boolean; title: string }>
  /** Accepts the terms of service and privacy policy on the gate. */
  acceptConsent(): Promise<void>
  /** Copies the credentials this browser currently holds for its session (access and refresh tokens), as an opaque value. */
  retainSessionCredentials(): Promise<string>
  /** Calls the API with the access token of retained credentials; true when accepted, false when rejected as unauthenticated. */
  apiAcceptsCredentials(credentials: string): Promise<boolean>
  /** Asks the API to renew the session with the refresh token of retained credentials; true when renewed, false when rejected. */
  refreshAcceptsCredentials(credentials: string): Promise<boolean>
  /** Reads the place naming the therapeutic area. */
  areaPlace(): Promise<AreaPlace>
  /** Moves to the therapeutic area with this short label through the switch. */
  switchArea(area: string): Promise<void>
}
