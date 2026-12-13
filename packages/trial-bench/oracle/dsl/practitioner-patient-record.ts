import type { LeaveChoice, LeaveMeans, LeavePrompt, Refusal } from './common'
import type { IdentityField, PatientIdentityInput } from './practitioner-patients'

/** A labelled value as shown. */
export interface LabelledValue {
  /** The label, verbatim. */
  label: string
  /** The value, verbatim. */
  value: string
}

/** The open patient record: its identity banner and what surrounds it. */
export interface PatientRecordView {
  /** Letters the avatar shows, verbatim. */
  avatarInitials: string
  /** The record's title (the name the patient is shown by), verbatim. */
  title: string
  /** The identity traits of the banner (birth name, birth first name, date of birth, sex...), each with its own label, in display order. */
  identityTraits: LabelledValue[]
  /** The patient's identifiers shown in the banner apart from the identity traits (IPP, clinical trial identifier), each with its label; an identifier not shown is absent. */
  identifiers: LabelledValue[]
  /** Labels of every action offered on the record outside the account status control (banner, page header, information page), verbatim. */
  actions: string[]
}

/** The "Identity" section of the patient's information page as shown (form state, saved or not). */
export interface IdentitySectionView {
  /** Every identity field the section offers, in display order (a field not offered at all is absent). */
  fields: IdentityField[]
  /** Whether the section shows its unsaved-changes state ("Unsaved changes"). */
  unsaved: boolean
  /** Labels of the actions the section offers, verbatim (e.g. "Save", "Cancel"). */
  actions: string[]
  /** Inline and save error messages shown, verbatim. */
  errors: string[]
}

/** A participation row of the "Clinical trial" section, values as shown ("-" for an empty value). */
export interface ParticipationRow {
  trial: string
  trialIdentifier: string
  arm: string
  /** The participation cell, verbatim (e.g. "Ongoing since 15/06/2026"). */
  participation: string
  /** Label of the row's actions control, verbatim (e.g. "Actions on AURORA-2"). */
  actionsLabel: string
  /** Labels of the actions it offers, in order (the menu is opened to read them, then closed). */
  actions: string[]
}

/** The "Clinical trial" section of the patient's information page. */
export interface ParticipationSectionView {
  /** Column names, in order, verbatim. */
  columns: string[]
  rows: ParticipationRow[]
  /** Whether any control to set or change the control arm is offered in the section itself. */
  armSettable: boolean
  /** What the section or the record flags as still missing about the participation (required markers, "to complete" notes), verbatim; empty when nothing is flagged. */
  missing: string[]
}

/** The "Edit the participation" panel as shown. */
export interface ParticipationEditView {
  title: string
  /** Its explanatory sentence, verbatim, or null. */
  text: string | null
  /** The trial shown, and whether it can be changed there. */
  trial: { value: string; editable: boolean }
  /** The start date shown, and whether it can be changed there. */
  startDate: { value: string; editable: boolean }
  /** Value currently in "Clinical trial identifier". */
  identifier: string
  /** Whether a "Control arm" choice is offered. */
  armOffered: boolean
  /** Arms the choice offers, in order; empty when none is offered. */
  armOptions: string[]
  /** Arm currently chosen, or null when no choice is offered. */
  arm: string | null
  canSave: boolean
  errors: string[]
}

/** The "Care team" section of the patient's information page. */
export interface CareTeamView {
  /** The "Care team" field: its value, whether interacting with it opens a selection, whether it carries a required marking. */
  careTeam: { value: string; opensSelection: boolean; markedRequired: boolean }
  /** The IPP field of the section: whether it is shown and its value (null when not shown). */
  ipp: { shown: boolean; value: string | null }
  /** The "Practitioners in charge" listed, as shown, in order. */
  practitionersInCharge: string[]
  /** Labels of every action offered on or beside the practitioners in charge, verbatim; empty when none. */
  practitionersInChargeActions: string[]
  /** The referring organization shown, and whether it can be changed there. */
  referringOrganization: { value: string; editable: boolean }
  /** Whether any way to move the patient to another organization is offered (an action, a choice). */
  moveOffered: boolean
  /** Whether a therapeutic area is shown in the section. */
  therapeuticAreaShown: boolean
}

/** The account status control of the identity banner, opened. */
export interface AccountStatusDetail {
  /** Everything the opened control states, verbatim. */
  text: string
  /** Labels of the actions it offers, verbatim; empty when none. */
  actions: string[]
}

/** An invitation criterion, as the invitation step presents it. */
export type InvitationCriterionKind = 'e-mail address' | 'phone number' | 'preferred language' | 'care team'

/** The invitation step as shown. */
export interface InvitationStepView {
  /** Whether the step opened positioned on the send (channel choice and send action reached, the criteria shown above it). */
  atSend: boolean
  /** How the step names the patient, verbatim. */
  patientName: string
  /** The identity the step carries, each entry classified as an identity field kind, with its label and value. */
  identity: { kind: IdentityField['kind']; label: string; value: string }[]
  /** Every criterion presented, whatever its state. */
  criteria: {
    criterion: InvitationCriterionKind
    /** Its value as shown or typed ('' when empty). */
    value: string
    /** Whether it can be typed or changed in the step. */
    editable: boolean
    /** Whether interacting with it opens a selection. */
    opensSelection: boolean
    /** Whether it carries a required marking. */
    markedRequired: boolean
  }[]
  /** The channels offered for the send, each with whether it is chosen and the value it will reach, verbatim. */
  channels: { channel: 'e-mail' | 'SMS'; chosen: boolean; reaches: string }[]
  /** Whether the send action is enabled. */
  canSend: boolean
  /** Messages the step shows about what blocks the send, verbatim; empty when none. */
  messages: string[]
}

