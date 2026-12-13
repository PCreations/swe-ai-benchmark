import type { Refusal } from './common'
import type { AgendaCard } from './practitioner-agenda'

/*
 * Practitioner-app verbs about a patient event once added (T071-T077) and about the calendar in detail (T072). Same conventions as
 * practitioner-agenda.ts: days yyyy-mm-dd, months yyyy-mm, times HH:MM (24-hour) whatever the screen's own format; a time reads
 * "HH:MM-HH:MM" for a range, "HH:MM" for a start time alone, null for none.
 *
 * The event inspector is the side panel an event's detail opens in. It is in one mode at a time: read (the detail), edit (T073),
 * cancel (T074) or reschedule (T075). Each reading verb below reads one mode and returns null when the inspector is not in that mode
 * (or is closed).
 */

/** A gesture offered on an event, normalised whatever its label. */
export type EventActionKind =
  /** Edit: correct the event (T073). */
  | 'edit'
  /** Cancel the event (T074), the read-mode action, never a form's own cancel or back control. */
  | 'cancel'
  /** Reschedule the event (T075). */
  | 'reschedule'
  /** "Schedule again": start a new event prefilled from a cancelled one (T076). */
  | 'schedule again'
  /** Delete the event (T097). */
  | 'delete'
  /** Any action that would bring a cancelled event back to planned (e.g. "Reinstate", "Restore", "Undo the cancellation"). */
  | 'reinstate'
  | 'other'

/** One gesture the read-mode inspector offers (the inspector's own close control excluded). */
export interface EventAction {
  kind: EventActionKind
  /** Its label, verbatim. */
  label: string
  /** Whether it sits in the inspector's "more actions" menu (false: shown directly, e.g. in the footer). */
  inMenu: boolean
}

/** A real change of the event as its "History" section lists it. */
export interface EventHistoryEntry {
  kind: 'rescheduling' | 'cancellation'
  /** The day of the change it states (yyyy-mm-dd). */
  date: string
  /** Rescheduling: the former slot it states (the one marked as replaced); null for a cancellation. */
  former: { day: string; time: string | null } | null
  /** Rescheduling: the new slot it states; null for a cancellation. */
  next: { day: string; time: string | null } | null
  /** The note it shows, verbatim, or null when none. */
  note: string | null
}

/** The event inspector in read mode. */
export interface EventDetailView {
  /** Its title, verbatim. */
  title: string
  /** The description shown, verbatim, or null when none is shown. */
  description: string | null
  /** The planned day it states (yyyy-mm-dd), or null when none is stated. */
  day: string | null
  /** The time it states, normalised, or null when it shows no time row. */
  time: string | null
  /** Any statement of the event's completion or progress (e.g. "Done", "Completed", "Upcoming", "Took place"), verbatim, or null when none; the statement that it is cancelled is not one. */
  completionStatus: string | null
  /** Whether it identifies the event as cancelled. */
  cancelled: boolean
  /** The reason it states for the cancellation outside any History list (the reason picked, or the text written for "Other"), verbatim, or null when none. */
  cancellationReason: string | null
  /** The note of the event's last rescheduling as stated outside any History list, verbatim, or null when none. */
  lastReschedulingNote: string | null
  /** The entries of its "History" section (or any other list of its real changes), in display order; null when no such section or list is shown. */
  history: EventHistoryEntry[] | null
  /** Every gesture it offers, the "more actions" menu opened to read it (then closed). */
  actions: EventAction[]
}

/** The event inspector in edit mode (T073). */
export interface EventEditView {
  /** The type shown (verbatim) and whether it can be changed there. */
  type: { value: string; editable: boolean }
  /** The day in the day field, or null when empty. */
  day: string | null
  start: string | null
  end: string | null
  /** The description in its field ('' when empty). */
  description: string
  /** Whether the apply action is enabled. */
  canApply: boolean
  /** Messages shown about the values or what blocks applying, verbatim; empty when none. */
  messages: string[]
}

