import type { Refusal } from './common'
import type { Grade } from './developer-scoring'

/*
 * Developer operations on signal rules (T108-T110): defining a rule (each definition of an existing key is a new revision of that rule),
 * associating it with a question, a Sensor or a Module, and dissociating it. No screen, no application release. Every verb returns the
 * rejection the operation reports (verbatim), or null when it went through. The signals a rule raises are read on the evaluation screens
 * (practitioner-evaluations.ts), where a rule is named by its `name`.
 */

/**
 * One condition of a clause, in the grammar's words, each part sent verbatim. Served (T108): source "Answer" or "Collection"; attribute
 * "score", "grade" or "status"; period "current capture" or "1 capture ago"; operator "Is", "Is not", "Is filled" or "Is not filled".
 * Values: a grade (e.g. "SEVERE"), a score as written (e.g. "2"), a capture status (e.g. "EXPIRED", "FULFILLED") or an answer status
 * (e.g. "skipped"); null for "Is filled" and "Is not filled".
 */
export interface SignalCondition {
  source: string
  attribute: string
  period: string
  operator: string
  value: string | null
}

/** A clause: when every condition holds, the rule raises a signal with the grade `raise`. */
export interface SignalClause {
  conditions: SignalCondition[]
  raise: Grade
}

/** A signal rule to define. */
export interface SignalRuleInput {
  /** Stable key: defining again with the same key adds a new revision of that rule. */
  key: string
  /** The rule's name, as the engine names it. */
  name: string
  /** The kind of element it is written for. */
  writtenFor: 'question' | 'sensor' | 'module'
  description?: string
  /** Its clauses, in order. */
  clauses: SignalClause[]
}

/** An element a rule is associated with: a question (by its Sensor's name and its id), a Sensor or a Module (by name). */
export type SignalElement =
  | { kind: 'question'; sensor: string; question: string }
  | { kind: 'sensor'; sensor: string }
  | { kind: 'module'; module: string }

/** Developer operations on signal rules. */
export interface DeveloperSignalRules {
  /** Defines the rule (a first revision), or a new revision of the rule with this key. */
  defineSignalRule(rule: SignalRuleInput): Promise<Refusal>
  /** Associates the latest revision of the rule with key `rule` with `element`. */
  associateSignalRule(rule: string, element: SignalElement): Promise<Refusal>
  /** Dissociates the rule with key `rule` from `element`. */
  dissociateSignalRule(rule: string, element: SignalElement): Promise<Refusal>
}
