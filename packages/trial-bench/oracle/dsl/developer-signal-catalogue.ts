import type { Refusal } from './common'
import type { Grade } from './developer-scoring'
import type { SignalClause, SignalElement } from './developer-signal-rules'

/*
 * Developer operations about the signal catalogue (T111-T114): reading back the signal rules the seed provisions and what they are
 * attached to (T111 and T112 state "the signal rules are read back"), and the late and missed levels a Module configures (T113, T114),
 * set and read through the Module operation of the library (T064). No screen. A Sensor is named by its library name, a question by its id
 * inside that Sensor (e.g. "frequency"), a Module by its name.
 */

/** A signal rule as the operation reads it back (its latest revision). */
export interface LibrarySignalRule {
  /** Its stable key (e.g. "graded-appearance"). */
  key: string
  /** Its name, verbatim (e.g. "Graded symptom · appearance or worsening"). */
  name: string
  /** The key of the grade scale it covers (e.g. "graded-0-4"), verbatim, or null when it states none. */
  covers: string | null
  /** Its plain-language description, verbatim, or null when it has none. */
  description: string | null
  /**
   * Its clauses, in order, each in the grammar of T108 (source, attribute, period, operator, value) with the grade it raises. A clause
   * on the answer's grade reads source "Answer", attribute "grade", period "current capture" (or "1 capture ago" for the previous
   * capture), operator "Is" (or "Is not", "Is filled", "Is not filled") and the grade as its value.
   */
  clauses: SignalClause[]
}

/** The late and missed levels a Module configures; null when it configures none. */
export interface ModuleSignalLevels {
  late: Grade | null
  missed: Grade | null
}

/** Developer operations about the signal catalogue. */
export interface DeveloperSignalCatalogue {
  /** Reads back the signal rule with key `key` (its latest revision), or null when no rule has that key. */
  signalRule(key: string): Promise<LibrarySignalRule | null>
  /** Reads back every element the rule with key `key` is currently associated with (any revision pinned), in any order; empty when none. */
  signalRuleAssociations(key: string): Promise<SignalElement[]>
  /** Reads back the keys of the signal rules currently associated with `element`, in any order; empty when none. */
  signalRulesOn(element: SignalElement): Promise<string[]>
  /**
   * Configures, through the Module operation of the library (T064), the late level (T113) and the missed level (T114) of the Module named
   * `module`: a level given sets it, a level given null removes it, a level absent is left as it is; the rest of the Module is unchanged.
   */
  setModuleSignalLevels(module: string, levels: { late?: Grade | null; missed?: Grade | null }): Promise<Refusal>
  /** Reads back the late and missed levels of the Module named `module`, or null when no Module has that name. */
  moduleSignalLevels(module: string): Promise<ModuleSignalLevels | null>
}
