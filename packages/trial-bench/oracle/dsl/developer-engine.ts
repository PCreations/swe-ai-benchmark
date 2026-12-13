/*
 * Developer reads of what the scheduling engine holds for one patient (T082-T090): the control points it placed on the patient's
 * timeline and the captures it computed from them. No screen shows them as such (the agenda shows control points from T090, the
 * Journal pending questionnaires from T092): these reads go through the inspection the product offers developers (an operation
 * documented in OPERATIONS.md, or a read-only look at what the engine stored), change nothing, and are found by the patient's clinical
 * trial identifier. Each read first waits until the engine has finished processing every change already made (an activation, an
 * event added, corrected, cancelled or rescheduled, a move of the test clock), for at most 30 seconds, then reads.
 *
 * Days are yyyy-mm-dd calendar days of the patient's timeline (the days events are posed on); times of day are HH:MM (24-hour).
 * Names are the library's names (Program Template, scenario, Module), verbatim; ids are the ids the library holds, verbatim.
 */

/** A request of a placed control point, with its window as the engine resolved it for this patient. */
export interface PlacedRequest {
  /** Name of the Module it requests. */
  module: string
  /** The day its window opens. */
  opensOn: string
  /** The time of day it opens at (HH:MM, read in the Program Template's time zone), or null when it opens at no time of day. */
  openingTime: string | null
  /** The instant it opens (ISO 8601, any offset) when it opens at a time of day, else null. */
  opensAt: string | null
  /**
   * The day its window closes, as the engine resolved it now: the closing day of an offset closing, the day of the anchor event, or, for
   * a closing at the next occurrence, the day that next opening comes (or the day its bound gives); null when it has no closing date yet.
   */
  closesOn: string | null
  /** The time of day it closes at (HH:MM), or null when its closing is a day with no time of day. */
  closingTime: string | null
}

/** A control point the engine placed on the patient's timeline. */
export interface PlacedControlPoint {
  /** Name of the Program Template of the program it comes from. */
  program: string
  /** Name of the scenario that places it. */
  scenario: string
  /** The control point's id as the library holds it (every repeat of a periodic step carries the same id). */
  controlPoint: string
  /** Its occurrence name, or null when it has none. */
  occurrenceName: string | null
  /** Its control point date. */
  date: string
  /** Its requests, in the order the Program Template declares them. */
  requests: PlacedRequest[]
}

/** A capture: one occurrence of a request for the patient, as the engine holds it. */
export interface EngineCapture {
  /** Name of the scenario that places its control point. */
  scenario: string
  /** The id of its control point, as the library holds it. */
  controlPoint: string
  /** The occurrence name of its control point, or null. */
  occurrenceName: string | null
  /** The control point date it is owed for. */
  controlPointDate: string
  /** Name of the Module it requests. */
  module: string
  /** Its status, verbatim as the engine holds it (e.g. "PENDING", "SENT", "RECEIVED", "EXPIRED", "MISSED", "CANCELED"). */
  status: string
  /** The day its window closes now, or null when it has no closing date. */
  closesOn: string | null
  /** How the answer it received is recorded: on time or late; null when it received none. */
  answer: 'on time' | 'late' | null
}

/** Developer reads of the scheduling engine. */
export interface DeveloperEngine {
  /** Every control point the engine placed for the patient with this clinical trial identifier, every program and scenario included, in date order. */
  patientControlPoints(trialIdentifier: string): Promise<PlacedControlPoint[]>
  /** Every capture the engine holds for the patient with this clinical trial identifier, whatever its status, in control point date order. */
  patientCaptures(trialIdentifier: string): Promise<EngineCapture[]>
}
