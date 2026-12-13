import type { Refusal } from './common'

/*
 * Patient-app verbs about one questionnaire in detail (T092-T096): the Journal's cards, the Introduction, the question screens, the send,
 * the exit confirmation, and the requests sent bypassing the screens that check the refusals T092 states. A questionnaire is found in the
 * Journal as in patient-questionnaires.ts: by the name it shows (the requested Module's name, folded comparison: case, accents and
 * punctuation ignored), the first one listed when several show that name. Every verb acts in this browser's patient app and waits until
 * the page has settled. Days are yyyy-mm-dd whatever the screen's own format.
 */

/** Where the patient is in the questionnaire flow, as recognised by what the screen shows. */
export type QuestionnaireScreenKind =
  /** The Journal (the patient's space, listing the questionnaires waiting for an answer). */
  | 'journal'
  /** The Introduction screen describing a questionnaire before it is started or resumed. */
  | 'introduction'
  /** A question of the sequence (its counter, its wording and its input). */
  | 'question'
  /** The exit confirmation asked when a question screen is closed (T096), shown over the question. */
  | 'exit confirmation'
  /** The Confirmation screen reached once the answers were sent (T095). */
  | 'confirmation'
  /** A screen or state saying the questionnaire can no longer be answered: no longer available, closed, expired or already completed. */
  | 'no longer available'
  | 'other'

/** What the patient currently sees of the questionnaire flow. */
export interface QuestionnaireScreen {
  screen: QuestionnaireScreenKind
  /** Main message or explanation shown on the screen, verbatim, or null. */
  message: string | null
  /** Labels of the actions offered on the screen (buttons and links of the screen itself, the app's navigation excluded), verbatim. */
  actions: string[]
}

/** A questionnaire card of the Journal, as shown. */
export interface JournalCard {
  /** The questionnaire's name, verbatim. */
  name: string
  /** The deadline it states (a date, a time, a relative wording such as "Due today"), verbatim, or null when it states none. */
  deadline: string | null
  /** Whether it shows the "Grace period" indication (the words, folded comparison). */
  gracePeriod: boolean
  /** Whether it shows a progress indicator (an answering in progress: a bar, a fraction, a percentage, an "In progress" wording). */
  inProgress: boolean
  /** Whether it can be opened (it is a link or button leading to the questionnaire). */
  openable: boolean
}

/** The Introduction screen of a questionnaire. */
export interface QuestionnaireIntroductionView {
  /** Its title, verbatim. */
  title: string
  /** Labels of the actions it offers (start, resume, back...), verbatim. */
  actions: string[]
  /** Whether it shows a banner or notice saying the questionnaire is in its grace period (past its on-time deadline). */
  graceBanner: boolean
  /** The number of questions it says are already answered and the total it gives, or null when it states none. */
  progress: { answered: number; total: number } | null
  /** Notices it shows besides its description (e.g. that a previous session expired), verbatim; empty when none. */
  notices: string[]
}

/** An option of a question (a choice, a yes / no option, a special answer), as shown. */
export interface QuestionOption {
  /** Its label, verbatim. */
  label: string
  /** Whether it reads as selected. */
  selected: boolean
}

/** A question screen of the sequence, as shown. */
export interface QuestionScreenView {
  /** The progress counter, verbatim (e.g. "Question 3b/12"), or null when none is shown. */
  counter: string | null
  /** The question's wording, verbatim. */
  wording: string
  /** The options of a single choice, multiple choice or yes / no question, in order, special answers excluded; empty for other formats. */
  options: QuestionOption[]
  /** The special answers offered (e.g. "Not measured"), in order; empty when none. */
  specialAnswers: QuestionOption[]
  /** The input fields of a numeric value (one), dual numeric entry (two), free text or date question, in order: label shown (or null), value held ('' when empty; dates yyyy-mm-dd), unit shown beside it (or null). */
  fields: { label: string | null; value: string; unit: string | null }[]
  /** The character counter of a free text with a maximum length: its text verbatim (e.g. "12 / 200") and whether it shows an error state; null when none. */
  textCounter: { text: string; error: boolean } | null
  /** Inline error messages shown about the answer, verbatim; empty when none. */
  errors: string[]
  /** The primary action ("Next", or "Send my answers" on the last question): its label verbatim and whether it can be triggered. */
  primary: { label: string; enabled: boolean }
  /** The "Skip" action: whether it can be triggered; null when it is not shown. */
  skip: { enabled: boolean } | null
}

/** An answer to give on the open question, the way a patient gives it. */
export type QuestionAnswer =
  /** Single choice or yes / no: clicks the option with this label (folded comparison). */
  | { choose: string }
  /** Multiple choice: clicks the option with this label once (toggling it). */
  | { toggle: string }
  /** Clicks the special answer with this label (e.g. "Not measured"). */
  | { special: string }
  /**
   * Numeric value, dual numeric entry or date: types these values in the input fields, in order, replacing their content (numbers as
   * written, e.g. "99.1"; dates yyyy-mm-dd entered through the field's own means).
   */
  | { values: string[] }
  /** Free text: empties the field, then types this text keystroke by keystroke, as a patient would (input the field refuses is not forced in). */
  | { text: string }

