import type { Confirmation, LifecycleAction, LifecycleActionKind, LifecycleStatus, Refusal } from './common'

/** The structures side panel of the open organization. */
export interface OrganizationStructuresPanel {
  /** Every structure listed, in display order, with its status. */
  structures: { name: string; status: LifecycleStatus }[]
  /** Empty-state text when the organization has no structure, else null. */
  emptyMessage: string | null
  /** Whether the "Add a structure" action is offered. */
  canAdd: boolean
}

/** The structure creation dialog as shown. */
export interface StructureCreationDialog {
  open: boolean
  /** Its input fields, in order, with their required flag (e.g. "Structure name", "Therapeutic area"). */
  fields: { label: string; required: boolean }[]
  /** Therapeutic areas offered by the area field, in display order; empty when the dialog has no area field. */
  areaOptions: string[]
  /** Therapeutic area currently set, or null when none is set. */
  selectedArea: string | null
  /** Whether the confirm action ("Add") is enabled. */
  canConfirm: boolean
  /** Validation or refusal message shown in the dialog, or null. */
  message: string | null
}

/** The General section of a structure as shown (form state, saved or not). */
export interface StructureGeneralView {
  values: {
    name: string
    /** The therapeutic area set in the form or shown as a value, or null when none. */
    therapeuticArea: string | null
  }
  /** Labels of the fields currently flagged as required/missing (e.g. "Name", "Therapeutic area"). */
  flagged: string[]
  /** Helper text shown under the Name field, or null. */
  nameHelper: string | null
  /** Whether the therapeutic area is shown as a choice that can be changed (false when shown as a read-only value with no control, or absent). */
  areaEditable: boolean
  /** Therapeutic areas offered by the area choice, in display order; empty when not editable. */
  areaOptions: string[]
  /** Whether the General tab shows its notification dot. */
  generalTabFlagged: boolean
  /** Whether Save is enabled. */
  canSave: boolean
  /** Status shown on the structure page. */
  status: LifecycleStatus
  /** Error messages shown, verbatim. */
  errors: string[]
}

/** Back-office verbs about structures (T005-T009, T039). */
export interface BackOfficeStructures {
  /** Reads the structures side panel of the open organization. */
  organizationStructures(): Promise<OrganizationStructuresPanel>
  /** Opens the structure named `name` from the side panel of the open organization. */
  openStructureFromPanel(name: string): Promise<void>

  /** On the open organization, triggers "Add a structure" (opens the creation dialog). */
  startAddingStructure(): Promise<void>
  /** Reads the structure creation dialog. */
  structureCreationDialog(): Promise<StructureCreationDialog>
  /** Types `name` into "Structure name" of the open creation dialog, replacing its content. */
  enterStructureName(name: string): Promise<void>
  /** Picks `area` in the therapeutic area field of the open creation dialog. */
  pickStructureArea(area: string): Promise<void>
  /** Tries to confirm the structure creation dialog (also by submitting the form when the button is disabled); returns the refusal message shown, or null when the dialog closed on a creation. */
  confirmStructureCreation(): Promise<Refusal>
  /** Closes the structure creation dialog with Cancel or its close control. */
  cancelStructureCreation(how: 'cancel' | 'close'): Promise<void>
  /** Opens organization `organization` and adds a structure named `name` through the dialog, picking `therapeuticArea` when given, and when not given but the dialog asks for an area, the first area offered; returns the refusal message, or null when created (the user then is on its page). */
  addStructure(organization: string, name: string, therapeuticArea?: string): Promise<Refusal>

  /** Opens the detail page (General section) of structure `name` of organization `organization`. */
  openStructure(organization: string, name: string): Promise<void>
  /** Reads the General section of the open structure. */
  structureGeneral(): Promise<StructureGeneralView>
  /** Sets the given fields of the open structure's General section, without saving ('' empties the name). */
  editStructureGeneral(changes: { name?: string; therapeuticArea?: string }): Promise<void>
  /** Clicks Save on the open structure's General section; returns the refusal message shown, or null when saved. */
  saveStructureGeneral(): Promise<Refusal>

  /** Lifecycle actions offered on the open structure (activation included), in display order, with the page's message about each. */
  structureLifecycle(): Promise<LifecycleAction[]>
  /** Triggers the given lifecycle action on the open structure; returns the confirmation step shown, or null when none appeared. */
  triggerStructureLifecycle(action: LifecycleActionKind): Promise<Confirmation | null>
  /** Opens the structure, triggers the given lifecycle action and confirms it. */
  changeStructureLifecycle(organization: string, name: string, action: LifecycleActionKind): Promise<void>

  /** Sends the system, bypassing the screens, a request setting the structure's status directly to `status`; returns the rejection error, or null when accepted. */
  requestStructureStatus(organization: string, name: string, status: LifecycleStatus): Promise<Refusal>
  /** Sends the system, bypassing the screens, a structure creation request in this organization with this name and area (null: no area); returns the rejection error, or null when accepted. */
  requestStructureCreation(organization: string, name: string, therapeuticArea: string | null): Promise<Refusal>
  /** Sends the system, bypassing the screens, a request changing the structure's therapeutic area to `area`; returns the rejection error, or null when accepted. */
  requestStructureAreaChange(organization: string, name: string, area: string): Promise<Refusal>
}
