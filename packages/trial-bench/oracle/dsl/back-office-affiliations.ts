import type { BatchLoad, CatalogStatus, LifecycleStatus, PractitionerStatus, Refusal, Role } from './common'

/** A practitioner's associated-structures view as shown (sections and rows loaded so far). */
export interface PractitionerStructuresView {
  /** Page subtitle, verbatim (e.g. "5 structures"). */
  subtitle: string
  /** Labels of the page-header actions, in order. */
  headerActions: string[]
  /** Organization sections loaded so far, in display order. */
  sections: {
    organization: string
    /** Structure count shown in the section header. */
    structureCount: number
    organizationStatus: LifecycleStatus
    /** Whether the section is expanded. */
    expanded: boolean
    /** Structure rows shown in the section, in order (empty when collapsed). */
    rows: { structure: string; status: LifecycleStatus; roles: Role[]; affiliationDate: string }[]
    /** Whether the section's load-more action is shown. */
    loadMoreOffered: boolean
  }[]
  /** Empty-state text when no structure is associated, else null. */
  emptyMessage: string | null
  /** Whether the empty state offers the association action. */
  emptyStateOffersAssociation: boolean
  paginationControl: boolean
}

/** A practitioner's associated-trials view as shown (sections and rows loaded so far). */
export interface PractitionerTrialsView {
  /** Page subtitle, verbatim (e.g. "4 trials"). */
  subtitle: string
  headerActions: string[]
  /** Trial sections loaded so far, in display order. */
  sections: {
    trial: string
    therapeuticArea: string
    catalogStatus: CatalogStatus
    /** Organization count shown in the section header. */
    organizationCount: number
    expanded: boolean
    /** Organization rows shown, in order (empty when collapsed). */
    rows: { organization: string; status: LifecycleStatus; roles: Role[]; affiliationDate: string }[]
    loadMoreOffered: boolean
  }[]
  emptyMessage: string | null
  paginationControl: boolean
}

/** The Members view of a clinical trial deployed in an organization (rows loaded so far). */
export interface TrialMembersView {
  /** Subtitle, verbatim (e.g. "6 practitioners"). */
  subtitle: string
  /** Whether "Associate practitioners" is offered. */
  canAssociate: boolean
  rows: {
    fullName: string
    email: string
    /** '' when none. */
    nationalIdentifier: string
    roles: Role[]
    affiliationDate: string
    status: PractitionerStatus
    /** Invitation date sub-line (dd/mm/yyyy) or null. */
    statusSubLine: string | null
  }[]
  emptyMessage: string | null
  paginationControl: boolean
}

/** A row exposing an affiliation, on the view currently open. */
export type AffiliationRowRef =
  | { view: 'practitioner structures'; organization: string; structure: string }
  | { view: 'practitioner trials'; trial: string; organization: string }
  | { view: 'trial members'; practitioner: string /** login email */ }

/** The "Edit roles" dialog as shown. */
export interface EditRolesDialog {
  title: string
  /** The line naming the affiliation (e.g. "Jane Doe - AURORA-2"). */
  subject: string
  /** Roles currently selected in the picker. */
  roles: Role[]
  /** Roles offered by the picker. */
  roleOptions: Role[]
  canSave: boolean
  /** Message of the picker (e.g. "At least one role is required"), or null. */
  message: string | null
}

/** Back-office verbs about affiliation views and their row actions (T015, T018, T019, T030, T032, T034, T036). */
export interface BackOfficeAffiliations {
  /** Reads the open practitioner's associated-structures view. */
  practitionerStructures(): Promise<PractitionerStructuresView>
  /** Scrolls the associated-structures view to its bottom once. */
  scrollPractitionerStructures(): Promise<BatchLoad>
  /** Triggers the load-more action of the section of `organization`. */
  loadMoreInStructureSection(organization: string): Promise<void>
  /** Clicks the header row of the section of `organization`, outside its "Open" action. */
  toggleStructureSection(organization: string): Promise<void>
  /** Triggers "Open" on the header of the section of `organization`. */
  openOrganizationFromSection(organization: string): Promise<void>

  /** Reads the open practitioner's associated-trials view. */
  practitionerTrials(): Promise<PractitionerTrialsView>
  /** Scrolls the associated-trials view to its bottom once. */
  scrollPractitionerTrials(): Promise<BatchLoad>
  /** Triggers the load-more action of the section of `trial`. */
  loadMoreInTrialSection(trial: string): Promise<void>
  /** Clicks the header of the section of `trial`. */
  toggleTrialSection(trial: string): Promise<void>

  /** Opens the Members view of `trial` deployed in `organization`. */
  openTrialMembers(organization: string, trial: string): Promise<void>
  /** Reads the open Members view. */
  trialMembers(): Promise<TrialMembersView>
  /** Scrolls the Members view to its bottom once. */
  scrollTrialMembers(): Promise<BatchLoad>

  /** Clicks the row outside its menu. */
  openAffiliationRow(row: AffiliationRowRef): Promise<void>
  /** Opens the row's menu, returns the labels of its actions, in order, with their enabled state, then closes the menu. */
  affiliationRowActions(row: AffiliationRowRef): Promise<{ label: string; enabled: boolean }[]>
  /** Opens the row's menu and picks the action labelled `label` (e.g. "Edit roles", "Dissociate", "Invite"). */
  pickAffiliationRowAction(row: AffiliationRowRef, label: string): Promise<void>

  /** Reads the open "Edit roles" dialog, or null when none is open. */
  editRolesDialog(): Promise<EditRolesDialog | null>
  /** Sets the selection of the open "Edit roles" picker to exactly these roles. */
  setEditedRoles(roles: Role[]): Promise<void>
  /** Clicks Save in the open "Edit roles" dialog; returns the refusal message, or null when saved. */
  saveEditedRoles(): Promise<Refusal>
  /** Cancels the open "Edit roles" dialog. */
  cancelEditedRoles(): Promise<void>
}
