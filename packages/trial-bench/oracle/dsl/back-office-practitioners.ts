import type { BatchLoad, Confirmation, LifecycleAction, LifecycleActionKind, PractitionerStatus, Refusal } from './common'

/** A row of the practitioners list. */
export interface PractitionerRow {
  /** Full name as shown, verbatim (never recomposed from the name fields). */
  fullName: string
  /** National identifier shown, '' when none. */
  nationalIdentifier: string
  /** Login email shown. */
  email: string
  status: PractitionerStatus
  /** Sub-line shown under the status (the invitation date dd/mm/yyyy for INVITATION_PENDING), or null. */
  statusSubLine: string | null
}

/** The practitioners list page as shown (rows loaded so far). */
export interface PractitionersListView {
  columns: string[]
  rows: PractitionerRow[]
  emptyMessage: string | null
  /** Whether "Add a practitioner" is offered. */
  canAdd: boolean
  paginationControl: boolean
}

/** Practitioner fields, by product name. Selects hold the label shown: favoriteLanguage is a language name such as "French (France)", phonePrefix a dialling prefix such as "+33". '' means empty. */
export interface PractitionerFields {
  country: string
  lastName: string
  firstName: string
  nationalIdentifier: string
  profession: string
  specialty: string
  category: string
  loginEmail: string
  favoriteLanguage: string
  phonePrefix: string
  phoneNumber: string
  secureMessagingEmail: string
  billingNumber: string
  practiceMode: string
}

/** The current step of the practitioner creation flow as shown. */
export interface PractitionerCreationStep {
  /** Whether the flow is open. */
  open: boolean
  step: 'Identity' | 'Communication' | 'Billing'
  /** Values of the fields the current step shows, as shown; fields not shown on the current step read ''. */
  values: PractitionerFields
  /** Validation messages shown on the current step, verbatim. */
  errors: string[]
  /** Whether the step's progression action ("Continue" on steps 1-2, "Add practitioner" on step 3) is enabled. */
  canProceed: boolean
  /** Labels of every action offered on the current step, verbatim (e.g. "Cancel", "Back", "Continue", "Add practitioner"). */
  actions: string[]
  /** Favorite-language options as shown, in order (step 2), else empty. */
  languageOptions: string[]
  /** Placeholder (expected number format) of the phone number entry (step 2), else ''. */
  phonePlaceholder: string
}

/** The General tab of a practitioner as shown (form state, saved or not). */
export interface PractitionerGeneralView {
  /** Sub-section titles in display order. */
  subSections: string[]
  values: PractitionerFields
  /** Labels of the fields currently showing a required indicator. */
  flagged: string[]
  /** Inline and save error messages shown, verbatim. */
  errors: string[]
  /** Whether "Save changes" is available. */
  canSave: boolean
  /** Placeholder (expected number format) of the phone number entry. */
  phonePlaceholder: string
}

/** The practitioner's contextual sidebar. */
export interface PractitionerSidebar {
  /** Identity card: name and status, with the status sub-line (invitation date) or null. */
  identity: { name: string; status: PractitionerStatus; statusSubLine: string | null }
  /** Navigation item labels, in order (e.g. "General", "Structures", "Associated trials"). */
  items: string[]
  /** Labels of the navigation items showing a needs-attention dot. */
  itemsWithDot: string[]
}

/** An invitation action ("Invite", "Resend", "Save & Send", "Save & Resend"...) as shown at one entry point. */
export interface InvitationAction {
  /** Text of the invite card or block around the action ('' for the page-header button). */
  text: string
  /** Label of the action, verbatim. */
  label: string
  enabled: boolean
  /** Helper shown when disabled, or null. */
  helper: string | null
}

/** Entry points of the practitioner invitation. */
export type InvitationEntryPoint = 'invite card' | 'structures header'

