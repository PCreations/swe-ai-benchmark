import type { BatchLoad, LifecycleStatus, Refusal, Role } from './common'

/** The open two-step association flow (structures to a practitioner, practitioners to a deployed trial, deployed trials to a practitioner). */
export interface AssociationDialogView {
  open: boolean
  /** Dialog title, verbatim. */
  title: string
  /** Sub-line under the title, verbatim, or null. */
  subLine: string | null
  step: 1 | 2
  /** Step label shown, verbatim (e.g. "Step 1 of 2"), or '' when none. */
  stepLabel: string
  /** Selection counter text shown, verbatim (e.g. "3 trials selected"). */
  counter: string
  /** The number of selected items the counter states (read from `counter`, never counted from the checkboxes). */
  selectedCount: number
  /** Whether "Continue" is enabled (step 1). */
  canContinue: boolean
  /** Whether "Confirm" is enabled (step 2). */
  canConfirm: boolean
  /** Empty-state text of the step 1 list, or null. */
  emptyMessage: string | null
  /** Text telling which selected items have no role (step 2), verbatim, or null. */
  missingRoleMessage: string | null
  paginationControl: boolean
}

/** Common to every option of step 1. */
export interface AssociationOptionState {
  /** Marked "Already associated". */
  alreadyAssociated: boolean
  /** Checkbox checked. */
  selected: boolean
  /** Can be toggled (checkbox enabled). */
  selectable: boolean
}

/** A structure offered at step 1 of the structure association. */
export interface StructureOption extends AssociationOptionState {
  structure: string
  /** Parent organization name shown after the structure name. */
  organization: string
}

/** A practitioner offered at step 1 of the practitioner association. */
export interface PractitionerOption extends AssociationOptionState {
  fullName: string
  email: string
  /** '' when the practitioner has none. */
  nationalIdentifier: string
}

/** A trial deployment offered at step 1 of the trial association. */
export interface TrialOption extends AssociationOptionState {
  trial: string
  therapeuticArea: string
  organization: string
  /** Status the trial holds in that organization. */
  status: LifecycleStatus
}

/** A row of step 2. */
export interface RoleRow {
  /** What the row names: structure name, practitioner full name, or trial name. */
  name: string
  /** The organization the row names (structure parent or trial's organization), or null. */
  organization: string | null
  roles: Role[]
  roleOptions: Role[]
  /** Whether the row is signalled as missing a role. */
  missingRole: boolean
}

/** Identifies a step-2 row: the row whose name contains `name` (and naming `organization` when given). */
export interface RoleRowRef {
  name: string
  organization?: string
}

/** Filters of the association step 1. */
export type AssociationFilter = 'Organization' | 'Therapeutic area'

/** Back-office verbs of the association flows (T016, T031, T033). */
export interface BackOfficeAssociation {
  /** On the open practitioner's Structures view, starts "Associate to a structure". */
  startStructureAssociation(): Promise<void>
  /** On the open Members view of a deployed trial, starts "Associate practitioners". */
  startPractitionerAssociation(): Promise<void>
  /** On the open practitioner's associated-trials view, starts "Associate to a clinical trial". */
  startTrialAssociation(): Promise<void>

  /** Reads the open association flow. */
  associationDialog(): Promise<AssociationDialogView>
  /** Structure options loaded at step 1, in display order. */
  structureOptions(): Promise<StructureOption[]>
  /** Practitioner options loaded at step 1, in display order. */
  practitionerOptions(): Promise<PractitionerOption[]>
  /** Trial deployment options loaded at step 1, in display order. */
  trialOptions(): Promise<TrialOption[]>
  /** Clicks the option of structure `structure` of `organization` (toggles it when selectable). */
  toggleStructureOption(organization: string, structure: string): Promise<void>
  /** Clicks the option of the practitioner with login email `email`. */
  togglePractitionerOption(email: string): Promise<void>
  /** Clicks the option of `trial` deployed in `organization`. */
  toggleTrialOption(trial: string, organization: string): Promise<void>
  /** Types `text` into the step 1 search, replacing its content. */
  searchAssociation(text: string): Promise<void>
  /** Clears the step 1 search. */
  clearAssociationSearch(): Promise<void>
  /** Scrolls the step 1 list to its bottom once. */
  scrollAssociationList(): Promise<BatchLoad>

  /** Opens the given filter of step 1. */
  openAssociationFilter(filter: AssociationFilter): Promise<void>
  /** Types `text` into the search box of the open filter. */
  typeInAssociationFilter(text: string): Promise<void>
  /** Options displayed by the open filter, with whether each is picked. */
  associationFilterOptions(): Promise<{ option: string; picked: boolean }[]>
  /** Picks or unpicks `option` in the open filter (pending until applied). */
  toggleAssociationFilterOption(option: string): Promise<void>
  /** Applies (confirms) the pending selection of the open filter. */
  applyAssociationFilter(): Promise<void>
  /** Cancels the pending change of the open filter. */
  cancelAssociationFilter(): Promise<void>
  /** Opens the filter, picks exactly these options and applies it. */
  filterAssociation(filter: AssociationFilter, options: string[]): Promise<void>
  /** Label of the filter control as shown, verbatim (e.g. "Organization (1)"). */
  associationFilterLabel(filter: AssociationFilter): Promise<string>
  /** Organizations named as active filters outside the filter control (tags), in order. */
  activeFilterTags(): Promise<string[]>
  /** Clears the active-filter tag of `organization`. */
  clearActiveFilterTag(organization: string): Promise<void>
  /** Clears every active-filter tag at once ("Clear all" or equivalent). */
  clearAllActiveFilterTags(): Promise<void>

  /** Clicks "Continue" (step 1 to step 2), also when it is disabled; the flow stays on step 1 when it is unavailable. */
  continueAssociation(): Promise<void>
  /** Clicks "Back" (step 2 to step 1). */
  backAssociation(): Promise<void>
  /** Cancels the flow. */
  cancelAssociation(): Promise<void>
  /** Step 2 rows, in display order. */
  roleRows(): Promise<RoleRow[]>
  /** Sets the roles of a step 2 row to exactly these roles. */
  setRowRoles(row: RoleRowRef, roles: Role[]): Promise<void>
  /** Triggers "Apply to all" on a step 2 row. */
  applyRolesToAll(row: RoleRowRef): Promise<void>
  /** Clicks "Confirm"; returns the refusal message, or null when the flow closed on success. */
  confirmAssociation(): Promise<Refusal>

  /** Opens the practitioner's Structures view and associates these structures, each with its roles, through the whole flow. */
  associateStructures(email: string, items: { organization: string; structure: string; roles: Role[] }[]): Promise<void>
  /** Opens the Members view of `trial` in `organization` and associates these practitioners (by login email), each with its roles, through the whole flow. */
  associatePractitioners(organization: string, trial: string, items: { email: string; roles: Role[] }[]): Promise<void>
  /** Opens the practitioner's associated-trials view and associates these trial deployments, each with its roles, through the whole flow. */
  associateTrials(email: string, items: { trial: string; organization: string; roles: Role[] }[]): Promise<void>
}
