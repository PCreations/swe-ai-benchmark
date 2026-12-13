import type { Refusal } from './common'

/*
 * Developer operations on how a patient's answers are scored and graded (T103-T107): no screen, no application release. Every verb goes
 * through the operation the product reserves to developers and returns the rejection it reports (verbatim), or null when it went through.
 * A Sensor is named by its library name, a question by its id inside that Sensor (e.g. "severity"), an option by its stored value
 * (e.g. "frequently", "yes"). What these settings do to a patient's answer is read on the evaluation screens (practitioner-evaluations.ts).
 */

/** A grade, as the engine gives it; "no grade" is null wherever a grade is read or set. */
export type Grade = 'NONE' | 'NORMAL' | 'MODERATE' | 'SEVERE' | 'EXTREME' | 'INFO'

/** A Sensor's weighted-sum scoring rule (T103). */
export interface WeightedSumRuleInput {
  /** The weight of each question, by question id. */
  weights: { question: string; weight: number }[]
  /** The declared range of the total, bounds included. */
  range: { min: number; max: number }
}

/** One entry of a set of answers to a Sensor: the option chosen (its stored value), or the status of a question without an answer. */
export type SensorAnswerInput = { question: string; value: string } | { question: string; status: 'skipped' | 'not asked' }

/** The outcome of scoring a set of answers to a Sensor (T103). */
export interface SensorScoreOutcome {
  /** The refusal the operation reports, verbatim, or null when it returned a score. */
  error: string | null
  /** The total score, or null when refused (or when the operation returned no total). */
  total: number | null
  /** The declared range the outcome states, or null when it states none. */
  range: { min: number; max: number } | null
  /**
   * Each question's contribution as the outcome records it, by question id: the score it counts (before weighting, null when it carries
   * none) and its status; null when refused.
   */
  questions: { question: string; score: number | null; status: 'answered' | 'skipped' | 'not asked' }[] | null
}

/** A grade band of a numeric value question, or of one field of a dual numeric entry question (bounds included). */
export interface GradeBandInput {
  min: number
  max: number
  grade: Grade
}

/** Developer operations on scores and grades. */
export interface DeveloperScoring {
  /** Declares (or replaces) the weighted-sum scoring rule of the Sensor named `sensor` (T103). */
  provisionWeightedSumRule(sensor: string, rule: WeightedSumRuleInput): Promise<Refusal>
  /**
   * Asks the library, through the operation consumers use (T103), for the score of this set of answers to the Sensor named `sensor`, with
   * its weighted-sum rule. Every question of the Sensor named in `answers` is passed as given; nothing is added.
   */
  scoreSensorAnswers(sensor: string, answers: SensorAnswerInput[]): Promise<SensorScoreOutcome>
  /**
   * Sets the score of each option of the single choice, multiple choice or yes / no question `question` of the Sensor named `sensor` (T104):
   * each entry names an option by its stored value ("yes" / "no" for a yes / no question); an option given null, or absent from `scores`,
   * is left without a score. `statusScores`, when given, declares the score a skipped or a not-asked question carries; absent, it declares
   * none.
   */
  setOptionScores(
    sensor: string,
    question: string,
    scores: { value: string; score: number | null }[],
    statusScores?: { skipped?: number; notAsked?: number },
  ): Promise<Refusal>
  /**
   * Sets the grade of each option of the single choice, multiple choice or yes / no question `question` (T105), each option named by its
   * stored value; an option given null, or absent, is left with no grade. The options' scores are set beforehand (`setOptionScores`).
   */
  setOptionGrades(sensor: string, question: string, grades: { value: string; grade: Grade | null }[]): Promise<Refusal>
  /** Sets the grade a filled answer and the grade an answer not filled carry, on the free text or date question `question` (T105, T107); null leaves that case with no grade. */
  setFilledGrades(sensor: string, question: string, grades: { filled: Grade | null; notFilled: Grade | null }): Promise<Refusal>
  /**
   * Adds one grade band to the numeric value question `question` (T106), or, for a dual numeric entry question, to its field `field`
   * (0 the first, 1 the second); the bands already set are kept.
   */
  addGradeBand(sensor: string, question: string, band: GradeBandInput, field?: 0 | 1): Promise<Refusal>
}
