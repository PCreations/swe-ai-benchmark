import { IDENTIFIER_PATTERN, CLOCK_PATTERN, SEQUENCE_CURSOR_PATTERN } from './lexical-rules.mjs';

/**
 * Pure predicates on raw JSON values.
 */

/**
 * @param {unknown} value
 * @returns {value is Record<string, unknown>}
 */
export function isRecord(value) {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false;
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

/**
 * JSON integer within inclusive bounds.
 * @param {number} min
 * @param {number} max
 * @returns {(value: unknown) => boolean}
 */
export function integerInRange(min, max) {
  return (value) => Number.isInteger(value) && value >= min && value <= max;
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isText(value) {
  return typeof value === 'string';
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isFlag(value) {
  return typeof value === 'boolean';
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isIdentifierText(value) {
  return isText(value) && IDENTIFIER_PATTERN.test(value);
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isClock(value) {
  return isText(value) && CLOCK_PATTERN.test(value);
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isSequenceCursor(value) {
  return isText(value) && SEQUENCE_CURSOR_PATTERN.test(value);
}

/**
 * List of distinct members of a vocabulary, with a size range.
 * @param {(value: unknown) => boolean} isMember
 * @param {number} min
 * @param {number} max
 * @returns {(value: unknown) => boolean}
 */
export function distinctListOf(isMember, min, max) {
  return (value) => Array.isArray(value)
    && value.length >= min
    && value.length <= max
    && value.every(isMember)
    && new Set(value).size === value.length;
}
