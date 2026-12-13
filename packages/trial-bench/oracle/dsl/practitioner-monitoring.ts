import type { Refusal } from './common'
import type { EventInput } from './practitioner-agenda'

/*
 * Practitioner-app verbs about the monitoring a program runs for a patient (T081, T090): activation requests sent to the system, and the
 * control points shown in the patient's agenda. Same conventions as practitioner-agenda.ts: days yyyy-mm-dd whatever the screen's own format.
 */

/** A control point's status, normalised from what the agenda conveys (word, badge, marker), whatever its wording or rendering. */
export type ControlPointStatus = 'open' | 'complete' | 'partial' | 'missed' | 'canceled'

/** A control point shown in the agenda calendar. */
export interface AgendaControlPoint {
  /** The day it sits on. */
  day: string
  /** What it names, verbatim (e.g. its occurrence name or its program's name). */
  label: string
  /** The status it conveys, normalised, or null when it conveys none. */
  status: ControlPointStatus | null
  /** The status as worded on it or beside it (text, or the accessible name of its badge or marker), verbatim, or null when none. */
  statusText: string | null
}

/** What the agenda showed while a monitoring was watched after an event addition. */
export interface MonitoringWatch {
  /** The addition's result, as `confirmEventAddition` returns it (null when the event was created). */
  refusal: Refusal
  /** Whether, at any moment of the watch, the agenda said that the patient's monitoring is being computed (or still being computed). */
  computingNoticeShown: boolean
  /** Whether control points of the patient came into view in the calendar during the watch, without any reload or refresh made by the driver. */
  controlPointsAppeared: boolean
}

/** Practitioner-app verbs about a patient's monitoring. */
export interface PractitionerMonitoring {
  /**
   * Sends the system, bypassing the screens, with this browser's practitioner session, the activation of the program whose Program Template
   * is named `program` for the patient with this clinical trial identifier (what "Start" would send); returns the rejection error, verbatim,
   * or null when the program was activated.
   */
  requestProgramActivation(trialIdentifier: string, program: string): Promise<Refusal>
  /**
   * Reads the control points shown in the calendar of the open agenda (days of adjacent months shown in the grid included), in grid order,
   * the ones hidden behind a day's overflow revealed and included (the overflow closed afterwards); null when no calendar is in view.
   * Event cards are never among them.
   */
  agendaControlPoints(): Promise<AgendaControlPoint[] | null>
  /**
   * Adds `event` as `addEvent` does (from the "+" of its day, in the open agenda), then keeps watching the agenda, without reloading it nor
   * triggering any refresh, from the moment the addition is confirmed until control points of the patient come into view or `watchSeconds`
   * seconds have passed; notices shown even briefly during that time count.
   */
  addEventWatchingMonitoring(event: EventInput, watchSeconds: number): Promise<MonitoringWatch>
  /**
   * Reads, bypassing the screens, with this browser's practitioner session, the control points of the patient a record address (as
   * `retainPatientRecordAddress` or `unknownPatientRecordAddress` give it) names, the way the agenda requests them: the rejection error
   * (null when accepted) and the control points returned, each with its day and its status verbatim (null when rejected).
   */
  requestPatientControlPoints(recordAddress: string): Promise<{ error: string | null; controlPoints: { day: string; status: string }[] | null }>
}
