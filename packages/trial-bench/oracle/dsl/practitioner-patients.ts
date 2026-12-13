import type { BatchLoad, Refusal } from './common'

/** A patient's sex, as offered and shown. */
export type Sex = 'Male' | 'Female' | 'Unknown'

/** Account status of a patient, normalised from what is shown (e.g. "Not invited" reads NOT_INVITED). */
export type PatientAccountStatus = 'NOT_INVITED' | 'INVITATION_PENDING' | 'ACTIVE'

/**
 * Which identity field an entry is, whatever its label. The driver classifies by what the field asks:
 * 'birth name initial' / 'birth first name initial' for a field labelled as the first letter (initial) of the birth name / birth
 * first name, 'birth name' / 'birth first name' for a field asking the name itself; 'month and year of birth' for a mm/yyyy
 * field, 'date of birth' for a full date; 'no NIR' for the "This patient has no NIR" declaration.
 */
export type IdentityFieldKind =
  | 'birth name'
  | 'birth first name'
  | 'date of birth'
  | 'sex'
  | 'usage name'
  | 'used first name'
  | 'birth first names'
  | 'IPP'
  | 'birth place'
  | 'NIR'
  | 'no NIR'
  | 'birth name initial'
  | 'birth first name initial'
  | 'month and year of birth'

/** Identity values to type, by field. Absent: left untouched. '' empties the field (for sex: clears the choice). Dates as typed: dd/mm/yyyy, mm/yyyy. */
export interface PatientIdentityInput {
  birthName?: string
  birthFirstName?: string
  dateOfBirth?: string
  sex?: Sex | ''
  usageName?: string
  usedFirstName?: string
  birthFirstNames?: string
  ipp?: string
  /** A French commune code (e.g. "75056") or a country code for a person born abroad, as the field takes it. */
  birthPlace?: string
  nir?: string
  /** Ticks (true) or unticks (false) "This patient has no NIR". */
  noNir?: boolean
  birthNameInitial?: string
  birthFirstNameInitial?: string
  monthOfBirth?: string
}

/** The enrolment part of a patient being added. */
export interface PatientEnrollmentInput {
  /** Referring organization by name; used only when it has to be chosen (or, for a system request, always). */
  organization?: string
  /** Clinical trial by (catalog) name; used when it has to be chosen or differs from the one resolved. */
  trial?: string
  /** The clinical trial identifier ('' leaves it empty). */
  trialIdentifier: string
  /** The control arm by name; used only when a choice is asked (or, for a system request, sent verbatim even when the trial does not declare it). */
  arm?: string
}

/** A patient to add. */
export interface NewPatient extends PatientEnrollmentInput {
  identity: PatientIdentityInput
}

/** Where the add-patient dialog stands. */
export interface PatientAdditionState {
  /** Whether the dialog is open. */
  open: boolean
  /** The step shown: 1 "Context", 2 "Completion"; null when closed. */
  step: 'Context' | 'Completion' | null
}

/** Step 1 ("Context") of the add-patient dialog as shown. */
export interface PatientContextStep {
  /** Step title, verbatim. */
  title: string
  /** Whether the "Referring organization" choice is shown (false when the organization is set without being asked). */
  organizationAsked: boolean
  /** Organizations the choice offers, in display order; empty when not asked. */
  organizationOptions: string[]
  /** Organization currently chosen in the choice, or null (also null when not asked). */
  organization: string | null
  /** Whether the "Clinical trial" choice is shown. */
  trialAsked: boolean
  /** Trials the choice offers, in display order; empty when the choice is not shown or offers nothing yet. */
  trialOptions: string[]
  /** Trial currently resolved (chosen or pre-selected), or null. */
  trial: string | null
  /** The "Clinical trial identifier" field. */
  identifier: { shown: boolean; value: string; helper: string | null }
  /** The "Control arm" field: shown or not, changeable or read-only, its options (empty when read-only or absent) and its value (null when none). */
  arm: { shown: boolean; editable: boolean; options: string[]; value: string | null }
  /** Labels of every input the step shows, verbatim, in order. */
  fieldLabels: string[]
  /** Whether "Continue" is enabled. */
  canContinue: boolean
  /** What the step says is missing (helper, inline or summary texts about what blocks "Continue"), verbatim; empty when nothing is said. */
  missing: string[]
}

/** An identity field as shown. */
export interface IdentityField {
  kind: IdentityFieldKind
  /** Its label, verbatim. */
  label: string
  /** Whether it shows a required indicator. */
  required: boolean
  /** Its value as shown ('' when empty; the sex label for sex; 'checked' or '' for the no-NIR declaration). */
  value: string
  /** Whether it can be changed (false when disabled or read-only). */
  enabled: boolean
}

/** Step 2 ("Completion") of the add-patient dialog as shown. */
export interface PatientIdentityStep {
  /** Every identity field the step offers, in display order (a field not offered at all is absent). */
  fields: IdentityField[]
  /** Whether "Add the patient" is enabled. */
  canAdd: boolean
  /** What the step says is missing, verbatim; empty when nothing is said. */
  missing: string[]
  /** Field-level and step-level error messages shown, verbatim. */
  errors: string[]
}

/** A row of the patients view, values as shown ("-" for an empty value); a column the view does not show reads null. */
export interface PatientRow {
  birthLastName: string
  birthFirstNames: string
  dateOfBirth: string
  usedLastName: string
  usedFirstName: string
  sex: string
  organization: string | null
  ipp: string | null
  trial: string | null
  trialIdentifier: string | null
  controlArm: string | null
  accountStatus: PatientAccountStatus
  includedOn: string
}

/** A criterion the patients view offers (search field, filter), with the options it offers (empty for a free-text search). */
export interface PatientCriterion {
  label: string
  options: string[]
}

