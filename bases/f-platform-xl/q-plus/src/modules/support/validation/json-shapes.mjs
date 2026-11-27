/**
 * Structural predicates on decoded JSON values.
 */

/** Identifier syntax shared by org, ticket_id, requester, assignee, author, cursor. */
export const IDENTIFIER_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/;

/** Tag syntax. */
export const TAG_PATTERN = /^[a-z0-9-]{1,32}$/;

/**
 * A JSON object: not null, not an array, not a scalar.
 * @param {unknown} value
 * @returns {value is Record<string, unknown>}
 */
export function isJsonObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * A JSON integer (`3` is, `3.5` is not).
 * @param {unknown} value
 * @returns {value is number}
 */
export function isJsonInteger(value) {
  return typeof value === 'number' && Number.isInteger(value);
}

/**
 * An integer within inclusive bounds.
 * @param {unknown} value
 * @param {number} min
 * @param {number} max
 * @returns {boolean}
 */
export function isIntegerBetween(value, min, max) {
  return isJsonInteger(value) && value >= min && value <= max;
}

/**
 * @param {unknown} value
 * @returns {value is string}
 */
export function isIdentifierText(value) {
  return typeof value === 'string' && IDENTIFIER_PATTERN.test(value);
}

/**
 * @param {unknown} value
 * @returns {value is string}
 */
export function isTagText(value) {
  return typeof value === 'string' && TAG_PATTERN.test(value);
}

/**
 * Own keys of an object that are not in the allowed list.
 * @param {Record<string, unknown>} object
 * @param {string[]} allowed
 * @returns {string[]}
 */
export function unknownKeysOf(object, allowed) {
  return Object.keys(object).filter((key) => !allowed.includes(key));
}

/**
 * True when the object owns the key (absent is different from null).
 * @param {Record<string, unknown>} object
 * @param {string} key
 * @returns {boolean}
 */
export function hasOwnField(object, key) {
  return Object.prototype.hasOwnProperty.call(object, key);
}
