import type { Refusal } from './common'

/*
 * Practitioner-app verbs about the notes of a patient's record (T135-T138): adding a note from the record ("Add to record"), editing it,
 * reading its versions, retracting it, and reading the notes in the patient's agenda. A note is found by its current text (folded
 * comparison: case, accents and punctuation ignored; the first note, in display order, whose text holds the one given). Days are
 * yyyy-mm-dd, as in practitioner-agenda.ts. What a note gives only on demand (a menu, a popover, an expanded detail) is revealed and
 * closed again by the driver. Every verb waits until the view has settled.
 */

/** A gesture a note offers, normalised whatever its label. */
export type NoteActionKind =
  /** Edit the note's text (T136). */
  | 'edit'
  /** Retract the note (T137). */
  | 'retract'
  /** Any action that would delete the note. */
  | 'delete'
  /** Any action that would bring a retracted note back (e.g. "Restore", "Undo the retraction"). */
  | 'restore'
  | 'other'

/** A note as the record (or the detail opened from the agenda) shows it. */
export interface NoteView {
  /** Its text, verbatim. */
  text: string
  /** Its signature (its author, named as the note names them), verbatim. */
  author: string
  /** The day and time it states it was saved, verbatim. */
  savedAt: string
  /** What it states about its being edited: by whom and when, each verbatim; null when it does not read as edited. */
  edited: { by: string; at: string } | null
  /** What it states about its retraction: who retracted it, when and why, each verbatim; null when it does not read as retracted. */
  retracted: { by: string; at: string; reason: string } | null
  /** Every gesture it offers, its menu opened to read them (then closed). */
  actions: NoteActionKind[]
}

/** One version of a note, as its history shows it. */
export interface NoteVersion {
  /** Its text, verbatim. */
  text: string
  /** Its author, verbatim. */
  author: string
  /** Its moment, verbatim. */
  at: string
  /** The words the history marks as changed from the version before it (added, removed), or null when it marks none (the first version). */
  changes: { added: string[]; removed: string[] } | null
}

/** What happened when an edit of a note was saved. */
export interface NoteEditOutcome {
  /** The message shown when the edit was not saved, verbatim ('' when nothing is said); null when it was saved (the editor closed). */
  refusal: Refusal
  /** The text of the note's latest version the app shows along with the refusal, verbatim, or null when it shows none. */
  latestShown: string | null
  /** The text the practitioner wrote, as the app keeps it after the refusal (in the editor or beside it), verbatim, or null when not kept. */
  keptText: string | null
}

/** What happened when a retraction was confirmed. */
export interface NoteRetractionOutcome {
  /** Whether the retraction went through (the note now reads as retracted, the retraction closed). */
  retracted: boolean
  /** The message shown when it did not go through, verbatim ('' when nothing is said), or null when none. */
  message: string | null
  /** The text of a version of the note the app shows instead of retracting (another practitioner's newer version), verbatim, or null when none. */
  versionShown: string | null
}

/** A note card of the agenda calendar (T138). */
export interface AgendaNoteCard {
  /** The day it sits on (yyyy-mm-dd). */
  day: string
  /** The whole text it shows at a glance, verbatim (its text or an excerpt, its signature, its time, a retracted mark, whatever it shows). */
  text: string
  /** Whether it reads as retracted at a glance (a marker, a word, a rendering the product uses to say so). */
  retracted: boolean
}

/** A note's detail opened from the agenda (T138). */
export interface AgendaNoteDetail extends NoteView {
  /** The texts of its previous versions it lets reach (the driver follows the way it offers to them), in the order shown; null when it offers no way to reach them. */
  previousVersions: string[] | null
}

/** Practitioner-app verbs about a patient's notes. */
export interface PractitionerNotes {
  /** On the open patient record, triggers "Add to record", opening a new note. */
  startAddingNote(): Promise<void>
  /** In the note being written (or edited), replaces its text with `text` ('' empties it). */
  writeNote(text: string): Promise<void>
  /** Triggers the save of the note being written (also when it is disabled); returns null when it was saved (the note closed), otherwise the message shown, verbatim ('' when nothing is said). */
  saveNote(): Promise<Refusal>
  /** `startAddingNote`, `writeNote(text)`, then `saveNote`; returns as the latter. */
  addNote(text: string): Promise<Refusal>
  /** The notes the open patient record shows, in display order. */
  recordNotes(): Promise<NoteView[]>
  /** In the open patient record, starts editing the note whose text holds `text` (its edit gesture). */
  startEditingNote(text: string): Promise<void>
  /** Triggers the save of the note being edited (also when it is disabled), answering nothing else. */
  saveNoteEdit(): Promise<NoteEditOutcome>
  /** In the open patient record, opens the history of the note whose text holds `text` and reads its versions, in the order shown (then closes it); null when it offers no history. */
  noteHistory(text: string): Promise<NoteVersion[] | null>
  /** In the open patient record, triggers "Retract" on the note whose text holds `text`. */
  startRetractingNote(text: string): Promise<void>
  /** In the open retraction, chooses `reason` among the reasons offered (null clears the choice) and, when given, writes `written` as the reason that goes with "Other". */
  chooseRetractionReason(reason: 'Patient error' | 'Duplicate' | 'Other' | null, written?: string): Promise<void>
  /** In the open retraction, triggers its confirmation (also when it is disabled). */
  confirmNoteRetraction(): Promise<NoteRetractionOutcome>
  /**
   * Sends the system, bypassing the screens, with this browser's practitioner session, the addition of a note with this text to the record
   * a record address (as `retainPatientRecordAddress` gives it) names, the way "Add to record" sends it; returns the rejection error, verbatim,
   * or null when accepted.
   */
  requestNoteAddition(recordAddress: string, text: string): Promise<Refusal>
  /**
   * The note cards of the calendar of the open agenda (days of adjacent months shown in the grid included), in grid order, those hidden
   * behind a day's overflow revealed and included (the overflow closed afterwards); null when no calendar is in view.
   */
  agendaNoteCards(): Promise<AgendaNoteCard[] | null>
  /** In the open agenda (at the month of `day`), selects the note card on `day` whose text holds `text`, opening its detail. */
  openAgendaNote(day: string, text: string): Promise<void>
  /** Reads the note's detail opened from the agenda, or null when none is shown. */
  agendaNoteDetail(): Promise<AgendaNoteDetail | null>
}
