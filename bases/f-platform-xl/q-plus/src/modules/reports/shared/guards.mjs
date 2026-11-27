/** Type guards for JSON argument values (doc §2.2). */

/** True for a plain JSON object (not null, not an array). */
export function isPlainObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** True for a JSON integer: `3.5`, `"3"` and `true` are refused. */
export function isJsonInteger(value) {
  return typeof value === 'number' && Number.isInteger(value);
}

/** True for an integer within inclusive bounds. */
export function isIntegerBetween(value, min, max) {
  return isJsonInteger(value) && value >= min && value <= max;
}

/** True for a string matching the given pattern. */
export function isMatchingString(value, pattern) {
  return typeof value === 'string' && pattern.test(value);
}

/** Own-property test that ignores the prototype chain. */
export function hasOwn(object, key) {
  return Object.prototype.hasOwnProperty.call(object, key);
}
