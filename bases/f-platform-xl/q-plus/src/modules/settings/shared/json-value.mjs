/**
 * Helpers for plain JSON values (null, booleans, numbers, strings, arrays
 * and plain objects). They back the "same value" rule of §2.4 and the
 * defensive copies made when values leave the module.
 */

/**
 * Structural equality of two JSON values: same JSON type and same content,
 * arrays compared element by element in order, objects key by key.
 * @param {unknown} left
 * @param {unknown} right
 * @returns {boolean}
 */
export function jsonEquals(left, right) {
  if (left === right) return true;
  if (Array.isArray(left) || Array.isArray(right)) return arraysEqual(left, right);
  if (isJsonObject(left) && isJsonObject(right)) return objectsEqual(left, right);
  return false;
}

/**
 * @param {unknown} left
 * @param {unknown} right
 * @returns {boolean}
 */
function arraysEqual(left, right) {
  if (!Array.isArray(left) || !Array.isArray(right)) return false;
  if (left.length !== right.length) return false;
  return left.every((item, index) => jsonEquals(item, right[index]));
}

/**
 * @param {Record<string, unknown>} left
 * @param {Record<string, unknown>} right
 * @returns {boolean}
 */
function objectsEqual(left, right) {
  const leftKeys = Object.keys(left);
  if (leftKeys.length !== Object.keys(right).length) return false;
  return leftKeys.every((key) => Object.hasOwn(right, key) && jsonEquals(left[key], right[key]));
}

/**
 * @param {unknown} value
 * @returns {value is Record<string, unknown>}
 */
function isJsonObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Deep copy of a JSON value, so that callers never share mutable state with
 * the repository.
 * @template T
 * @param {T} value
 * @returns {T}
 */
export function cloneJson(value) {
  if (value === undefined) return value;
  return JSON.parse(JSON.stringify(value));
}
