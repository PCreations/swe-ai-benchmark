/**
 * Règles d'acceptation d'un argument, telles que docs/api.md les décrit
 * (« chaine non vide », « entier de a a b », « 'AAAA-MM-JJ' », ...).
 *
 * Une règle est `{ accepts(value), normalize(value) }` : `accepts` ne lève
 * jamais ; `normalize` rend la valeur retenue (défaut d'un optionnel).
 */
import { isAbsent, isIntegerBetween, isNonEmptyString, isOneOf } from '../shared/guards.mjs'
import { isCalendarDate } from '../time/local-date.mjs'
import { isTimeOfDay } from '../time/time-of-day.mjs'
import { isUtcInstant } from '../time/utc-instant.mjs'

/**
 * @typedef {object} ArgumentRule
 * @property {(value: unknown) => boolean} accepts
 * @property {(value: unknown) => unknown} normalize
 */

/**
 * Règle sans normalisation.
 * @param {(value: unknown) => boolean} accepts
 * @returns {ArgumentRule}
 */
function plainRule(accepts) {
  return Object.freeze({ accepts, normalize: (value) => value })
}

/** « chaine non vide ». */
export function nonEmptyTextRule() {
  return plainRule(isNonEmptyString)
}

/**
 * « entier de min a max ».
 * @param {{ min: number, max: number }} limits
 */
export function integerRule({ min, max }) {
  return plainRule((value) => isIntegerBetween(value, min, max))
}

/**
 * Valeur exacte parmi une liste.
 * @param {readonly unknown[]} values
 */
export function choiceRule(values) {
  return plainRule((value) => isOneOf(value, values))
}

/** Instant 'AAAA-MM-JJTHH:MM:SSZ'. */
export function instantRule() {
  return plainRule(isUtcInstant)
}

/** Date 'AAAA-MM-JJ' existante. */
export function calendarDateRule() {
  return plainRule(isCalendarDate)
}

/** Heure 'HH:MM' de 00:00 à 23:59. */
export function timeOfDayRule() {
  return plainRule(isTimeOfDay)
}

/**
 * Argument optionnel : absent (ou null) -> `fallback`, sinon soumis à `rule`.
 * @param {ArgumentRule} rule
 * @param {unknown} fallback
 * @returns {ArgumentRule}
 */
export function optionalRule(rule, fallback) {
  return Object.freeze({
    accepts: (value) => isAbsent(value) || rule.accepts(value),
    normalize: (value) => (isAbsent(value) ? fallback : rule.normalize(value)),
  })
}
