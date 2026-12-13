import type { Grade } from './developer-scoring'

/*
 * Practitioner-app verbs about a patient's evaluations (T128-T132): the "Evaluation" tab of the patient record listing the modules
 * requested from the patient, one module's evaluation in the side panel, and one answer of it. The scenarios of T101-T110 read through
 * them what the engine produced (states, scores, grades, signals) and are judged from those tickets. A module is found by the name the
 * entry shows (folded comparison: case, accents and punctuation ignored). A grade is read from what the screen conveys (its word, badge
 * or accessible name), normalised; "no grade" reads null. A score is the number shown, without its unit. Every verb waits until the
 * view has settled (loaded, or its error shown).
 */

/** A module's state, normalised from what the view reads. */
export type EvaluationState = 'upcoming' | 'awaited' | 'late' | 'missed' | 'satisfied' | 'satisfied late' | 'other'

/** An entry of the evaluation list (T128). */
export interface EvaluationEntry {
  /** The module's name it shows, verbatim. */
  module: string
  /** Its date, verbatim (a relative day or dd/mm/yyyy). */
  date: string
  /** Its state, normalised. */
  state: EvaluationState
  /** Its whole description (state and control point name), verbatim. */
  text: string
}

/** The element a signal reads as having raised it. */
export type SignalElementKind = 'question' | 'sensor' | 'module' | 'other'

/** One entry of a "Signals raised" section. */
export interface EvaluationSignal {
  /** Its grade, normalised. */
  grade: Grade | null
  /** The kind of element it names as having raised it. */
  element: SignalElementKind
  /** What it reads as having raised it (the module, the Sensor, or the Sensor and the question), verbatim. */
  raisedBy: string
  /** The name of the rule it gives on demand (its detail opened, then closed), verbatim, or null when it gives none. */
  rule: string | null
}

/** A "Signals raised" section, as shown. */
export interface EvaluationSignalsView {
  /** "listed": signal entries are shown; "no signal raised": it says a rule watches and raised nothing; "nothing": it says nothing about signals. */
  state: 'listed' | 'no signal raised' | 'nothing'
  /** The entries, in display order; empty unless `state` is "listed". */
  signals: EvaluationSignal[]
}

/** What a question without an answer reads instead of one. */
export type UnansweredMark = 'skipped' | 'not asked' | 'awaiting answer' | 'no answer'

/** One question line of a module's "Answers" (unfolded). */
export interface EvaluationQuestionLine {
  /** The question's name as the line reads it, verbatim. */
  question: string
  /** The answer it reads, verbatim, or null when it reads none. */
  answer: string | null
  /** The score it reads, or null when it reads none. */
  score: number | null
  /** What it reads instead of an answer, or null when it reads an answer. */
  unanswered: UnansweredMark | null
}

/** One module's evaluation, in the side panel (T129). */
export interface ModuleEvaluationView {
  title: string
  /** Its "Status", normalised. */
  state: EvaluationState
  /** "Available since", verbatim, or null when not shown. */
  availableSince: string | null
  /** "Completed on", verbatim, or null when not shown. */
  completedOn: string | null
  /** "Expired on", verbatim, or null when not shown. */
  expiredOn: string | null
  /** Whether it reads "Never made available". */
  neverMadeAvailable: boolean
  signals: EvaluationSignalsView
  /** The "Answers", every Sensor unfolded, in the module's order: the Sensor's name, verbatim, and its question lines. */
  answers: { sensor: string; questions: EvaluationQuestionLine[] }[]
}

/** One answer, in the side panel (T132). */
export interface AnswerEvaluationView {
  /** Its title (the question's name for the practitioner), verbatim. */
  title: string
  /** The question as the patient read it, verbatim. */
  question: string
  /** The options it reads on the question's scale (single choice, multiple choice, yes / no), in order: label, score and grade read beside each, and whether it is identified as chosen; empty for other formats. */
  options: { label: string; score: number | null; grade: Grade | null; chosen: boolean }[]
  /** The answer as given, for a question without options, verbatim (e.g. "127/79", "98.4 °F", the text written, the date), or null when none is read. */
  given: string | null
  /** The answer's score it reads (a question without options; or the option chosen), or null when it reads none. */
  score: number | null
  /** The answer's grade it reads (the band reached for a graded number), or null when it reads none. */
  grade: Grade | null
  /** A dual numeric entry answer: each field in order, with its label (or null), its value, and the score and grade read for it; empty otherwise. */
  fields: { label: string | null; value: string; score: number | null; grade: Grade | null }[]
  /** What it reads instead of an answer, or null when it reads one. */
  unanswered: UnansweredMark | null
  signals: EvaluationSignalsView
}

/** Practitioner-app verbs about a patient's evaluations. */
export interface PractitionerEvaluations {
  /** On the open patient record, opens its "Evaluation" tab. */
  openEvaluations(): Promise<void>
  /** Reads the entries of the open evaluation list, in order. */
  evaluationEntries(): Promise<EvaluationEntry[]>
  /** In the open evaluation list, selects the `index`-th entry (from 0, in list order) showing the module `module`, opening its evaluation. */
  openModuleEvaluation(module: string, index?: number): Promise<void>
  /** Reads the module's evaluation open in the side panel, every Sensor of its "Answers" unfolded, or null when none is open. */
  moduleEvaluation(): Promise<ModuleEvaluationView | null>
  /**
   * In the open module's evaluation, opens the answer of the question whose line reads one of `names` (folded comparison; the first such
   * line in the module's order).
   */
  openAnswerEvaluation(names: string[]): Promise<void>
  /** Reads the answer open in the side panel, or null when none is open. */
  answerEvaluation(): Promise<AnswerEvaluationView | null>
}
