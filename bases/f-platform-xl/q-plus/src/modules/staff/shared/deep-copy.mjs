/**
 * Deep copy of JSON data, isolating the persisted snapshot from live state.
 */

/**
 * @template T
 * @param {T} value
 * @returns {T}
 */
export function copyJson(value) {
  return value === undefined ? undefined : JSON.parse(JSON.stringify(value));
}
