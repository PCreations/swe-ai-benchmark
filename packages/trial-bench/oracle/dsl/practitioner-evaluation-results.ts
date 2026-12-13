import type { Grade } from './developer-scoring'
import type { EvaluationSignalsView } from './practitioner-evaluations'
import type { EvaluationAnswerLine } from './practitioner-evaluation-panel'

/*
 * Practitioner-app verbs completing practitioner-evaluations.ts and practitioner-evaluation-panel.ts for T131-T134: one sensor's result in
 * the side panel (T131), what the view of one answer reads beyond `AnswerEvaluationView` and its links (T132), and the "Display" menu of
 * the evaluation list (T133). Same conventions: a module, a Sensor or a question is named by the name it shows (folded comparison: case,
 * accents and punctuation ignored), a grade is normalised from what the screen conveys ("no grade" reads null), a score is the number
 * shown without its unit, and every verb waits until the view has settled (loaded, or its error shown). The side panel's kind, title and
 * back arrow are read with `evaluationSidePanel` (kind "sensor" for a sensor's result, "answer" for an answer).
 */

/** One question line of a sensor's result (T131): as a module's answer line, with the score it reads. */
export interface SensorResultLine extends EvaluationAnswerLine {
  /** The answer's score the line reads, or null when it reads none. */
  score: number | null
}

/** A sensor's result, in the side panel (T131). */
export interface SensorResultView {
  /** Its title (the Sensor's name for the practitioner), verbatim. */
  title: string
  /** What its "Module" link reads, verbatim, or null when it shows none. */
  module: string | null
  /** Its "Completed on", verbatim ("-" when it reads no completion), or null when not shown. */
  completedOn: string | null
  /**
   * Its "Score": "score" when it reads a score (`value` the number read), "no score computed" when it states that no score was computed,
   * "none" when it says nothing about a score (no "Score" shown).
   */
  score: { state: 'score' | 'no score computed' | 'none'; value: number | null }
  /** Its "Signals raised" (by the Sensor and by its questions), as a module's evaluation reads them. */
  signals: EvaluationSignalsView
  /** The whole text of each entry of its "Signals raised", verbatim, in display order (rule and grade on demand not included); empty when none. */
  signalTexts: string[]
  /** Its "Answers", one line per question, in order. */
  answers: SensorResultLine[]
}

/** What the view of one answer (T132) reads beyond `AnswerEvaluationView`. */
export interface AnswerEvaluationDetail {
  /** What its "Sensor" link reads, verbatim, or null when it shows none. */
  sensor: string | null
  /** What its "Module" link reads, verbatim, or null when it shows none. */
  module: string | null
  /** Its "Completed on", verbatim, or null when not shown. */
  completedOn: string | null
  /** The bands it reads after a number graded by bands, in display order: each band's text verbatim, its grade, and whether it is identified as the band reached; empty when it reads none. */
  bands: { text: string; grade: Grade | null; reached: boolean }[]
  /** The whole text of each entry of its "Signals raised", verbatim, in display order; empty when none. */
  signalTexts: string[]
  /** The whole text of its "Answer" section, verbatim (options, the answer as given, score, unit, grade, bands, whatever it shows). */
  answerText: string
}

/** The "Display" menu of the evaluation list (T133). */
export interface EvaluationDisplayView {
  /** Whether the menu is offered. */
  offered: boolean
  /** What "Display" reads at a glance, verbatim ('' when not offered). */
  text: string
  /** How many modules it states are hidden, or null when it states no number. */
  hiddenCount: number | null
  /** Its switches, the menu opened to read them (then closed), in order: the module each names, verbatim, and whether it is on; empty when not offered. */
  switches: { module: string; on: boolean }[]
}

/** Practitioner-app verbs about a sensor's result, an answer's links and the "Display" menu of the evaluation list. */
export interface PractitionerEvaluationResults {
  /** In the module's evaluation open in the side panel, selects the row of the Sensor `sensor`, opening its result (T131). */
  openSensorResult(sensor: string): Promise<void>
  /** Reads the sensor's result open in the side panel, or null when none is open. */
  sensorResult(): Promise<SensorResultView | null>
  /** In the sensor's result open in the side panel, follows its "Module" link. */
  openSensorResultModule(): Promise<void>
  /** In the sensor's result open in the side panel, opens the answer from the line of the question reading one of `names` (the first such line). */
  openAnswerFromSensorResult(names: string[]): Promise<void>
  /** Reads what the answer open in the side panel reads beyond `answerEvaluation`, or null when none is open. */
  answerEvaluationDetail(): Promise<AnswerEvaluationDetail | null>
  /** In the answer open in the side panel, follows its "Sensor" link. */
  openAnswerSensor(): Promise<void>
  /** In the answer open in the side panel, follows its "Module" link. */
  openAnswerModule(): Promise<void>
  /**
   * A value of the same form as `retainSidePanelAddress` gives, naming the sensor's result or the answer the side panel reads (T131, T132),
   * as the app requests it from the system; `requestSidePanelContent` requests what it names.
   */
  retainSidePanelResultAddress(): Promise<string>
  /** Reads the "Display" menu of the open evaluation list. */
  evaluationDisplay(): Promise<EvaluationDisplayView>
  /** Through the "Display" menu of the open evaluation list, turns the switch of the module `module` on (`shown` true) or off, then closes the menu. */
  showEvaluationModule(module: string, shown: boolean): Promise<void>
}
