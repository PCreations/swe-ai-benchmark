import type { Refusal } from './common'

/*
 * Practitioner-app verbs about the programs a patient follows (T079, T080): the "Programs" button of the patient record header, the
 * programs inspector it opens, and the program selection dialog. Days are yyyy-mm-dd whatever the screen's own format.
 */

/** The "Programs" button of the open patient record's header. */
export interface ProgramsButtonView {
  /** Everything the button and its badge read, verbatim. */
  text: string
  /** The number its badge states, or null when it shows no number. */
  count: number | null
  /** Whether the count is highlighted (stands out as active monitoring) rather than shown in its neutral form. */
  highlighted: boolean
}

/** The "Start a program" card of the programs inspector. */
export interface StartProgramCard {
  /** Everything it reads, verbatim. */
  text: string
  /** The number of programs it says are available for the patient, or null when it states none. */
  available: number | null
  /** Whether it can be triggered. */
  enabled: boolean
  /** The reason it gives for being unavailable, verbatim, or null when none. */
  explanation: string | null
}

/** The programs inspector of the open patient record. */
export interface ProgramsInspectorView {
  /** Each program listed, in order: its name, verbatim, and the day its "Active since" states (null when none). */
  programs: { name: string; activeSince: string | null }[]
  /** The message shown when the patient follows no program, verbatim, or null. */
  emptyMessage: string | null
  /** The "Start a program" card, or null when none is shown. */
  startCard: StartProgramCard | null
}

/** The program selection dialog. */
export interface ProgramSelectionView {
  /** Names of the programs offered, in order, verbatim. */
  programs: string[]
  /** The program currently designated, verbatim, or null. */
  designated: string | null
  /** The preview of the designated program, or null when none is shown: each scenario with its name, the anchor it states (verbatim) and the modules it expects (names, verbatim). */
  preview: { scenarios: { name: string; anchor: string; modules: string[] }[] } | null
  /** Whether "Start" is enabled. */
  canStart: boolean
}

/** Practitioner-app verbs about a patient's programs. */
export interface PractitionerPrograms {
  /** Reads the "Programs" button of the open patient record, or null when none is shown. */
  programsButton(): Promise<ProgramsButtonView | null>
  /** On the open patient record, triggers the "Programs" button, opening the programs inspector. */
  openProgramsInspector(): Promise<void>
  /** Reads the open programs inspector, or null when none is open. */
  programsInspector(): Promise<ProgramsInspectorView | null>
  /** In the open programs inspector, triggers the "Start a program" card, opening the program selection dialog. */
  startProgramSelection(): Promise<void>
  /** Reads the open program selection dialog, or null when none is open. */
  programSelection(): Promise<ProgramSelectionView | null>
  /** In the open dialog, designates the program named exactly `name`. */
  designateProgram(name: string): Promise<void>
  /** Triggers "Start" (also when it is disabled); returns null when the program was activated (the dialog closed), otherwise the message shown, verbatim ('' when nothing is said). */
  startDesignatedProgram(): Promise<Refusal>
  /** Leaves the dialog through its "Cancel" action. */
  cancelProgramSelection(): Promise<void>
  /** Opens the record of the patient with this clinical trial identifier, its programs inspector and the selection, designates `program` and triggers "Start"; returns as `startDesignatedProgram`. */
  activateProgram(trialIdentifier: string, program: string): Promise<Refusal>
  /**
   * Reads, bypassing the screens, with this browser's practitioner session, the programs of the patient a record address (as
   * `retainPatientRecordAddress` or `unknownPatientRecordAddress` give it) names: the rejection error (null when accepted) and the names
   * of the programs returned (null when rejected).
   */
  requestPatientPrograms(recordAddress: string): Promise<{ error: string | null; programs: string[] | null }>
}