/** Back-office verbs about practitioners (T011-T014, T017). */
export interface BackOfficePractitioners {
  /** Opens the practitioners list page. */
  openPractitionersList(): Promise<void>
  /** Reads the practitioners list page as shown, rows loaded so far. */
  practitionersList(): Promise<PractitionersListView>
  /** Scrolls the practitioners list to its bottom once. */
  scrollPractitionersList(): Promise<BatchLoad>
  /** Opens the practitioners list and scrolls until all are loaded; returns every row in display order. */
  allPractitionerRows(): Promise<PractitionerRow[]>
  /** Opens the practitioners list and scrolls until the row with login email `email` is shown; returns it, or null when absent. */
  findPractitionerRow(email: string): Promise<PractitionerRow | null>
  /** From the practitioners list, opens the practitioner with login email `email` by clicking the row. */
  openPractitionerFromList(email: string): Promise<void>

  /** On the practitioners list, triggers "Add a practitioner" (opens the creation flow on step 1). */
  startAddingPractitioner(): Promise<void>
  /** Reads the current step of the creation flow. */
  practitionerCreationStep(): Promise<PractitionerCreationStep>
  /** Sets the given fields on the current step of the creation flow (only fields of that step). */
  fillPractitionerCreation(values: Partial<PractitionerFields>): Promise<void>
  /** Tries "Continue" on the current step (also by submitting the step when the button is disabled); returns the refusal or validation message shown, or null when the next step opened. */
  continuePractitionerCreation(): Promise<Refusal>
  /** Goes back to the previous step of the creation flow. */
  backPractitionerCreation(): Promise<void>
  /** Clicks "Add practitioner" on the last step; returns the refusal message shown, or null when created (the user then is on the practitioner's General profile). */
  finishPractitionerCreation(): Promise<Refusal>
  /** Cancels the creation flow with its Cancel action. */
  cancelPractitionerCreation(): Promise<void>
  /** Runs the whole creation flow from the practitioners list with these values (step by step, billing optional); returns the refusal message, or null when created. */
  addPractitioner(values: Partial<PractitionerFields> & { lastName: string; firstName: string; loginEmail: string }): Promise<Refusal>

  /** Opens the profile of the practitioner with login email `email` on the given section (General by default). */
  openPractitioner(email: string, section?: 'General' | 'Structures' | 'Associated trials'): Promise<void>
  /** Reads the open practitioner's contextual sidebar. */
  practitionerSidebar(): Promise<PractitionerSidebar>
  /** Reads the General tab of the open practitioner. */
  practitionerGeneral(): Promise<PractitionerGeneralView>
  /** Sets the given fields of the open practitioner's General tab, without saving ('' empties a field). */
  editPractitionerGeneral(changes: Partial<PractitionerFields>): Promise<void>
  /** Clicks "Save changes"; returns the refusal message shown, or null when saved. */
  savePractitionerGeneral(): Promise<Refusal>

  /** Lifecycle actions offered at the bottom of the open practitioner's General tab, in display order. */
  practitionerLifecycle(): Promise<LifecycleAction[]>
  /** Triggers the given lifecycle action on the open practitioner; returns the confirmation shown, or null. */
  triggerPractitionerLifecycle(action: LifecycleActionKind): Promise<Confirmation | null>
  /** Opens the practitioner, triggers the given lifecycle action and confirms it. */
  changePractitionerLifecycle(email: string, action: LifecycleActionKind): Promise<void>

  /** Reads the invite card of the open practitioner's General tab, or null when no invitation action is offered there. */
  inviteCard(): Promise<InvitationAction | null>
  /** Reads the invitation button of the page header of the open practitioner's Structures view, or null when not offered. */
  structuresHeaderInvitation(): Promise<InvitationAction | null>
  /** Triggers the invitation action at this entry point of the open practitioner (the matching view must be open). */
  triggerInvitation(from: InvitationEntryPoint): Promise<void>
  /** Opens the practitioner's General tab and triggers the invitation from the invite card. */
  invitePractitioner(email: string): Promise<void>
}