/** The exit confirmation, as shown. */
export interface ExitConfirmationView {
  /** Its whole text, verbatim. */
  text: string
  /** Labels of the choices it offers, verbatim (e.g. "Leave", "Continue questionnaire"). */
  choices: string[]
}

/** Patient-app verbs about one questionnaire in detail. */
export interface PatientQuestionnaireSession {
  /** Opens the Journal and reads its questionnaire cards, in the order listed. */
  journalCards(): Promise<JournalCard[]>
  /** Opens the Journal and opens the card of the pending questionnaire named `questionnaire`. */
  openJournalCard(questionnaire: string): Promise<void>
  /**
   * Opens the Journal and retains the pending questionnaire named `questionnaire` as an opaque value another browser can use: the address
   * its card leads to (the questionnaire's own address), plus whatever this app's requests use to designate it and a valid answer set
   * (patient-questionnaires.ts) as this app would send it. Leaves the browser on the Journal.
   */
  retainQuestionnaire(questionnaire: string): Promise<string>
  /** Opens the address of a retained questionnaire directly in this browser, as a patient opening a link, and waits until the page has settled. */
  openQuestionnaireAt(retained: string): Promise<void>
  /** What the patient currently sees of the questionnaire flow. */
  questionnaireScreen(): Promise<QuestionnaireScreen>

  /** Reads the Introduction screen, or null when it is not shown. */
  questionnaireIntroduction(): Promise<QuestionnaireIntroductionView | null>
  /** On the Introduction, triggers its action that starts or resumes answering ("Start questionnaire" or "Resume questionnaire", whichever it offers). */
  startFromIntroduction(): Promise<void>
  /** On the Introduction, goes back through its own back or close control (never a browser back navigation). */
  leaveIntroduction(): Promise<void>

  /** Reads the question screen shown, or null when none is shown (an exit confirmation over it does not hide it). */
  questionScreen(): Promise<QuestionScreenView | null>
  /** On the open question, gives `answer` without navigating. */
  answerQuestion(answer: QuestionAnswer): Promise<void>
  /** On the open question, triggers the primary action when it reads "Next" (also when it is disabled). */
  nextQuestion(): Promise<void>
  /** On the open question, goes back through the screen's own previous or back control (never a browser back navigation). */
  previousQuestion(): Promise<void>
  /** On the open question, triggers "Skip". */
  skipQuestion(): Promise<void>
  /** On the open question, triggers the screen's own close control (never a browser back navigation). */
  closeQuestionScreen(): Promise<void>
  /** Reads the exit confirmation, or null when it is not shown. */
  exitConfirmation(): Promise<ExitConfirmationView | null>
  /** Answers the exit confirmation: its "Leave" choice, its "Continue questionnaire" choice, or a click outside it. */
  answerExitConfirmation(choice: 'leave' | 'continue' | 'outside'): Promise<void>

  /**
   * On the open last question, triggers "Send my answers" while this browser holds the submission's response back for about two seconds
   * (as a slow network would), watching the action meanwhile. Returns as `sendPreparedAnswers`, and whether the action showed a loading
   * state at any moment (a busy indicator, a spinner, a "sending" wording, or a busy marker).
   */
  sendAnswersWatching(): Promise<{ refusal: Refusal; loadingShown: boolean }>
  /**
   * On the open last question, triggers "Send my answers" while this browser is offline (its requests fail as with no network), then
   * restores the network. Returns null when the Confirmation screen was reached, otherwise the message shown, verbatim ('' when nothing is said).
   */
  sendAnswersOffline(): Promise<Refusal>
  /**
   * On the open last question, triggers "Send my answers", then triggers it again while the first submission is in flight (its response
   * held back by this browser for about two seconds). Returns as `sendPreparedAnswers`, once the page has settled.
   */
  sendAnswersClickingTwice(): Promise<Refusal>
  /**
   * On the open last question, triggers "Send my answers" while this browser loses the submission's response: the request reaches the server,
   * which handles it, but this browser receives a network failure in its place (other requests unaffected). Returns as `sendPreparedAnswers`.
   */
  sendAnswersLosingResponse(): Promise<Refusal>

  /**
   * Reads, bypassing the screens, with this browser's patient session (none when it holds none), the pending questionnaires the Journal
   * reads: the rejection error (null when accepted) and the names returned (null when rejected).
   */
  requestPendingQuestionnaires(): Promise<{ error: string | null; questionnaires: string[] | null }>
  /** Reads, bypassing the screens, with this browser's patient session (none when it holds none), the retained questionnaire; returns the rejection error, or null when it was returned. */
  requestRetainedQuestionnaire(retained: string): Promise<Refusal>
  /**
   * Sends, bypassing the screens, with this browser's patient session (none when it holds none), the requests this app sends to answer the
   * retained questionnaire (starting it when the app does, then submitting its valid answer set); returns the rejection error, or null when accepted.
   */
  requestAnswersTo(retained: string): Promise<Refusal>
}
