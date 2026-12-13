import type { SignalsListProperty } from './practitioner-signals-list'

/*
 * Practitioner-app verbs about narrowing and ordering the open Signals list (T119, T120): its free-text search, its criteria and its
 * sort. What the list then shows is read with `signalsList` (practitioner-signals-list.ts). Days are yyyy-mm-dd whatever the screen's own
 * format. Every verb waits until the list has settled.
 */

/** A choice of the next-event criterion (T120). */
export type NextEventChoice = 'today' | 'tomorrow' | 'next 7 days' | 'next 30 days' | 'nothing coming' | { day: string }

/** A criterion of the list with the values chosen in it (values within one criterion are alternatives, T120). */
export type SignalsListCriterion =
  | { kind: 'data collection'; values: ('everything satisfied' | 'something missing')[] }
  | { kind: 'next event'; values: NextEventChoice[] }
  /** Programs by name, among those the criterion offers. */
  | { kind: 'program'; values: string[] }
  /** Modules by name, among those the criterion offers. */
  | { kind: 'module'; values: string[] }

/** What the list can be sorted on: an optional property, or one always displayed. */
export type SignalsListSortKey = SignalsListProperty | 'identity' | 'identifiers' | 'signals'

/** Practitioner-app verbs about the search, criteria and sort of the Signals list. */
export interface PractitionerSignalsListCriteria {
  /** Types `query` in the search bar of the open list, replacing its content, and submits it. */
  searchSignalsList(query: string): Promise<void>
  /** Types `query` in the search bar of the open list, replacing its content, without submitting it (no Enter, no search button). */
  typeSignalsListSearch(query: string): Promise<void>
  /** Clears the search of the open list (its clear control). */
  clearSignalsListSearch(): Promise<void>
  /**
   * Sets the criterion `criterion.kind` of the open list to exactly the values given (the values chosen before in that criterion are
   * replaced); the other criteria are kept.
   */
  filterSignalsList(criterion: SignalsListCriterion): Promise<void>
  /** Removes the criterion `kind` alone, through its own remove control among the active criteria. */
  removeSignalsListCriterion(kind: SignalsListCriterion['kind']): Promise<void>
  /** Removes every criterion in one action (the action the list offers for it, in the toolbar or in its "no match" state). */
  removeAllSignalsListCriteria(): Promise<void>
  /** The search text ('' when empty) and the active criteria the open list shows (tags, chips), verbatim. */
  signalsListCriteria(): Promise<{ query: string; activeCriteria: string[] }>
  /** Sorts the open list on `key` with one gesture (from an unsorted state, or from a sort on another key). */
  sortSignalsList(key: SignalsListSortKey): Promise<void>
  /** Reverses the direction of the sort in force (one more gesture on the same key). */
  reverseSignalsListSort(): Promise<void>
}
