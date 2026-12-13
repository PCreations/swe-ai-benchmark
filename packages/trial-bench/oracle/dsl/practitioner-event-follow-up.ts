import type { Refusal } from './common'
import type { EventRef } from './practitioner-agenda-events'

/*
 * Practitioner-app verbs about what a gesture on a patient event does to the follow-up it anchors: deleting an event (T097, T100) and
 * reviewing the impacts of a correction of its day (T099). Same conventions as practitioner-agenda-events.ts: the event inspector is in
 * read mode before each gesture starts; days are yyyy-mm-dd whatever the screen's own format.
 */

/** A group of the delete confirmation's follow-up list: the questionnaires of one control point that will no longer be sent. */
export interface DeletionFollowUpGroup {
  /** How the group names its control point, verbatim. */
  controlPoint: string
  /** The count it states, or null when it states none. */
  count: number | null
  /** The questionnaires it names, verbatim, in order; empty when it names none. */
  questionnaires: string[]
}

/** The delete confirmation, as shown. */
export interface EventDeletionConfirmationView {
  /** Its title, verbatim. */
  title: string
  /** Its whole text outside the follow-up list (what deleting implies, a statement that no upcoming questionnaire will be stopped...), verbatim. */
  text: string
  /** The follow-up list, one entry per control point group, in order; empty when it lists none. */
  followUp: DeletionFollowUpGroup[]
  /** Label of the action that confirms, verbatim. */
  confirmLabel: string
  /** Whether it offers a way to abandon it (Cancel, Back, close). */
  canAbandon: boolean
}

/** A refusal of the deletion, as shown in place of (or after) the confirmation. */
export interface EventDeletionRefusalView {
  /** What it says about why the event is not deleted, verbatim. */
  message: string
  /** Whether it offers to cancel the event instead (an action leading to the cancellation of the same event). */
  cancelInsteadOffered: boolean
}

/** An impact of a correction on the patient's questionnaires, normalised whatever its wording. */
export type CorrectionImpactKind =
  /** A questionnaire that will be sent (opened to the patient) as soon as the correction is saved. */
  | 'sent immediately'
  /** A questionnaire that will be withdrawn (no longer sent, or no longer open to the patient). */
  | 'withdrawn'
  /** A questionnaire that will be moved to another day. */
  | 'moved'
  /** A questionnaire whose window is already entirely past and that will not be sent. */
  | 'not sent'
  | 'other'

/** The confirmation listing the impacts of a correction before it is saved (T099). */
export interface CorrectionImpactsView {
  /** Its title, verbatim. */
  title: string
  /** Its whole text outside the impacts list, verbatim. */
  text: string
  /** Each impact it lists, in order: its kind and its text, verbatim. */
  impacts: { kind: CorrectionImpactKind; text: string }[]
  /** Label of the action that confirms, verbatim. */
  confirmLabel: string
}

/** Practitioner-app verbs about the follow-up of a patient event. */
export interface PractitionerEventFollowUp {
  /** In the read-mode inspector, opens the "more actions" menu and picks Delete; waits until what follows is shown (a confirmation, a refusal). */
  startDeletingEvent(): Promise<void>
  /** Reads the delete confirmation, or null when none is shown. */
  eventDeletion(): Promise<EventDeletionConfirmationView | null>
  /**
   * Triggers the delete confirmation's confirm action. Returns null when the event was deleted (it left the agenda), otherwise the message
   * shown about why not, verbatim ('' when nothing is said).
   */
  confirmEventDeletion(): Promise<Refusal>
  /** Abandons the delete confirmation through its own cancel, back or close control. */
  abandonEventDeletion(): Promise<void>
  /** Reads the refusal of a deletion shown, or null when none is shown. */
  deletionRefusal(): Promise<EventDeletionRefusalView | null>
  /** On a refused deletion, triggers the offer to cancel the event instead. */
  cancelInsteadOfDeleting(): Promise<void>
  /**
   * Reads, bypassing the screens, with this browser's practitioner session, the follow-up the deletion of the event `event` of the patient
   * a record address (as `retainPatientRecordAddress` or `unknownPatientRecordAddress` give it) names would stop, the way the delete
   * confirmation requests it: the rejection error (null when accepted) and the groups returned (null when rejected).
   */
  requestEventFollowUp(recordAddress: string, event: EventRef): Promise<{ error: string | null; followUp: { controlPoint: string; count: number }[] | null }>

  /**
   * In edit mode, triggers the apply action (also when it is disabled) and answers nothing that follows: the correction is either applied
   * straight away (the inspector back in read mode), or held behind the impacts confirmation, or refused (edit mode stays open with its message).
   */
  triggerEventEditApply(): Promise<void>
  /** Reads the impacts confirmation of a correction, or null when none is shown. */
  correctionImpacts(): Promise<CorrectionImpactsView | null>
  /** Confirms the impacts confirmation. Returns null when the correction was applied (the inspector back in read mode), otherwise the message shown, verbatim ('' when nothing is said). */
  confirmCorrectionImpacts(): Promise<Refusal>
  /** Leaves the impacts confirmation through its own go-back control, back to edit mode, without saving. */
  goBackFromCorrectionImpacts(): Promise<void>
}
