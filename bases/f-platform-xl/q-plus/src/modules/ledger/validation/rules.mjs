/**
 * Field rules. A rule is a function `(value) => normalisedValue` that throws `INVALID_ARGUMENT`
 * when the value does not have the documented type, format or bounds. Rules are composed into
 * operation schemas (see `arg-parser.mjs` and `schemas/`).
 */
import { invalidArgument } from '../errors/ledger-error.mjs';
import { isValidDate, isValidPeriod } from './calendar.mjs';
import { normalizeFreeText } from './free-text.mjs';
import { ACCOUNT_CODE_PATTERN, ENTRY_ID_PATTERN, ORG_PATTERN, matchesPattern } from './patterns.mjs';
import { isFlag, isIntegerBetween } from './value-guards.mjs';

/** @typedef {(value: unknown) => unknown} FieldRule */

/**
 * Rule accepting strings matching a pattern, returned unchanged.
 * @param {RegExp} pattern
 * @param {string} label used in the error detail
 * @returns {FieldRule}
 */
export function patternRule(pattern, label) {
  return (value) => {
    if (!matchesPattern(value, pattern)) {
      throw invalidArgument(`${label} is malformed`);
    }
    return value;
  };
}

/**
 * Rule accepting one of a closed list of strings.
 * @param {readonly string[]} allowed
 * @returns {FieldRule}
 */
export function enumRule(allowed) {
  return (value) => {
    if (typeof value !== 'string' || !allowed.includes(value)) {
      throw invalidArgument(`value must be one of ${allowed.join(', ')}`);
    }
    return value;
  };
}

/**
 * Rule accepting an integer within inclusive bounds.
 * @param {number} min
 * @param {number} max
 * @returns {FieldRule}
 */
export function integerRule(min, max) {
  return (value) => {
    if (!isIntegerBetween(value, min, max)) {
      throw invalidArgument(`integer must be within ${min}..${max}`);
    }
    return value;
  };
}

/**
 * Rule accepting a free text of the given length bounds, returning it normalised (§2.3).
 * @param {number} minLength
 * @param {number} maxLength
 * @returns {FieldRule}
 */
export function textRule(minLength, maxLength) {
  return (value) => normalizeFreeText(value, minLength, maxLength);
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function booleanRule(value) {
  if (!isFlag(value)) {
    throw invalidArgument('value must be a boolean');
  }
  return value;
}

/**
 * @param {unknown} value
 * @returns {string}
 */
export function dateRule(value) {
  if (!isValidDate(value)) {
    throw invalidArgument('date is malformed');
  }
  return value;
}

/**
 * @param {unknown} value
 * @returns {string}
 */
export function periodRule(value) {
  if (!isValidPeriod(value)) {
    throw invalidArgument('period is malformed');
  }
  return value;
}

/** Organisation identifier rule. */
export const orgRule = patternRule(ORG_PATTERN, 'org');

/** Account code rule. */
export const accountCodeRule = patternRule(ACCOUNT_CODE_PATTERN, 'account code');

/** Entry identifier rule. */
export const entryIdRule = patternRule(ENTRY_ID_PATTERN, 'entry id');