/** The patients view as shown (rows loaded so far). */
export interface PatientsView {
  /** Column names, in order, verbatim. */
  columns: string[]
  /** Rows loaded so far, in display order. */
  rows: PatientRow[]
  /** The count the header states: its text verbatim, the total it states, and the matching number it states when criteria narrow the view (else null); null numbers when no count is shown. */
  count: { text: string; total: number | null; matching: number | null } | null
  /** Empty or unavailable state shown instead of rows (title and explanation, verbatim), or null. */
  emptyState: { title: string; text: string | null } | null
  /** Whether "Add a patient" is offered. */
  addOffered: boolean
  /** Every criterion offered (search, filters), in order; empty when none. */
  criteria: PatientCriterion[]
  /** Text in the search field ('' when empty or absent). */
  query: string
  /** Criteria listed as in force (tags, chips), verbatim; empty when none. */
  activeCriteria: string[]
  paginationControl: boolean
}

/** The patients table read across its width. */
export interface PatientsTableAcross {
  /** Column names reached while scrolling the table from its first to its last column, in order. */
  columnsReached: string[]
  /** Every column name or value shown shortened (cut, ellipsis): its full text, and the text shown on hovering it (null when none). */
  shortened: { full: string; onHover: string | null }[]
}

/** Practitioner-app verbs about adding patients and the patients view (T041-T043, T051). */
export interface PractitionerPatients {
  /** Opens the patients view through the "Patients" entry of the main navigation. */
  openPatientsView(): Promise<void>
  /** Reads the patients view, rows loaded so far. */
  patientsView(): Promise<PatientsView>
  /** Scrolls the patients view to the end of what is loaded once. */
  scrollPatientsView(): Promise<BatchLoad>
  /**
   * Finds the row of the patient whose clinical trial identifier reads exactly `trialIdentifier`: through the search of the view
   * when it offers one (clearing it afterwards), otherwise by scrolling the view (which holds only the patients of the practitioner's
   * own organizations); null when absent. Opens the patients view first.
   */
  findPatientRow(trialIdentifier: string): Promise<PatientRow | null>
  /** Opens the patients view and opens the record of the patient with this clinical trial identifier by clicking its row (found as `findPatientRow`). */
  openPatient(trialIdentifier: string): Promise<void>
  /** Types `query` in the "Search a patient" field and submits it. */
  searchPatients(query: string): Promise<void>
  /** Triggers "Clear search". */
  clearPatientSearch(): Promise<void>
  /** In the browser's current window, scrolls the patients table across from its first to its last column and reads what is reached and what shortened texts show on hover. */
  readPatientsTableAcross(): Promise<PatientsTableAcross>
  /** The whole text visible on the current screen, header and navigation included. */
  pageText(): Promise<string>

  /** Whether the "Add a patient" action is offered on the current screen (the patients view from T043). */
  addPatientOffered(): Promise<boolean>
  /** Triggers "Add a patient" wherever the app offers it (the header of the patients view from T043), opening the dialog on step 1. */
  startAddingPatient(): Promise<void>
  /** Where the add-patient dialog stands. */
  patientAddition(): Promise<PatientAdditionState>
  /** Reads step 1 ("Context") of the open dialog. */
  additionContext(): Promise<PatientContextStep>
  /** Picks `organization` in the "Referring organization" choice. */
  chooseReferringOrganization(organization: string): Promise<void>
  /** Picks `trial` in the "Clinical trial" choice. */
  chooseClinicalTrial(trial: string): Promise<void>
  /** Types `identifier` in "Clinical trial identifier", replacing its content ('' empties it). */
  enterTrialIdentifier(identifier: string): Promise<void>
  /** Picks `arm` in the "Control arm" choice. */
  chooseControlArm(arm: string): Promise<void>
  /** Tries "Continue" (also when it is disabled); returns the message shown about what blocks it, or null when step 2 opened. */
  continuePatientAddition(): Promise<Refusal>
  /** Closes the dialog through its own "Cancel" action. */
  cancelPatientAddition(): Promise<void>
  /** Reads step 2 ("Completion") of the open dialog. */
  additionIdentity(): Promise<PatientIdentityStep>
  /** Types the given values into the identity form currently open (step 2 of the dialog, or the record's Identity section) as a user types, character by character, replacing each field's content. */
  typePatientIdentity(values: PatientIdentityInput): Promise<void>
  /** Pastes `text` at once into the field `kind` of the identity form currently open, replacing its content. */
  pastePatientIdentity(kind: IdentityFieldKind, text: string): Promise<void>
  /** Tries "Add the patient" (also when it is disabled); returns the refusal or validation message shown, or null when the dialog closed on a creation. */
  confirmPatientAddition(): Promise<Refusal>
  /**
   * Runs the whole dialog: starts adding a patient, picks the organization when step 1 asks it, the trial when it is asked and not
   * the one resolved, types the identifier, picks the arm when a choice is asked, continues, types the identity and triggers
   * "Add the patient". Returns the first refusal or validation message met (the dialog left open), or null when the patient was created.
   */
  addPatient(patient: NewPatient): Promise<Refusal>
  /**
   * Sends the system, bypassing the screens, with this browser's practitioner session, a patient creation carrying these values
   * (organization and trial by name, the arm verbatim); returns the rejection error, or null when accepted.
   */
  requestPatientCreation(patient: NewPatient & { organization: string; trial: string }): Promise<Refusal>
  /**
   * Sends the system, bypassing the screens, with this browser's practitioner session, a request enrolling the existing patient whose
   * clinical trial identifier is `patient` under this further enrolment; returns the rejection error, or null when accepted.
   */
  requestPatientEnrollment(patient: string, enrollment: PatientEnrollmentInput & { organization: string; trial: string }): Promise<Refusal>
}
