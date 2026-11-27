import { ID_PATTERN, KEY_PATTERN, KEY_MAX_LENGTH, ENUM_VALUE_PATTERN } from './patterns.mjs';

/**
 * Low level predicates on raw JSON values. They never throw.
 */

/**
 * @param {unknown} value
 * @returns {value is Record<string, unknown>}
 */
export function isPlainObject(value) {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false;
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

/**
 * Safe JSON integer: |value| ≤ 2^53 − 1.
 * @param {unknown} value
 * @returns {value is number}
 */
export function isSafeInteger(value) {
  return Number.isSafeInteger(value);
}

/**
 * @param {unknown} value
 * @param {number} min
 * @param {number} max
 * @returns {boolean}
 */
export function isIntegerBetween(value, min, max) {
  return isSafeInteger(value) && value >= min && value <= max;
}

/**
 * @param {unknown} value
 * @returns {value is string}
 */
export function isString(value) {
  return typeof value === 'string';
}

/**
 * @param {unknown} value
 * @returns {value is boolean}
 */
export function isBoolean(value) {
  return typeof value === 'boolean';
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isIdentifier(value) {
  return isString(value) && ID_PATTERN.test(value);
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isSettingKey(value) {
  return isString(value) && value.length <= KEY_MAX_LENGTH && KEY_PATTERN.test(value);
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isEnumValue(value) {
  return isString(value) && ENUM_VALUE_PATTERN.test(value);
}

/**
 * Tells whether a list holds the same value twice (strict equality).
 * @param {readonly unknown[]} values
 * @returns {boolean}
 */
export function hasDuplicates(values) {
  return new Set(values).size !== values.length;
}
