import { isAcceptedInstant, isAcceptedIsoDate } from '../support/calendar.mjs';
import { asciiUpperCase } from '../support/strings.mjs';
import { normalizeFreeText } from '../support/text-normalization.mjs';

/**
 * Field type checkers (doc §2.2 and §2.3).
 *
 * A checker receives the raw JSON value and returns either the normalised
 * value or {@link INVALID_FIELD}. Checkers never throw.
 */

/** Sentinel returned by a checker for a malformed value. */
export const INVALID_FIELD = Symbol('invalid-field');

const IDENTIFIER_PATTERN = /^[A-Za-z0-9_-]{1,32}$/;
const LOCATION_PATTERN = /^[A-Za-z0-9_-]{1,16}$/;
const SERIAL_PATTERN = /^[A-Za-z0-9._/-]{1,40}$/;
const MOVEMENT_CURSOR_PATTERN = /^MV-\d{6,}$/;

/**
 * Wraps a predicate into a checker that keeps the value unchanged.
 * @param {(value: unknown) => boolean} predicate
 * @returns {(value: unknown) => unknown}
 */
function acceptWhen(predicate) {
  return (value) => (predicate(value) ? value : INVALID_FIELD);
}

/**
 * @param {RegExp} pattern
 * @returns {(value: unknown) => boolean}
 */
function matchesPattern(pattern) {
  return (value) => typeof value === 'string' && pattern.test(value);
}

/** `org` and identifiers: 1..32 of `[A-Za-z0-9_-]`, case-sensitive. */
export const identifierField = acceptWhen(matchesPattern(IDENTIFIER_PATTERN));

/** Serial number: 1..40 of `[A-Za-z0-9._/-]`, kept as received. */
export const serialField = acceptWhen(matchesPattern(SERIAL_PATTERN));

/** Date `AAAA-MM-JJ`, real day, years 2000..2099. */
export const dateField = acceptWhen(isAcceptedIsoDate);

/** Instant `AAAA-MM-JJTHH:MM:SSZ`. */
export const instantField = acceptWhen(isAcceptedInstant);

/** Movement cursor: `MV-` followed by at least six digits. */
export const movementCursorField = acceptWhen(matchesPattern(MOVEMENT_CURSOR_PATTERN));

/**
 * Location: 1..16 of `[A-Za-z0-9_-]`, normalised to ASCII upper case.
 * @param {unknown} value
 * @returns {string | symbol}
 */
export function locationField(value) {
  return matchesPattern(LOCATION_PATTERN)(value) ? asciiUpperCase(value) : INVALID_FIELD;
}

/**
 * Free text normalised per §2.4, up to `maxLength` code points.
 * @param {number} maxLength
 * @returns {(value: unknown) => string | symbol}
 */
export function textField(maxLength) {
  return (value) => {
    if (typeof value !== 'string') {
      return INVALID_FIELD;
    }
    const normalized = normalizeFreeText(value, maxLength);
    return normalized === undefined ? INVALID_FIELD : normalized;
  };
}

/**
 * JSON integer within inclusive bounds (`3.0` is the integer 3).
 * @param {number} min
 * @param {number} max
 * @returns {(value: unknown) => number | symbol}
 */
export function integerField(min, max) {
  return acceptWhen((value) => Number.isInteger(value) && value >= min && value <= max);
}

/**
 * One of a fixed list of strings.
 * @param {readonly string[]} allowed
 * @returns {(value: unknown) => string | symbol}
 */
export function enumField(allowed) {
  return acceptWhen((value) => typeof value === 'string' && allowed.includes(value));
}
