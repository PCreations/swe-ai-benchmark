/**
 * Defensive copies of JSON data leaving or entering the module.
 */

/**
 * @template T
 * @param {T} value
 * @returns {T}
 */
export function copyJson(value) {
  if (value === undefined) return value;
  return JSON.parse(JSON.stringify(value));
}
