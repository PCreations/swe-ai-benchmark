import type { BatchLoad, Confirmation, LifecycleAction, LifecycleActionKind, LifecycleStatus, Refusal } from './common'

/** A row of the organizations list. */
export interface OrganizationRow {
  name: string
  status: LifecycleStatus
  country: string
  /** The group shown, '' when none. */
  group: string
}

/** The organizations list page as shown (only the rows loaded so far). */
export interface OrganizationsListView {
  /** Column headers, in order. */
  columns: string[]
  /** Rows loaded so far, in display order. */
  rows: OrganizationRow[]
  /** Empty-state text when no organization exists, else null. */
  emptyMessage: string | null
  /** Whether the "Add organization" action is offered. */
  canAdd: boolean
  /** Whether any manual pagination control (pages, next, previous) is shown. */
  paginationControl: boolean
}

/** A field of a creation dialog. */
export interface DialogField {
  label: string
  required: boolean
  value: string
}

/** The organization creation dialog as shown. */
export interface OrganizationCreationDialog {
  /** Whether the dialog is open. */
  open: boolean
  /** Its input fields, in order. */
  fields: DialogField[]
  /** Whether the confirm action is enabled. */
  canConfirm: boolean
  /** Validation or refusal message shown in the dialog, or null. */
  message: string | null
}

/** Values of the General section of an organization; '' for an empty field. */
export interface OrganizationFields {
  name: string
  country: string
  /** IANA identifier, e.g. "Europe/Paris". */
  timezone: string
  establishmentType: string
  group: string
  /** France only: the "Legal entity ID" sub-field of National ID. */
  legalEntityId: string
  /** France only: the "Geographic site ID" sub-field of National ID. */
  geographicSiteId: string
  /** Other countries: the single free-text establishment identifier of National ID. */
  establishmentIdentifier: string
}

/** The General section of an organization as shown (form state, saved or not). */
export interface OrganizationGeneralView {
  /** Field labels in display order (National ID counted once, e.g. ["Name", "National ID", "Country", "Timezone", "Establishment Type", "Group"]). */
  fieldOrder: string[]
  /** Values currently in the form. */
  values: OrganizationFields
  /** Labels of the fields currently showing a required indicator, as the page shows them (the driver reports the indicators, it never infers them from empty values). */
  flagged: string[]
  /** Labels of the entries National ID shows: two for France ("Legal entity ID", "Geographic site ID"), one otherwise. */
  nationalIdEntries: string[]
  /** Whether the General tab shows its notification dot (section flagged incomplete). */
  generalTabFlagged: boolean
  /** Whether Save is enabled. */
  canSave: boolean
  /** Field-level and section-level error messages shown, verbatim. */
  errors: string[]
}

/** What typing in the Group field offers. */
export interface GroupSearch {
  /** Existing groups offered for the typed text. */
  options: string[]
  /** The typed value offered as a new group, or null when no such offer is made. */
  newGroupOffered: string | null
}

/** Back-office verbs about organizations (T001-T004, T010, T038). */
export interface BackOfficeOrganizations {
  /** Opens the organizations list page (before the list exists, T004, the back-office page that offers "Add organization"). */
  openOrganizationsList(): Promise<void>
  /** Reads the organizations list page as shown, with only the rows loaded so far. */
  organizationsList(): Promise<OrganizationsListView>
  /** Scrolls the organizations list to its bottom once and reports what was appended. */
  scrollOrganizationsList(): Promise<BatchLoad>
  /** Opens the organizations list and scrolls until every organization is loaded; returns all rows in display order. */
  allOrganizationRows(): Promise<OrganizationRow[]>
  /** Opens the organizations list and scrolls until the row named exactly `name` is shown; returns it, or null once all are loaded without it. */
  findOrganizationRow(name: string): Promise<OrganizationRow | null>
  /** From the organizations list, opens the organization named `name` by clicking its row. */
  openOrganizationFromList(name: string): Promise<void>

  /** On the organizations list, triggers "Add organization" (opens the creation dialog). */
  startAddingOrganization(): Promise<void>
  /** Reads the organization creation dialog. */
  organizationCreationDialog(): Promise<OrganizationCreationDialog>
  /** Types `name` into the name field of the open creation dialog, replacing its content. */
  enterOrganizationName(name: string): Promise<void>
  /** Tries to confirm the creation dialog (also by submitting the form when the button is disabled); returns the refusal message shown, or null when the dialog closed on a creation. */
  confirmOrganizationCreation(): Promise<Refusal>
  /** Closes the creation dialog with its Cancel action or its close control. */
  cancelOrganizationCreation(how: 'cancel' | 'close'): Promise<void>
  /** Creates an organization from the list with this name through the dialog; returns the refusal message, or null when created (the user then is on its page). */
  addOrganization(name: string): Promise<Refusal>

  /** Opens the detail page of the organization named `name` (General view unless another section is named). */
  openOrganization(name: string, section?: 'General' | 'Structures' | 'Clinical trials'): Promise<void>
  /** Status shown on the open organization's detail page. */
  organizationStatus(): Promise<LifecycleStatus>
  /** Reads the General section of the open organization. */
  organizationGeneral(): Promise<OrganizationGeneralView>
  /** Sets the given fields of the open organization's General section, without saving ('' empties a field). */
  editOrganizationGeneral(changes: Partial<Omit<OrganizationFields, 'group'>>): Promise<void>
  /** Types `text` into the Group field of the open organization and reads what is offered. */
  searchGroup(text: string): Promise<GroupSearch>
  /** Confirms the offer to add the typed value as a new group (it gets selected for this organization). */
  addNewGroup(): Promise<void>
  /** Clicks Save on the open organization's General section; returns the refusal message shown, or null when saved. */
  saveOrganizationGeneral(): Promise<Refusal>

  /** Lifecycle actions offered on the open organization (activation included), in display order. */
  organizationLifecycle(): Promise<LifecycleAction[]>
  /** Triggers the given lifecycle action on the open organization; returns the confirmation step shown, or null when none appeared. */
  triggerOrganizationLifecycle(action: LifecycleActionKind): Promise<Confirmation | null>
  /** Opens the organization, triggers its activation and confirms it. */
  activateOrganization(name: string): Promise<void>
  /** Sends the system, bypassing the screens, a request setting the organization's status directly to `status`; returns the rejection error, or null when accepted. */
  requestOrganizationStatus(name: string, status: LifecycleStatus): Promise<Refusal>
}
