import { codePointLength } from '../shared/text-units.mjs';
import { VAR_PATTERN, LIMITS } from './lexical-rules.mjs';
import { isRecord } from './value-checks.mjs';

/**
 * Shape of `vars` (§5.1): at most 50 keys matching `VAR`, each value a
 * string of at most 500 code points (counted before NFC) or an integer of
 * absolute value ≤ 10^15.
 */

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isVariableValue(value) {
  if (typeof value === 'string') return codePointLength(value) <= LIMITS.maxVarText;
  return Number.isInteger(value) && Math.abs(value) <= LIMITS.maxVarInteger;
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isVariables(value) {
  if (!isRecord(value)) return false;
  const entries = Object.entries(value);
  if (entries.length > LIMITS.maxVars) return false;
  return entries.every(([name, item]) => VAR_PATTERN.test(name) && isVariableValue(item));
}
