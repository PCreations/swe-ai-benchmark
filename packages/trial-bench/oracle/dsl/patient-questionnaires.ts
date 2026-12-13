import type { Refusal } from './common'

/*
 * Patient-app verbs answering a pending questionnaire as a whole (the Journal, T092, the start, T093, the questions, T094, and the
 * submission, T095), used by the engine scenarios (T082-T090) that observe the questionnaires open to the patient or need an answer given. The questionnaire is found in the Journal by the
 * name it shows, which is the requested Module's name (folded comparison: case, accents and punctuation ignored); when several pending
 * questionnaires show that name, the first one listed is taken. A "valid answer" is, for each question the sequence presents: the first
 * option of a single or multiple choice, "yes" for a yes / no, a value inside the bounds (the lower bound, or 1 when none) for a numeric
 * value and each field of a dual numeric entry, "Nothing to report" for a free text, the day of today for a date; never a special answer,
 * never a skip.
 */
export interface PatientQuestionnaires {
  /**
   * In this browser's signed-in patient app, opens the Journal (T092) and returns the names of the questionnaires it lists as waiting for an
   * answer, verbatim, in the order listed, one entry per questionnaire listed (two pending questionnaires of the same Module give two entries);
   * empty when it lists none.
   */
  pendingQuestionnaires(): Promise<string[]>
  /**
   * In this browser's signed-in patient app, opens the Journal, starts the pending questionnaire named `questionnaire` and gives every
   * question a valid answer up to the last one, where it stops without sending (the "Send my answers" screen stays open).
   */
  prepareAnswers(questionnaire: string): Promise<void>
  /**
   * On the open last question of a questionnaire, triggers "Send my answers" and waits until the page has settled; returns null when the
   * Confirmation screen was reached, otherwise the message shown about why the answers were not taken, verbatim ('' when nothing is said).
   */
  sendPreparedAnswers(): Promise<Refusal>
  /** `prepareAnswers(questionnaire)` then `sendPreparedAnswers()`; returns as the latter. */
  answerQuestionnaire(questionnaire: string): Promise<Refusal>
}
