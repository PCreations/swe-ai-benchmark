/**
 * Lexical formats of the ledger module (§2.2). Patterns only check the shape; calendar validity of
 * dates and periods is checked separately by `calendar.mjs`.
 */

/** Organisation identifier: lowercase letters, digits, `_` and `-`, 1 to 64 characters. */
export const ORG_PATTERN = /^[a-z0-9][a-z0-9_-]{0,63}$/;

/** Account code: 3 to 8 digits, the first one non-zero. */
export const ACCOUNT_CODE_PATTERN = /^[1-9][0-9]{2,7}$/;

/** Entry identifier: 1 to 40 ASCII letters, digits, `_` or `-`; case sensitive. */
export const ENTRY_ID_PATTERN = /^[A-Za-z0-9_-]{1,40}$/;

/** Calendar date `AAAA-MM-JJ` (shape only). */
export const DATE_PATTERN = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/;

/** Month period `AAAA-MM` (shape only). */
export const PERIOD_PATTERN = /^([0-9]{4})-([0-9]{2})$/;

/** Account ledger cursor `<date>~<number>~<line>` with numbers lacking leading zeros. */
export const LEDGER_CURSOR_PATTERN = /^([0-9]{4}-[0-9]{2}-[0-9]{2})~([1-9][0-9]{0,8})~([1-9][0-9]?)$/;

/** Separator used by both cursor formats. */
export const CURSOR_SEPARATOR = '~';

/**
 * Tests a value against a pattern, refusing anything that is not a string.
 * @param {unknown} value
 * @param {RegExp} pattern
 * @returns {value is string}
 */
export function matchesPattern(value, pattern) {
  return typeof value === 'string' && pattern.test(value);
}