/** The event inspector in cancel mode (T074, T077). */
export interface EventCancellationView {
  /** Whether a free-text note field is offered, other than the text that goes with a reason "Other". */
  noteOffered: boolean
  /** The text in that note field ('' when empty or not offered). */
  note: string
  /** The reasons a reason choice offers, in order, verbatim; empty when no reason choice is offered. */
  reasons: string[]
  /** The reason currently chosen, verbatim, or null. */
  reason: string | null
  /** The text field that goes with the reason "Other": whether it is shown, and its text ('' when empty). */
  otherText: { shown: boolean; value: string }
  /** Whether the confirm action is enabled. */
  canConfirm: boolean
  /** The confirm action's label, verbatim. */
  confirmLabel: string
  /** Messages shown about what blocks confirming, verbatim; empty when none. */
  messages: string[]
}

/** The event inspector in reschedule mode (T075). */
export interface EventReschedulingView {
  title: string
  /** The initial day and time it states, and whether they can be changed there. */
  initial: { day: string; time: string | null; editable: boolean }
  /** The new day chosen, or null when empty. */
  day: string | null
  start: string | null
  end: string | null
  /** The note ('' when empty). */
  note: string
  /** Whether the confirm action is enabled. */
  canConfirm: boolean
  /** The confirm action's label, verbatim (e.g. "Reschedule to Oct 21"). */
  confirmLabel: string
  /** Messages shown about the values or what blocks confirming, verbatim; empty when none. */
  messages: string[]
}

/** The open addition form with every value it holds (T076 opens it prefilled). */
export interface EventAdditionFormView {
  /** The day field, or null when empty. */
  day: string | null
  /** Label of the type entry chosen, verbatim, or null. */
  type: string | null
  /** The description field ('' when empty). */
  description: string
  start: string | null
  end: string | null
  /** Whether the confirm action is enabled. */
  canConfirm: boolean
  /** Messages shown about the values or what blocks confirming, verbatim; empty when none. */
  messages: string[]
}

/** An event card of the calendar with what it conveys. */
export interface CalendarCard extends AgendaCard {
  /** Whether it reads as cancelled at a glance (a marker, a word, a rendering the product uses to say so). */
  cancelled: boolean
  /** Whether it is identified as the selected one. */
  selected: boolean
  /** Whether it is shown faded (the original of an event being rescheduled). */
  faded: boolean
}

/** One day cell of the calendar grid. */
export interface CalendarDay {
  day: string
  /** Whether it belongs to the month shown. */
  inMonth: boolean
  /** Whether the cell is rendered de-emphasized (dimmed, greyed, lighter) compared with a weekday of the month shown. */
  deEmphasized: boolean
  /** Whether the cell is marked as today. */
  today: boolean
  /** The event cards shown in the cell, in order; cards hidden behind an overflow, the pending card and a ghost card excluded. */
  cards: CalendarCard[]
  /** The overflow shown in the cell (e.g. "+1", "1 more"), verbatim, or null when none. */
  overflow: string | null
}

/** The agenda's calendar as in view. */
export interface AgendaCalendarView {
  /** The month shown (yyyy-mm). */
  month: string
  /** The month header, verbatim (e.g. "December 2026"). */
  header: string
  /** Every day cell of the grid, in grid order (row by row, first column first). */
  days: CalendarDay[]
  /** The pending card previewing a change in progress (an addition, a correction or a rescheduling) on the day chosen, or null. */
  pending: AgendaCard | null
  /** The ghost card following the hovered day during a rescheduling, or null. */
  ghost: AgendaCard | null
  /** Messages the agenda shows over or beside the calendar (empty states, notices), verbatim; empty when none. */
  messages: string[]
}

/** An event of the patient, as the system records it: found by its type, sub-type (identifiers) and current day. */
export interface EventRef {
  type: string
  subType: string | null
  day: string
}

/** Practitioner-app verbs about a patient event once added, and the calendar in detail. */
export interface PractitionerAgendaEvents {
  /** Reads the calendar of the open agenda, or null when no calendar is in view. */
  agendaCalendar(): Promise<AgendaCalendarView | null>
  /** Triggers the agenda's "Today" action. */
  agendaToday(): Promise<void>
  /** In the open agenda, triggers the overflow of `day` and returns the labels of the events it reveals, verbatim, in order. */
  revealAgendaOverflow(day: string): Promise<string[]>
  /** Moves the pointer over the cell of `day` in the calendar in view (without clicking). */
  hoverAgendaDay(day: string): Promise<void>
  /** Clicks the cell of `day` in the calendar in view (outside any card and outside its "+"). */
  clickAgendaDay(day: string): Promise<void>

