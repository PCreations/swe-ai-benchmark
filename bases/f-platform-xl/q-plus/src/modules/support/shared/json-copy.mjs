/**
 * Deep copy of JSON-compatible data, used to isolate persisted state from the
 * live objects of the module.
 */

/**
 * @template T
 * @param {T} value JSON-serialisable value
 * @returns {T}
 */
export function cloneJsonValue(value) {
  return value === undefined ? undefined : JSON.parse(JSON.stringify(value));
}
