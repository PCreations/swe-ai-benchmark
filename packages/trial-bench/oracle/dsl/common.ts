/** Message the user sees when an action is refused, or null when the action went through. */
export type Refusal = string | null

/** Lifecycle status of an organization, a structure or a clinical trial deployed in an organization, as shown. */
export type LifecycleStatus = 'DRAFT' | 'ACTIVE' | 'SUSPENDED' | 'ARCHIVED'

/** Status of a clinical trial in the catalog. */
export type CatalogStatus = 'DRAFT' | 'ACTIVE' | 'ARCHIVED'

/** Status of a practitioner, as shown. */
export type PractitionerStatus = 'NOT_INVITED' | 'INVITATION_PENDING' | 'ACTIVE' | 'SUSPENDED' | 'ARCHIVED'

/** A practitioner role, as offered on structure and clinical trial affiliations. */
export type Role = 'Prescriber' | 'Telemonitoring operator' | 'Clinical research associate' | 'Admin'

/** Data regime of a catalog trial, in the product's words. */
export type DataRegime = 'de-identified data' | 'no restriction on the data'

/** A lifecycle action, normalised whatever its label ("Activate", "Save & Activate", "Reactivate", "Save & Re-activate", "Remove the trial"...). */
export type LifecycleActionKind = 'activate' | 'suspend' | 'archive' | 'reactivate' | 'delete' | 'remove'

/** One lifecycle action as offered on the open page. */
export interface LifecycleAction {
  /** Which action it is. */
  action: LifecycleActionKind
  /** The label shown on it, verbatim (for example "Save & Activate"). */
  label: string
  /** Whether it can be triggered. */
  enabled: boolean
  /** The message the page shows about why it is unavailable or what it will do (helper, tooltip or inline text), or null when none. */
  explanation: string | null
}

/** A confirmation step (modal or dialog) currently shown. */
export interface Confirmation {
  /** Its title, verbatim. */
  title: string
  /** Its whole body text (description of the implications, consequences, reversibility), excluding the warnings. */
  text: string
  /** Items it lists, verbatim (for example the structures or clinical trials deleted or affected in cascade); empty when none. */
  listed: string[]
  /** Non-blocking warnings it shows, verbatim; empty when none. */
  warnings: string[]
  /** Label of the action that confirms, verbatim (for example "Confirm suspension"). */
  confirmLabel: string
  /** Whether it offers a way to abandon it (Cancel, close). */
  canAbandon: boolean
}

/** Result of scrolling a list to its bottom once. */
export interface BatchLoad {
  /** Number of entries appended by this scroll. */
  appended: number
  /** Whether a loading indicator was shown while the batch loaded. */
  loadingIndicatorShown: boolean
  /** Whether the list is now complete: the list says so, or a further scroll to its bottom appends nothing and shows no loading indicator. */
  allLoaded: boolean
}

/** A way of leaving the open section, page or flow. */
export type LeaveMeans =
  /** Another section (tab or navigation item) of the same entity. */
  | 'another section'
  /** Another entity of the same kind (another organization, structure or practitioner) from the navigation. */
  | 'another item'
  /** The browser back navigation. */
  | 'back'
  /** Reloading the page. */
  | 'reload'
  /** Closing the dialog or flow from outside it: its close control, Escape or an outside click. Never the flow's own Cancel action,
   * which discards on purpose without a warning. When the flow is a full page with no close control, closing the browser tab:
   * the driver reports the browser's own prompt (title null) and, once it is answered with discard, opens the application again at its home. */
  | 'close'
  /** Navigating to another page of the application (e.g. another item of the main navigation). */
  | 'navigate away'

/** What happened when trying to leave. */
export interface LeavePrompt {
  /** Whether an unsaved-changes confirmation was shown (the navigation then waits for an answer). */
  prompted: boolean
  /** The prompt title, verbatim, or null when none. */
  title: string | null
  /** Labels of the choices it offers, verbatim (for example "Discard changes", "Keep editing"). */
  choices: string[]
}

/** Answer to an unsaved-changes prompt: drop the changes and proceed, or stay with them (keep editing / stay on the page / stay on the flow). */
export type LeaveChoice = 'discard' | 'stay'
