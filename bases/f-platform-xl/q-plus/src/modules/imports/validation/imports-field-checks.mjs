/**
 * Field checkers of the imports argument schemas (doc §2).
 *
 * A checker receives the raw JSON value and returns the accepted value or
 * {@link REJECTED_VALUE}; it never throws.
 */

/** Sentinel for a refused value. */
export const REJECTED_VALUE = Symbol('rejected-value');

const IMPORTS_IDENTIFIER_PATTERN = /^[A-Za-z0-9_-]{1,32}$/;

/**
 * @param {(value: unknown) => boolean} predicate
 * @returns {(value: unknown) => unknown}
 */
function keepWhen(predicate) {
  return (value) => (predicate(value) ? value : REJECTED_VALUE);
}

/** `org`, `mapping_id`, `import_id`, cursors. */
export const importsIdentifier = keepWhen((value) => typeof value === 'string' && IMPORTS_IDENTIFIER_PATTERN.test(value));

/** Any JSON string (the CSV content). */
export const anyString = keepWhen((value) => typeof value === 'string');

/** A JSON boolean. */
export const anyBoolean = keepWhen((value) => typeof value === 'boolean');

/** A JSON array (its elements are checked by the operation). */
export const anyArray = keepWhen((value) => Array.isArray(value));

/**
 * One of a fixed list of strings.
 * @param {readonly string[]} allowed
 * @returns {(value: unknown) => unknown}
 */
export function oneOf(allowed) {
  return keepWhen((value) => typeof value === 'string' && allowed.includes(value));
}

/**
 * A JSON integer within inclusive bounds.
 * @param {number} min
 * @param {number} max
 * @returns {(value: unknown) => unknown}
 */
export function boundedInteger(min, max) {
  return keepWhen((value) => Number.isInteger(value) && value >= min && value <= max);
}
