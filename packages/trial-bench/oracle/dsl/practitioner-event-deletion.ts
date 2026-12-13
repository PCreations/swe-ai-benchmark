/*
 * Practitioner-app verb about what the delete confirmation of a patient event says (T100, T102), read by meaning rather than by wording:
 * the tickets state what it says, not how.
 */

/** What the open delete confirmation states, whatever its words. */
export interface EventDeletionNotices {
  /** Whether it says that deleting will stop no upcoming questionnaire. */
  statesNothingStopped: boolean
  /** Whether it says that the answers already received from the patient are kept (stay in use). */
  statesAnswersKept: boolean
}

/** Practitioner-app verb about the delete confirmation's statements. */
export interface PractitionerEventDeletion {
  /** Reads what the delete confirmation shown states, or null when none is shown. */
  eventDeletionNotices(): Promise<EventDeletionNotices | null>
}
