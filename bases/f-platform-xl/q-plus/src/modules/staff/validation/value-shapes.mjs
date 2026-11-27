/**
 * Structural predicates on decoded JSON values.
 */

/** Identifier syntax of org, employee_id, shift_id and cursor. */
export const STAFF_IDENTIFIER_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/;

/** Skill syntax. */
export const SKILL_PATTERN = /^[a-z0-9-]{1,32}$/;

/**
 * A JSON object (not null, not an array).
 * @param {unknown} value
 * @returns {value is Record<string, unknown>}
 */
export function isPlainJsonObject(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * An integer within inclusive bounds (`3.5` is not an integer).
 * @param {unknown} value
 * @param {number} min
 * @param {number} max
 * @returns {boolean}
 */
export function isBoundedInteger(value, min, max) {
  return typeof value === 'number' && Number.isInteger(value) && value >= min && value <= max;
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isStaffIdentifier(value) {
  return typeof value === 'string' && STAFF_IDENTIFIER_PATTERN.test(value);
}

/**
 * @param {unknown} value
 * @returns {boolean}
 */
export function isSkillCode(value) {
  return typeof value === 'string' && SKILL_PATTERN.test(value);
}

/**
 * True when the object owns the key (absent differs from null).
 * @param {Record<string, unknown>} object
 * @param {string} key
 * @returns {boolean}
 */
export function ownsKey(object, key) {
  return Object.prototype.hasOwnProperty.call(object, key);
}
