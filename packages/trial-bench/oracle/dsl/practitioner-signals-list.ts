import type { BatchLoad } from './common'
import type { Grade } from './developer-scoring'

/*
 * Practitioner-app verbs about the "Signals" list (T115-T118): the list of the monitored patients reached from the main navigation, next
 * to "Patients", each row showing the patient's identity, the signals of their latest answers (T116) and a module's late and missed
 * signals (T118), the data collection of their current follow-up moment (T117), their next event, programs and modules (T115). A row is
 * read as the screen shows it, what a row gives only on demand (hover, tooltip, popover, expanded detail) revealed and closed again by
 * the driver. A grade is read from what the screen conveys (its word, badge or accessible name), normalised; "no grade" reads null.
 * Every verb waits until the list has settled (loaded, or its empty or error state shown). The search and the criteria of the list are in
 * practitioner-signals-list-criteria.ts.
 */

/** An optional property of the rows, that the display configuration can show or hide (T115; T124 adds the last two). */
export type SignalsListProperty = 'next event' | 'programs' | 'modules' | 'data collection' | 'who set the status' | 'time in status'

/** What a signal of the list reads as being, normalised. */
export type ListSignalKind =
  /** A signal raised on a patient's answer (on a question, a Sensor or a module answered), a free-text message included (T116). */
  | 'answer'
  /** A module's late signal: the patient is late on that module (T118). */
  | 'late'
  /** A module's missed signal: the patient missed that module (T118). */
  | 'missed'
  | 'other'

/** One signal shown on a row. */
export interface ListSignal {
  kind: ListSignalKind
  /** The grade it reads at a glance, normalised, or null when it reads none. */
  grade: Grade | null
  /** What it gives on demand: its full label, verbatim, and the grade it states there, normalised; null when it gives nothing on demand. */
  detail: { label: string; grade: Grade | null } | null
  /** The text the patient wrote, as the signal lets it be read (at a glance or on demand), verbatim; null when it carries none. */
  text: string | null
}

/** The state of the cell of the signals of the latest answers (T116), normalised from what it says. */
export type SignalsCellState =
  /** Signals are shown. */
  | 'signals'
  /** It says there is nothing to report (modules answered, no signal emitted). */
  | 'nothing to report'
  /** It says no result has been collected yet (no module answered). */
  | 'no result collected'
  /** It says the patient's signals are unavailable (they could not be read). */
  | 'signals unavailable'
  | 'other'

/** The signals shown on a row. */
export interface SignalsCell {
  state: SignalsCellState
  /** Every signal the row shows, in display order, those that do not fit revealed (overflow, "+n") and included; empty when none. */
  signals: ListSignal[]
}

/** A module's state in the data collection, normalised. */
export type CollectionState = 'satisfied' | 'missed' | 'awaited' | 'late' | 'other'

/** One module cell of the data collection (T117). */
export interface CollectionModule {
  /** The module's name it gives (at a glance or on demand), verbatim. */
  module: string
  /** The state it conveys at a glance (colour, icon, badge, normalised to the state it stands for); a cell drawn like an awaited one reads "awaited". */
  shownAs: CollectionState
  /** The state it states on demand, normalised. */
  state: CollectionState
  /** The day it states the module was answered, verbatim, or null when it states none. */
  answeredOn: string | null
}

/** The data collection of a row (T117). */
export interface DataCollectionCell {
  /** Whether it says nothing is expected from the patient. */
  nothingExpected: boolean
  /** Its module cells, in display order (every scenario of the patient, one after the other); empty when nothing is expected. */
  modules: CollectionModule[]
  /** The count it states ("satisfied / expected"): the numbers read, or null when it states none. */
  count: { satisfied: number; expected: number } | null
}

/** The next event of a row (T115). */
export interface NextEventCell {
  /** "event" when it shows an upcoming event; "nothing coming" when it says nothing is coming. */
  state: 'event' | 'nothing coming' | 'other'
  /** What it reads at a glance (day and title), verbatim. */
  text: string
  /** The full date it gives on demand, verbatim, or null when it gives none. */
  fullDate: string | null
}

/** A row of the Signals list. */
export interface SignalsListRow {
  /** The patient's names as the row shows them (last name and first name, or initials), verbatim, identifiers excluded. */
  identity: string
  /** Every identifier value the row shows (IPP, clinical trial identifier), verbatim, a placeholder for a missing one ("-") excluded. */
  identifiers: string[]
  signals: SignalsCell
  /** The data collection, or null when the property is not displayed. */
  dataCollection: DataCollectionCell | null
  /** The next event, or null when the property is not displayed. */
  nextEvent: NextEventCell | null
  /** The full value of each active program, verbatim, or null when the property is not displayed. */
  programs: string[] | null
  /** The full value of each module expected from the programs, verbatim, or null when the property is not displayed. */
  modules: string[] | null
  /** The whole text the row shows, verbatim. */
  text: string
}

/** What the list shows in place of rows, normalised from what it says. */
export type SignalsListEmptyKind =
  /** None of the practitioner's patients is under remote monitoring. */
  | 'no monitored patient'
  /** The list could not be loaded. */
  | 'load failure'
  /** No patient matches the search or the criteria. */
  | 'no match'
  | 'other'

/** The Signals list as shown (rows loaded so far). */
export interface SignalsListView {
  /** Rows loaded so far, in display order. */
  rows: SignalsListRow[]
  /** The total number of monitored patients the list states, or null when it states none. */
  total: number | null
  /** The state shown instead of rows, or null when none. */
  emptyState: {
    kind: SignalsListEmptyKind
    /** Its whole text, verbatim. */
    text: string
    /** Whether it offers to retry. */
    retryOffered: boolean
    /** Whether it offers to remove every criterion in one action. */
    clearCriteriaOffered: boolean
  } | null
  /** The optional properties the rows display, in display order. */
  displayed: SignalsListProperty[]
  /** Whether a pagination control is shown. */
  paginationControl: boolean
}

/** Practitioner-app verbs about the Signals list. */
export interface PractitionerSignalsList {
  /** Opens the Signals list through the "Signals" entry of the main navigation. */
  openSignalsList(): Promise<void>
  /** Reads the open Signals list, rows loaded so far. */
  signalsList(): Promise<SignalsListView>
  /** Scrolls the open Signals list to the end of what is loaded once. */
  scrollSignalsList(): Promise<BatchLoad>
  /** In the open Signals list, opens the patient whose row shows the identifier `identifier` exactly (scrolling to its row when needed). */
  openPatientFromSignalsList(identifier: string): Promise<void>
  /** The optional properties the display configuration of the open list offers, each with whether it is shown, in the order offered. */
  signalsListDisplayOptions(): Promise<{ property: SignalsListProperty; shown: boolean }[]>
  /** Through the display configuration of the open list, shows (true) or hides (false) the optional property `property`. */
  showSignalsListProperty(property: SignalsListProperty, shown: boolean): Promise<void>
  /** Through the display configuration of the open list, resets the display to its default. */
  resetSignalsListDisplay(): Promise<void>
  /** Whether any control of the open list (display configuration, column or row menus) offers to hide the signals of the latest answers. */
  signalsHideOffered(): Promise<boolean>
}
