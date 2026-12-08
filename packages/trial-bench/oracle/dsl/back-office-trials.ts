import type { Confirmation, DataRegime, LifecycleAction, LifecycleActionKind, LifecycleStatus, Refusal } from './common'

/** The open organization's side navigation. */
export interface OrganizationNavigation {
  /** Top-level sections, in order, each with the entries it lists (e.g. "Structures" with structure names, "Clinical trials" with trial names). */
  sections: { title: string; entries: string[] }[]
}

/** The "Clinical trials" section of the open organization. */
export interface OrganizationTrialsView {
  /** Every deployed trial listed, with the status it holds in this organization. */
  trials: { name: string; status: LifecycleStatus }[]
  emptyMessage: string | null
  /** Whether "Add a clinical trial" is offered. */
  canAdd: boolean
}

/** A catalog trial offered in the "Add a clinical trial" dialog. */
export interface TrialChoiceOption {
  name: string
  therapeuticArea: string
  /** Control arm names shown, in order; ["No arm"] when it shows "No arm". */
  controlArms: string[]
  /** Marked "Already added". */
  alreadyAdded: boolean
  /** Can be chosen. */
  choosable: boolean
}

/** The "Add a clinical trial" dialog as shown. */
export interface TrialChoiceDialog {
  open: boolean
  title: string
  /** Hint text shown in the dialog, verbatim, or null. */
  hint: string | null
  /** Every trial currently offered, in display order. */
  options: TrialChoiceOption[]
  emptyMessage: string | null
  /** Label of the therapeutic-area filter as shown, verbatim (shows the count of applied options). */
  areaFilterLabel: string
}

/** The context of a clinical trial deployed in an organization. */
export interface DeployedTrialContext {
  organization: string
  trial: string
  /** Status the trial holds in this organization. */
  status: LifecycleStatus
  /** Sections offered, in order (e.g. "General", "Members", "Programs", "Modules"). */
  sections: string[]
}

/** The read-only General view of a deployed trial. */
export interface DeployedTrialGeneralView {
  name: string
  therapeuticArea: string
  dataRegime: DataRegime
  /** Control arm names listed, in order; empty when none is listed. */
  controlArms: string[]
  /** Text shown when the trial defines no arm (e.g. "No arm"), else null. */
  noArmMessage: string | null
  /** Whether a table of arms is rendered (even empty). */
  armsTableShown: boolean
  /** Statements telling where elements are defined (e.g. "Defined in the clinical trials catalog"), verbatim. */
  definedInStatements: string[]
  /** Labels of every action offered on the view, verbatim. */
  actions: string[]
}

/** Back-office verbs about clinical trials deployed in organizations (T026-T029, T037). */
export interface BackOfficeTrials {
  /** Reads the open organization's side navigation. */
  organizationNavigation(): Promise<OrganizationNavigation>
  /** Clicks `entry` under section `section` of the open organization's navigation. */
  goToOrganizationEntry(section: string, entry: string): Promise<void>
  /** Reads the "Clinical trials" section of the open organization. */
  organizationTrials(): Promise<OrganizationTrialsView>

  /** On the open organization, triggers "Add a clinical trial". */
  startAddingClinicalTrial(): Promise<void>
  /** Reads the "Add a clinical trial" dialog. */
  trialChoice(): Promise<TrialChoiceDialog>
  /** Types `text` into "Search by trial name". */
  searchTrialChoice(text: string): Promise<void>
  /** Triggers the clear-search action. */
  clearTrialChoiceSearch(): Promise<void>
  /** Applies the therapeutic-area filter with exactly these areas. */
  filterTrialChoiceByArea(areas: string[]): Promise<void>
  /** Clears the therapeutic-area filter. */
  clearTrialChoiceFilter(): Promise<void>
  /** Chooses the trial named `name` in the dialog. */
  chooseTrial(name: string): Promise<void>
  /** Clicks Add; returns the refusal message, or null when added. */
  confirmTrialAddition(): Promise<Refusal>
  /** Cancels the dialog. */
  cancelTrialAddition(): Promise<void>
  /** Opens the organization and adds the catalog trial `trial` through the dialog; returns the refusal message, or null when added. */
  addClinicalTrial(organization: string, trial: string): Promise<Refusal>

  /** Opens `trial` deployed in `organization`, on the given section (General by default). */
  openDeployedTrial(organization: string, trial: string, section?: 'General' | 'Members' | 'Programs' | 'Modules'): Promise<void>
  /** Reads the context of the open deployed trial. */
  deployedTrialContext(): Promise<DeployedTrialContext>
  /** Reads the General view of the open deployed trial. */
  deployedTrialGeneral(): Promise<DeployedTrialGeneralView>
  /** Lifecycle actions offered on the open deployed trial (activation, removal), with the message about each. */
  deployedTrialLifecycle(): Promise<LifecycleAction[]>
  /** Triggers a lifecycle action on the open deployed trial; returns the confirmation shown, or null. */
  triggerDeployedTrialLifecycle(action: LifecycleActionKind): Promise<Confirmation | null>
  /** Opens the deployed trial, triggers "Activate the trial in this organization" and confirms. */
  activateDeployedTrial(organization: string, trial: string): Promise<void>
  /** Sends the system, bypassing the screens, a request setting the deployed trial's status directly to `status`; returns the rejection error, or null when accepted. */
  requestDeployedTrialStatus(organization: string, trial: string, status: LifecycleStatus): Promise<Refusal>
}
