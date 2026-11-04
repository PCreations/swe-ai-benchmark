/**
 * Low level type guards shared by every validation rule of the ledger module.
 * They never throw; rules decide which error to raise.
 */

/**
 * A plain JSON object: not null, not an array, created by an object literal or JSON.parse.
 * @param {unknown} value
 * @returns {value is Record<string, unknown>}
 */
export function isPlainObject(value) {
  if (value === null || typeof value !== 'object' || Array.isArray(value)) {
    return false;
  }
  const prototype = Object.getPrototypeOf(value);
  return prototype === Object.prototype || prototype === null;
}

/**
 * Own-property test that cannot be fooled by a field named `hasOwnProperty`.
 * @param {object} target
 * @param {string} key
 * @returns {boolean}
 */
export function hasOwnField(target, key) {
  return Object.prototype.hasOwnProperty.call(target, key);
}

/**
 * A JSON number holding an integer within inclusive bounds.
 * @param {unknown} value
 * @param {number} min
 * @param {number} max
 * @returns {value is number}
 */
export function isIntegerBetween(value, min, max) {
  return typeof value === 'number' && Number.isInteger(value) && value >= min && value <= max;
}

/**
 * @param {unknown} value
 * @returns {value is boolean}
 */
export function isFlag(value) {
  return typeof value === 'boolean';
}

/**
 * Number of Unicode code points of a string (a surrogate pair counts once).
 * @param {string} text
 * @returns {number}
 */
export function countCodePoints(text) {
  let count = 0;
  for (const _codePoint of text) {
    count += 1;
  }
  return count;
}
