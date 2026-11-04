/**
 * Lexical formats of the audit module (§2.2).
 */

/** Organisation identifier. */
export const AUDIT_ORG_PATTERN = /^[a-z0-9][a-z0-9_-]{0,63}$/;

/** Actor: user or service name, 1 to 64 characters. */
export const ACTOR_PATTERN = /^[A-Za-z0-9][A-Za-z0-9._@:-]{0,63}$/;

/** Action: 1 to 4 dot-separated segments (the 64 characters bound is checked apart). */
export const ACTION_PATTERN = /^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){0,3}$/;

/** Longest action. */
export const MAX_ACTION_LENGTH = 64;

/** Target type. */
export const TARGET_TYPE_PATTERN = /^[a-z][a-z0-9_]{0,31}$/;

/** Target identifier. */
export const TARGET_ID_PATTERN = /^[A-Za-z0-9._:/-]{1,64}$/;

/** Idempotency key of an event. */
export const EVENT_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

/** Legal hold identifier. */
export const HOLD_ID_PATTERN = /^[A-Za-z0-9_-]{1,40}$/;

/** SHA-256 digest in lowercase hexadecimal. */
export const HASH_PATTERN = /^[0-9a-f]{64}$/;

/** Key of a `data` entry. */
export const DATA_KEY_PATTERN = /^[a-z][a-z0-9_]{0,31}$/;

/** Instant `AAAA-MM-JJTHH:MM:SSZ` (shape only). */
export const INSTANT_PATTERN = /^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})Z$/;

/** Query cursor `<order>:<seq>`. */
export const QUERY_CURSOR_PATTERN = /^(asc|desc):(0|[1-9][0-9]{0,9})$/;

/**
 * @param {unknown} value
 * @param {RegExp} pattern
 * @returns {value is string}
 */
export function fitsPattern(value, pattern) {
  return typeof value === 'string' && pattern.test(value);
}

/**
 * Action format: pattern plus the 64 characters bound.
 * @param {unknown} value
 * @returns {value is string}
 */
export function isActionName(value) {
  return fitsPattern(value, ACTION_PATTERN) && value.length <= MAX_ACTION_LENGTH;
}
