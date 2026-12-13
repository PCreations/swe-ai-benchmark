import type { Grade } from './developer-scoring'

/*
 * Practitioner-app verbs about the grade criterion of the open Signals list (T121): keeping only the patients whose latest answers (T116)
 * emitted a signal of one of the chosen grades. It combines with the other criteria and the search of practitioner-signals-list-criteria.ts;
 * what the list then shows is read with `signalsList`. A grade is read from what the screen conveys (its word, badge or accessible name),
 * normalised. Every verb waits until the list has settled.
 */

/** Practitioner-app verbs about the grade criterion of the Signals list. */
export interface PractitionerSignalsListGrades {
  /**
   * The grades the grade criterion of the open list offers to choose from, normalised, in the order offered (its choice opened to read
   * them, then closed without choosing anything); empty when the criterion offers none or is not offered at all.
   */
  signalsListGradeChoices(): Promise<Grade[]>
  /**
   * Sets the grade criterion of the open list to exactly the grades given (grades chosen before in it are replaced); the other criteria
   * and the search are kept.
   */
  filterSignalsListOnGrades(grades: Grade[]): Promise<void>
}
