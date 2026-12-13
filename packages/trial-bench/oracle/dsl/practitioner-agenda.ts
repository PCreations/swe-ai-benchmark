import type { Refusal } from './common'

/*
 * Practitioner-app verbs about a patient's agenda (T069, T070). Days are yyyy-mm-dd, months yyyy-mm, times HH:MM (24-hour),
 * whatever the screen's own format; a card's time reads "HH:MM-HH:MM" for a range, "HH:MM" for a start time alone, null for none.
 */

/** A card of the agenda calendar, as shown. */
export interface AgendaCard {
  /** The day it sits on (yyyy-mm-dd). */
  day: string
  /** What it names, verbatim (the event type's label, or its sub-type's label). */
  label: string
  /** Its time, normalised (see above), or null when it shows none. */
  time: string | null
}

/** The open agenda. */
export interface AgendaView {
  /** The month the calendar shows (yyyy-mm). */
  month: string
  /** Every event card shown in the grid (days of adjacent months included), the pending card excluded. */
  cards: AgendaCard[]
  /** The pending (preview) card of an addition in progress, or null when none is shown. */
  pending: AgendaCard | null
}

/** The event type picker of the open addition. */
export interface EventTypePickerView {
  /** Every group it lists, in order; a list without headings reads as one group with a null heading. */
  groups: {
    /** The heading shown, verbatim, or null. */
    heading: string | null
    /** Whether the heading itself can be chosen as an entry. */
    headingChoosable: boolean
    /** Labels of the entries that can be chosen under it, in order, verbatim. */
    entries: string[]
  }[]
}

/** The open event addition, as shown. */
export interface EventAdditionView {
  /** The day in the day field (yyyy-mm-dd), or null when empty. */
  day: string | null
  /** Whether the day can be changed. */
  dayEditable: boolean
  /** Label of the type entry chosen, verbatim, or null. */
  type: string | null
  /** Whether the confirm action is enabled. */
  canConfirm: boolean
  /** Messages shown about the values or what blocks the confirmation, verbatim; empty when none. */
  messages: string[]
}

/** An event to add through the screens. */
export interface EventInput {
  /** yyyy-mm-dd */
  day: string
  /** The label of the type entry to choose, as the picker shows it (e.g. "Treatment infusion"). */
  type: string
  start?: string
  end?: string
  description?: string
}

/** A patient event as the system records it (read bypassing the screens). */
export interface RecordedPatientEvent {
  /** Type and sub-type, as the referential's identifiers (e.g. "cure", "treatment-infusion"). */
  type: string
  subType: string | null
  day: string
  start: string | null
  end: string | null
  description: string | null
}

/** Practitioner-app verbs about a patient's agenda. */
export interface PractitionerAgenda {
  /** On the open patient record, opens the patient's agenda. */
  openAgenda(): Promise<void>
  /** Reads the open agenda. */
  agenda(): Promise<AgendaView>
  /** Moves the open agenda to `month` (yyyy-mm) with its previous / next month navigation. */
  showAgendaMonth(month: string): Promise<void>
  /** Moves the agenda to the month of `day`, hovers that day's cell and triggers its "+", opening the addition. */
  startAddingEvent(day: string): Promise<void>
  /** Reads the open addition, or null when none is open. */
  eventAddition(): Promise<EventAdditionView | null>
  /**
   * In the open addition, opens the type picker and, when `query` is not '', types it in the picker's search (replacing its content);
   * reads what it proposes then. The picker stays open.
   */
  searchEventTypes(query: string): Promise<EventTypePickerView>
  /** In the open addition, opens the type picker (searching `entry` when it offers a search) and chooses the entry shown with exactly this label. */
  chooseEventType(entry: string): Promise<void>
  /** In the open addition, sets these fields: day through the date picker (yyyy-mm-dd), times HH:MM, description; '' empties a field; absent fields are untouched. */
  fillEvent(values: { day?: string; start?: string; end?: string; description?: string }): Promise<void>
  /**
   * Triggers the addition's confirm action (also when it is disabled). Returns null when the event was created (the addition closed),
   * otherwise the message shown about what blocks it, verbatim ('' when nothing is said); the addition then stays open.
   */
  confirmEventAddition(): Promise<Refusal>
  /** Leaves the open addition without confirming, through its own cancel or close control, answering any unsaved-changes prompt by discarding. */
  leaveEventAddition(): Promise<void>
  /** Starts the addition from the "+" of `event.day`, chooses the type entry, fills the given times and description, and confirms; returns as `confirmEventAddition`. */
  addEvent(event: EventInput): Promise<Refusal>
  /** In the open agenda (at the month of `day`), selects the card on `day` reading `label`. */
  openAgendaEvent(day: string, label: string): Promise<void>
  /** The title of the event detail shown beside the calendar, verbatim, or null when none is shown. */
  eventDetailTitle(): Promise<string | null>
  /** Reads, bypassing the screens, with this browser's practitioner session, the events recorded on the patient with this clinical trial identifier. */
  requestPatientEvents(trialIdentifier: string): Promise<RecordedPatientEvent[]>
  /**
   * Sends the system, bypassing the screens, with this browser's practitioner session, the addition of an event to the patient with this
   * clinical trial identifier (type and sub-type as identifiers, sent verbatim); returns the rejection error, or null when accepted.
   */
  requestEventAddition(
    trialIdentifier: string,
    event: { type: string; subType: string | null; day: string; start?: string; end?: string; description?: string },
  ): Promise<Refusal>
}
