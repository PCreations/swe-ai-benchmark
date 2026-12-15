/**
 * Wiring rule for every verb: the suite runs in a sandbox that reaches the product only over HTTP (its screens and its API).
 * It cannot read or run the product's files (no `dist/`, no source file, no database file): anything the driver needs from
 * them is read while binding and written into the driver. Two exceptions. `app/config/` is reachable and writable while the
 * suite runs (the product reads the same directory), so a developer operation the product documents as an edit of a file
 * under `config/` is performed by editing that file. A developer operation the product provides as a command (a script of its
 * `package.json`) is run through the bench's command channel: POST `${process.env.DEV_COMMAND_URL}/run` with the header
 * `Authorization: Bearer ${process.env.DEV_COMMAND_TOKEN}` and `{ script, args, stdin? }` runs `pnpm run <script> <args>` in the
 * product's own sandbox (its files read-only, the instance's database and `config/` writable), against the instance the
 * scenario drives, and answers `{ code, stdout, stderr }`. */
import type { BackOffice } from './back-office'
import type { Developer } from './developer'
import type { PatientAccess } from './patient'
import type { PatientQuestionnaires } from './patient-questionnaires'
import type { PatientQuestionnaireSession } from './patient-questionnaire-session'
import type { Practitioner } from './practitioner'

export * from './common'
export * from './back-office'
export * from './back-office-organizations'
export * from './back-office-structures'
export * from './back-office-practitioners'
export * from './back-office-affiliations'
export * from './back-office-association'
export * from './back-office-trials'
export * from './practitioner'
export * from './practitioner-patients'
export * from './practitioner-patient-record'
export * from './developer'
export * from './practitioner-patient-search'
export * from './patient'
export * from './developer-library'
export * from './practitioner-agenda'
export * from './practitioner-agenda-events'
export * from './practitioner-programs'
export * from './back-office-trial-programs'
export * from './developer-trial-programs'
export * from './practitioner-monitoring'
export * from './patient-questionnaires'
export * from './patient-questionnaire-session'
export * from './practitioner-event-follow-up'
export * from './developer-scoring'
export * from './developer-signal-rules'
export * from './practitioner-evaluations'
export * from './practitioner-event-deletion'
export * from './developer-signal-catalogue'
export * from './practitioner-signals-list'
export * from './practitioner-signals-list-criteria'
export * from './practitioner-signals-list-grades'
export * from './practitioner-review-status'
export * from './practitioner-evaluation-panel'
export * from './practitioner-evaluation-results'
export * from './practitioner-notes'
export * from './practitioner-agenda-emissions'

/** The patient web app, in one browser (device). Its verbs arrive with the patient tickets (T053 onward). */
export interface Patient extends PatientAccess, PatientQuestionnaires, PatientQuestionnaireSession {}

/** The applications as used from one more browser (another device): its own cookies and session. */
export interface Device {
  practitioner: Practitioner
  patient: Patient
}

/** The whole domain language: one browser for each application by default, plus further devices on demand. */
export interface Dsl {
  backOffice: BackOffice
  /** The practitioner app in the default browser. */
  practitioner: Practitioner
  /** The patient app in the default browser. */
  patient: Patient
  developer: Developer
  /** Another device named `name` (the same name returns the same device within a test). */
  device(name: string): Device
  /**
   * Another device named `name` whose browser is set to `locale` (e.g. "fr-FR", "en-US"): the browser's language and the locale it
   * reports for dates (navigator.language, Accept-Language, Intl). The same name returns the same device within a test.
   */
  localeDevice(name: string, locale: string): Device
}
