import type { Grade } from './developer-scoring'
import type { EvaluationState, UnansweredMark } from './practitioner-evaluations'

/*
 * Practitioner-app verbs completing practitioner-evaluations.ts for T128-T130: what the "Evaluation" tab of the patient record says in
 * place of entries, which entry is selected, the side panel and its way back, the request block and the answers of a module's evaluation
 * (T129), the control point a module is expected for (T130), and the requests the panel makes, sent bypassing the screens to check a
 * refusal the tickets state. Same conventions as practitioner-evaluations.ts: a module is named by the name it shows (folded comparison),
 * a grade is normalised from what the screen conveys, and every verb waits until the view has settled (loaded, or its error shown).
 */

/** What the evaluation list says in place of entries, normalised from what it says. */
export type EvaluationListNoticeKind =
  /** No module is available to the patient yet. */
  | 'no module available'
  /** The evaluations are unavailable (they could not be read). */
  | 'unavailable'
  | 'other'

/** What the side panel shows. */
export type EvaluationPanelKind = 'module' | 'control point' | 'sensor' | 'answer' | 'error' | 'other'

/** The side panel, as shown. */
export interface EvaluationSidePanel {
  kind: EvaluationPanelKind
  /** Its title, verbatim ('' when none). */
  title: string
  /** Whether it offers a way back (its back arrow). */
  backOffered: boolean
  /** The error it shows, verbatim, or null when none. */
  error: string | null
}

/** One question line of a module's "Answers" (its Sensor unfolded), as T129 reads it. */
export interface EvaluationAnswerLine {
  /** The question's name as the line reads it, verbatim. */
  question: string
  /** The whole text of the line, verbatim (answer, score, unit, grade, whatever it shows). */
  text: string
  /** The grade the line reads for the answer, normalised, or null when it reads none. */
  grade: Grade | null
  /** What it reads instead of an answer, or null when it reads an answer. */
  unanswered: UnansweredMark | null
  /** The signal marks (dots) the line itself carries, one per mark, each with the grade it conveys (null when it conveys none); empty when none. */
  marks: (Grade | null)[]
}

/** One Sensor of a module's "Answers", as T129 reads it. */
export interface EvaluationSensorSection {
  /** The Sensor's name as it reads it, verbatim. */
  sensor: string
  /** Whether it reads as not asked (its condition left it out). */
  notAsked: boolean
  /** The signal marks (dots) its own row carries, one per mark, each with the grade it conveys (null when none); empty when none. */
  marks: (Grade | null)[]
  /** Its question lines, the Sensor unfolded by the driver when needed, in order; empty when it shows none (not asked). */
  questions: EvaluationAnswerLine[]
}

/** What a module's evaluation in the side panel reads beyond `ModuleEvaluationView` (T129). */
export interface ModuleEvaluationDetail {
  /** "Due on", verbatim, or null when not shown. */
  dueOn: string | null
  /** "Expected for" (the control point), verbatim, or null when not shown. */
  expectedFor: string | null
  /** "Opens on", verbatim, or null when not shown. */
  opensOn: string | null
  /** The whole text of each entry of its "Signals raised", verbatim, in display order (rule and grade on demand not included); empty when none. */
  signalTexts: string[]
  /** Its "Answers", Sensor by Sensor, in display order. */
  sensors: EvaluationSensorSection[]
}

/** A module's card in a control point's view (T130). */
export interface ControlPointCard {
  /** The module's name it reads, verbatim. */
  module: string
  /** Its state, normalised. */
  state: EvaluationState
  /** Its "Completed on", verbatim ("-" when it reads no completion), or null when not shown. */
  completedOn: string | null
  /** What it says about signals: how many it raised ("count", with the number read), that none was raised, or nothing at all. */
  signals: { state: 'count' | 'no signal raised' | 'nothing'; count: number | null }
}

/** A control point in the side panel (T130). */
export interface ControlPointPanelView {
  /** Its title, verbatim. */
  title: string
  /** Its "Due on", verbatim, or null when not shown. */
  dueOn: string | null
  /** Its "Anchor", verbatim, or null when not shown. */
  anchor: string | null
  /** Its "Program", verbatim, or null when not shown. */
  program: string | null
  /** Its module cards, in display order. */
  cards: ControlPointCard[]
}

/** Practitioner-app verbs about the evaluation list's notices, the side panel, and its requests. */
export interface PractitionerEvaluationPanel {
  /** What the open evaluation list says in place of entries, with its whole text verbatim, or null when it says nothing of the kind. */
  evaluationListNotice(): Promise<{ kind: EvaluationListNoticeKind; text: string } | null>
  /**
   * On the open patient record, opens its "Evaluation" tab and watches it from that moment until it has settled; returns every notice it
   * showed in place of entries along the way, however briefly, in order (empty when none).
   */
  openEvaluationsWatching(): Promise<{ noticesSeen: EvaluationListNoticeKind[] }>
  /** The position (from 0, in list order) of the entry the open evaluation list identifies as selected, or null when none is. */
  selectedEvaluationEntry(): Promise<number | null>
  /** The side panel as shown, or null when none is open. */
  evaluationSidePanel(): Promise<EvaluationSidePanel | null>
  /** Reads what the module's evaluation open in the side panel reads beyond `moduleEvaluation`, every Sensor unfolded; null when none is open. */
  moduleEvaluationDetail(): Promise<ModuleEvaluationDetail | null>
  /** Whether the question lines of the Sensor `sensor` (folded comparison) are shown in the open module's evaluation, as it stands (nothing unfolded by the driver). */
  sensorAnswersShown(sensor: string): Promise<boolean>
  /** Folds or unfolds the answers of the Sensor `sensor` in the open module's evaluation with one gesture on its fold control. */
  toggleSensorAnswers(sensor: string): Promise<void>
  /** In the open module's evaluation, follows its "Expected for" link. */
  openExpectedFor(): Promise<void>
  /** Reads the control point open in the side panel, or null when none is open. */
  controlPointPanel(): Promise<ControlPointPanelView | null>
  /** In the open control point, selects the card of the module `module`, opening its evaluation. */
  openControlPointModule(module: string): Promise<void>
  /** Triggers the back arrow of the side panel once. */
  goBackInSidePanel(): Promise<void>
  /** An opaque value naming what the side panel reads (a module's evaluation or a control point), as the app requests it from the system. */
  retainSidePanelAddress(): Promise<string>
  /** A value of the same form as `retainSidePanelAddress` gives for what the side panel reads, naming something that does not exist. */
  unknownSidePanelAddress(): Promise<string>
  /**
   * Requests, bypassing the screens, with this browser's practitioner session, what a retained side panel address names, the way the side
   * panel requests it: the rejection error, verbatim (null when accepted), and whether content was returned.
   */
  requestSidePanelContent(address: string): Promise<{ error: string | null; returned: boolean }>
  /**
   * Requests, bypassing the screens, with this browser's practitioner session, the evaluations of the patient a record address (as
   * `retainPatientRecordAddress` or `unknownPatientRecordAddress` give it) names, the way the "Evaluation" tab requests them: the rejection
   * error, verbatim (null when accepted), and the number of entries returned (null when rejected).
   */
  requestPatientEvaluations(recordAddress: string): Promise<{ error: string | null; entries: number | null }>
}