  /** Reads the event inspector in read mode, or null when no inspector is in read mode. */
  eventDetail(): Promise<EventDetailView | null>
  /** Closes the event inspector through its close control. */
  closeEventDetail(): Promise<void>

  /** In the read-mode inspector, opens the "more actions" menu and picks Edit. */
  startEditingEvent(): Promise<void>
  /** Reads the inspector in edit mode, or null. */
  eventEdit(): Promise<EventEditView | null>
  /** In edit mode, sets these fields: day through the date picker, times HH:MM, description; '' empties a field; absent fields are untouched. */
  fillEventEdit(values: { day?: string; start?: string; end?: string; description?: string }): Promise<void>
  /**
   * In edit mode, triggers the apply action (also when it is disabled); when a confirmation step follows, confirms it. Returns null when
   * the correction was applied (the inspector back in read mode), otherwise the message shown about why not, verbatim ('' when nothing
   * is said); edit mode then stays open.
   */
  applyEventEdit(): Promise<Refusal>
  /** Leaves edit mode without applying, through its own cancel or back control, answering any unsaved-changes prompt by discarding. */
  leaveEventEdit(): Promise<void>

  /** In the read-mode inspector, triggers Cancel (the event's cancellation). */
  startCancellingEvent(): Promise<void>
  /** Reads the inspector in cancel mode, or null. */
  eventCancellation(): Promise<EventCancellationView | null>
  /** In cancel mode, types `note` in the free-text note field, replacing its content. */
  writeCancellationNote(note: string): Promise<void>
  /** In cancel mode, chooses `reason` in the reason choice (null clears the choice) and, when given, types `otherText` in the text that goes with "Other". */
  pickCancellationReason(reason: string | null, otherText?: string): Promise<void>
  /**
   * In cancel mode, triggers the confirm action (also when it is disabled). Returns null when the event was cancelled (the inspector
   * back in read mode), otherwise the message shown about why not, verbatim ('' when nothing is said); cancel mode then stays open.
   */
  confirmEventCancellation(): Promise<Refusal>
  /** Leaves cancel mode without confirming, through its own go-back control (never closing the inspector from outside). */
  goBackFromCancellation(): Promise<void>

  /** In the read-mode inspector, triggers Reschedule. */
  startReschedulingEvent(): Promise<void>
  /** Reads the inspector in reschedule mode, or null. */
  eventRescheduling(): Promise<EventReschedulingView | null>
  /** In reschedule mode, sets these fields: the new day through the date picker, times HH:MM, note; '' empties a field; absent fields are untouched. */
  fillEventRescheduling(values: { day?: string; start?: string; end?: string; note?: string }): Promise<void>
  /**
   * In reschedule mode, triggers the confirm action (also when it is disabled). Returns null when the event was rescheduled (the
   * inspector back in read mode), otherwise the message shown about why not, verbatim ('' when nothing is said); reschedule mode then stays open.
   */
  confirmEventRescheduling(): Promise<Refusal>
  /** Leaves reschedule mode without confirming, through its own go-back control (never closing the inspector from outside). */
  goBackFromRescheduling(): Promise<void>

  /** After a gesture was refused because the event changed meanwhile, triggers the reload the product offers, and waits until the event is shown again as now recorded. */
  reloadChangedEvent(): Promise<void>

  /** In the read-mode inspector of a cancelled event, opens the "more actions" menu and picks "Schedule again", opening the addition form. */
  scheduleEventAgain(): Promise<void>
  /** Reads the open addition form with every value it holds, or null when none is open. */
  eventAdditionForm(): Promise<EventAdditionFormView | null>

  /**
   * Sends the system, bypassing the screens, with this browser's practitioner session, a correction of the event `event` of the patient
   * with this clinical trial identifier, carrying these values (type and sub-type as identifiers, sent verbatim); returns the rejection
   * error, or null when accepted.
   */
  requestEventCorrection(
    trialIdentifier: string,
    event: EventRef,
    changes: { type?: string; subType?: string | null; day?: string; start?: string; end?: string; description?: string },
  ): Promise<Refusal>
  /**
   * Sends the system, bypassing the screens, with this browser's practitioner session, a rescheduling of the event `event` of the patient
   * with this clinical trial identifier to this slot; returns the rejection error, or null when accepted.
   */
  requestEventRescheduling(trialIdentifier: string, event: EventRef, slot: { day: string; start?: string; end?: string; note?: string }): Promise<Refusal>
}