/** Values the invitation step gathers. Absent: untouched; '' empties. */
export interface InvitationInput {
  email?: string
  /** Dialling prefix such as "+33". */
  phonePrefix?: string
  /** The national number as typed (e.g. "0612345678"). */
  phoneNumber?: string
  /** Language name as offered (e.g. "French (France)"). */
  preferredLanguage?: string
}

/** Practitioner-app verbs about a patient's record (T044-T050). */
export interface PractitionerPatientRecord {
  /** Reads the open patient record, or null when no record is shown. */
  patientRecord(): Promise<PatientRecordView | null>
  /** The error shown in place of a record, with whether it invites to retry, or null when none. */
  patientRecordError(): Promise<{ message: string; retryOffered: boolean } | null>
  /** The address (URL) of the open record, as an opaque value another browser can open. */
  retainPatientRecordAddress(): Promise<string>
  /** An address of the same form as a record address, naming a patient that does not exist. */
  unknownPatientRecordAddress(): Promise<string>
  /** Opens a retained record address directly in this browser. */
  openPatientRecordAt(address: string): Promise<void>
  /** Triggers "Back to the list" on the open record. */
  backToPatientList(): Promise<void>

  /** On the open record, opens the patient's information page. */
  openPatientInformation(): Promise<void>
  /** Titles of the sections the open information page gathers, in order, verbatim. */
  patientSections(): Promise<string[]>
  /** On the open record, opens the information page on the section titled `section`. */
  openPatientSection(section: 'Identity' | 'Care team' | 'Clinical trial'): Promise<void>

  /** Reads the open "Identity" section. */
  identitySection(): Promise<IdentitySectionView>
  /** Types the given values into the open "Identity" section, as `typePatientIdentity`, without saving. */
  editPatientIdentity(values: PatientIdentityInput): Promise<void>
  /** Clicks "Save" in the open "Identity" section; returns the refusal or validation message shown, or null when saved. */
  savePatientIdentity(): Promise<Refusal>
  /** Clicks "Cancel" in the open "Identity" section's unsaved-changes state. */
  cancelPatientIdentity(): Promise<void>
  /** Tries to leave the open section or page by the given means (the driver picks the destination); reports whether an unsaved-changes prompt (the app's or the browser's own) appeared. */
  leave(means: LeaveMeans): Promise<LeavePrompt>
  /** Answers the unsaved-changes prompt currently shown. */
  answerLeavePrompt(choice: LeaveChoice): Promise<void>

  /** Reads the open "Clinical trial" section. */
  participation(): Promise<ParticipationSectionView>
  /** In the open "Clinical trial" section, opens the row's actions and picks "Edit the participation". */
  startEditingParticipation(): Promise<void>
  /** Reads the open "Edit the participation" panel, or null when none is open. */
  participationEdit(): Promise<ParticipationEditView | null>
  /** Sets the identifier ('' empties it) and/or picks the arm in the open panel, without saving. */
  editParticipation(changes: { identifier?: string; arm?: string }): Promise<void>
  /** Clicks "Save" in the open panel; returns the refusal message shown, or null when saved (the panel closed). */
  saveParticipation(): Promise<Refusal>
  /** Clicks "Cancel" in the open panel. */
  cancelParticipationEdit(): Promise<void>

  /** Reads the open "Care team" section. */
  careTeam(): Promise<CareTeamView>

  /** The account status control of the open record's banner, closed: what it reads, verbatim. */
  accountStatus(): Promise<string>
  /** Opens the account status control of the open record and reads it (it stays open). */
  openAccountStatus(): Promise<AccountStatusDetail>
  /** Opens the account status control of the open record (when closed) and triggers the one action it offers. */
  triggerAccountStatusAction(): Promise<void>
  /** Reads the invitation step, or null when it is not shown. */
  invitationStep(): Promise<InvitationStepView | null>
  /** Types the given values into the open invitation step, without sending. */
  fillInvitation(values: InvitationInput): Promise<void>
  /** Sets the chosen channels of the open invitation step to exactly these. */
  chooseInvitationChannels(channels: ('e-mail' | 'SMS')[]): Promise<void>
  /** Triggers the send (also when it is disabled); returns the refusal or validation message shown, or null when the invitation was sent. */
  sendInvitation(): Promise<Refusal>
  /** Leaves the invitation step without sending, through its own Cancel (its close control when it has none), answering any unsaved-changes prompt with discard. */
  abandonInvitation(): Promise<void>
  /** Opens the record of the patient with this clinical trial identifier, triggers its account status action, types `values`, chooses `channels` and sends; returns the refusal, or null when sent. */
  invitePatient(trialIdentifier: string, values: InvitationInput, channels: ('e-mail' | 'SMS')[]): Promise<Refusal>
  /**
   * Sends the system, bypassing the screens, with this browser's practitioner session, a request changing the contact values
   * recorded on the patient with this clinical trial identifier ('' empties a value); returns the rejection error, or null when accepted.
   */
  requestPatientContactChange(trialIdentifier: string, changes: { email?: string; phoneNumber?: string }): Promise<Refusal>
}
