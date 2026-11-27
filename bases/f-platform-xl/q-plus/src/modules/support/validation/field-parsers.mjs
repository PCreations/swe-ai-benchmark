/**
 * Field parsers: each one checks a single argument value and returns its
 * normalised form, or raises `INVALID_ARGUMENT`. They are combined into field
 * specifications by `field-specs.mjs`.
 */

import { rejectArgument } from '../shared/errors.mjs';
import { parseCivilDate } from '../time/civil-calendar.mjs';
import { isIdentifierText, isIntegerBetween } from './json-shapes.mjs';

/**
 * @param {unknown} value
 * @returns {string}
 */
export function parseIdentifierValue(value) {
  if (!isIdentifierText(value)) {
    rejectArgument('invalid identifier');
  }
  return value;
}

/**
 * Parses a calendar date and keeps its text.
 * @param {unknown} value
 * @returns {string}
 */
export function parseDateValue(value) {
  if (typeof value !== 'string' || parseCivilDate(value) === null) {
    rejectArgument('invalid date');
  }
  return value;
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function parseBooleanValue(value) {
  if (typeof value !== 'boolean') {
    rejectArgument('expected a boolean');
  }
  return value;
}

/**
 * Builds a parser accepting integers within inclusive bounds.
 * @param {number} min
 * @param {number} max
 * @returns {(value: unknown) => number}
 */
export function integerParser(min, max) {
  return (value) => {
    if (!isIntegerBetween(value, min, max)) {
      rejectArgument('integer out of bounds');
    }
    return value;
  };
}

/**
 * Builds a parser accepting one of a fixed set of strings.
 * @param {readonly string[]} allowed
 * @returns {(value: unknown) => string}
 */
export function enumParser(allowed) {
  return (value) => {
    if (typeof value !== 'string' || !allowed.includes(value)) {
      rejectArgument('value outside enumeration');
    }
    return value;
  };
}
