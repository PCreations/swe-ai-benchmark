import type { Grade } from './developer-scoring'

/*
 * Practitioner-app verbs about the signal emissions shown in a patient's agenda calendar (T139) and the detail of an emission (T140).
 * Days are yyyy-mm-dd, as in practitioner-agenda.ts. A grade is normalised from what the screen conveys (its word, badge or accessible
 * name); "no grade" reads null. Every verb waits until the view has settled (loaded, or its error shown).
 */

/** A signal card of the agenda calendar (T139). */
export interface AgendaSignalCard {
  /** The day it sits on (yyyy-mm-dd). */
  day: string
  /** Its title, verbatim. */
  title: string
  /** The grade it names, normalised, or null when it names none. */
  grade: Grade | null
  /** The whole text it shows, verbatim. */
  text: string
}

/** What one item of a day cell is. */
export type AgendaItemKind = 'signal' | 'event' | 'note' | 'control point' | 'other'

/** One day cell of the calendar as shown before its overflow is triggered (T139). */
export interface AgendaDayItems {
  /** The items it shows, in display order (signal cards, event cards, note cards, control points), those behind its overflow excluded: what each is, its grade (signal cards; null otherwise), and its text verbatim. */
  items: { kind: AgendaItemKind; grade: Grade | null; text: string }[]
  /** The overflow it shows (e.g. "+3", "3 more"), verbatim, or null when none. */
  overflow: string | null
}

/** One signal of an emission's detail (T140). */
export interface EmissionSignal {
  /** The question it names, verbatim. */
  question: string
  /** Its grade, normalised. */
  grade: Grade | null
  /** The patient's answer it reads, verbatim, or null when it reads none. */
  answer: string | null
  /** Its whole text, verbatim. */
  text: string
}

/** The detail of a signal emission (T140). */
export interface EmissionDetailView {
  /** The date it reads for the emission, verbatim, or null when it reads none. */
  date: string | null
  /** The request it reads the answer followed, verbatim, or null when it reads none. */
  request: string | null
  /** Its graded signals, in display order. */
  signals: EmissionSignal[]
  /** The patient's free-text messages it reads apart from the graded signals, each verbatim. */
  messages: string[]
  /** The names of the rules it reads as having emitted the signals, verbatim. */
  rules: string[]
  /** The error it shows in place of the signals, verbatim, or null when none. */
  error: string | null
  /** Its whole text, verbatim. */
  text: string
}

/** Practitioner-app verbs about the signal emissions of a patient's agenda. */
export interface PractitionerAgendaEmissions {
  /**
   * The signal cards of the calendar of the open agenda (days of adjacent months shown in the grid included), in grid order, those hidden
   * behind a day's overflow revealed and included (the overflow closed afterwards); null when no calendar is in view.
   */
  agendaSignalCards(): Promise<AgendaSignalCard[] | null>
  /** What the cell of `day` in the calendar in view shows before its overflow is triggered, or null when the day is not in view. */
  agendaDayItems(day: string): Promise<AgendaDayItems | null>
  /** In the open agenda (at the month of `day`), selects the `index`-th signal card (from 0, in display order) of `day`, opening the emission's detail. */
  openAgendaSignalCard(day: string, index?: number): Promise<void>
  /** Reads the emission's detail shown, or null when none is shown. */
  emissionDetail(): Promise<EmissionDetailView | null>
}
