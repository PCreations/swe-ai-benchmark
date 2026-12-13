/*
 * The read-only "Programs" and "Modules" views of a clinical trial deployed in an organization (T078), opened with
 * `openDeployedTrial(organization, trial, 'Programs' | 'Modules')`.
 */

/** The open "Programs" or "Modules" view of a deployed trial. */
export interface DeployedTrialTableView {
  /** The count its header states, verbatim (e.g. "1 program"), or null when none. */
  count: string | null
  /** Column names, in order, verbatim. */
  columns: string[]
  /** Rows shown, in order: the name each states (verbatim) and every other cell of the row, verbatim. */
  rows: { name: string; cells: string[] }[]
  /** Message shown when it lists nothing, verbatim, or null. */
  emptyMessage: string | null
  /** Statements telling where what it shows is defined (e.g. "Defined in the clinical trials catalog"), verbatim. */
  definedInStatements: string[]
  /** Labels of every action offered on the view and on its rows (row menus opened to read them), verbatim; its search field excluded. */
  actions: string[]
  /** Whether a search field is offered. */
  searchOffered: boolean
}

/** Back-office verbs about the programs and Modules of a deployed trial. */
export interface BackOfficeTrialPrograms {
  /** Reads the open "Programs" view. */
  deployedTrialPrograms(): Promise<DeployedTrialTableView>
  /** Reads the open "Modules" view. */
  deployedTrialModules(): Promise<DeployedTrialTableView>
  /** Types `text` in the search field of the open "Programs" or "Modules" view, replacing its content ('' clears it), and waits for the table to follow. */
  searchDeployedTrialView(text: string): Promise<void>
}
