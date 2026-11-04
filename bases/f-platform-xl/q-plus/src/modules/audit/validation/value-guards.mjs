/**
 * Type guards of the audit validation layer. They never throw.
 */

/**
 * A plain JSON object (not null, not an array, plain prototype).
 * @param {unknown} value
 * @returns {value is Record<string, unknown>}
 */
export function isPlainRecord(value) {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    return false;
  }
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

/**
 * Own property test immune to shadowed `hasOwnProperty`.
 * @param {object} target
 * @param {string} key
 * @returns {boolean}
 */
export function ownsField(target, key) {
  return Object.prototype.hasOwnProperty.call(target, key);
}

/**
 * Integer JSON number within inclusive bounds.
 * @param {unknown} value
 * @param {number} min
 * @param {number} max
 * @returns {value is number}
 */
export function isWholeNumberBetween(value, min, max) {
  return typeof value === 'number' && Number.isInteger(value) && value >= min && value <= max;
}

/**
 * Number of Unicode code points.
 * @param {string} text
 * @returns {number}
 */
export function codePointLength(text) {
  let length = 0;
  for (const _codePoint of text) {
    length += 1;
  }
  return length;
}

/**
 * A string without lone surrogates.
 * @param {unknown} value
 * @returns {value is string}
 */
export function isWellFormedText(value) {
  return typeof value === 'string' && value.isWellFormed();
}
