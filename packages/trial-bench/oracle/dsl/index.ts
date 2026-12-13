import type { BackOffice } from './back-office'
import type { Developer } from './developer'
import type { PatientAccess } from './patient'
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

/** The patient web app, in one browser (device). Its verbs arrive with the patient tickets (T053 onward). */
export interface Patient extends PatientAccess {}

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
}
