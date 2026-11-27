import { RowErrorCode } from '../targets/field-kinds.mjs';
import { conversionFailure, convertedValue } from './conversion-result.mjs';

/**
 * Conversion of amounts to integer cents (doc §4, "Montants").
 *
 * With `D` the decimal separator, a valid amount is an integer part —
 * either 1 to 12 plain digits, or 1 to 3 digits followed by 1 to 3 groups of
 * one same grouping character and exactly three digits — optionally
 * followed by `D` and one or two decimal digits.
 */

/** Accepted decimal separators of a mapping. */
export const DecimalSeparator = Object.freeze({ POINT: '.', COMMA: ',' });

/** @type {readonly string[]} */
export const DECIMAL_SEPARATORS = Object.freeze(Object.values(DecimalSeparator));

const FIXED_GROUP_SEPARATORS = [' ', ' ', ' '];

/**
 * Grouping characters for a decimal separator: the three spaces plus the
 * other of `.` and `,`.
 * @param {string} decimalSeparator
 * @returns {string[]}
 */
export function groupSeparatorsFor(decimalSeparator) {
  const other = decimalSeparator === DecimalSeparator.POINT ? DecimalSeparator.COMMA : DecimalSeparator.POINT;
  return [...FIXED_GROUP_SEPARATORS, other];
}

/**
 * Escapes a single character for use inside a regular expression.
 * @param {string} char
 * @returns {string}
 */
function escapeForPattern(char) {
  return char === '.' ? '\\.' : char;
}

/**
 * Builds the amount pattern for a decimal separator. Capture 1 is the
 * plain integer part, capture 2 the grouped one, capture 4 the decimals.
 * The grouped part uses a back-reference so all groups share one character.
 * @param {string} decimalSeparator
 * @returns {RegExp}
 */
export function amountPatternFor(decimalSeparator) {
  const groupClass = `[${groupSeparatorsFor(decimalSeparator).map(escapeForPattern).join('')}]`;
  const plain = '([0-9]{1,12})';
  const grouped = `([0-9]{1,3}(${groupClass})[0-9]{3}(?:\\3[0-9]{3}){0,2})`;
  const decimals = `(?:${escapeForPattern(decimalSeparator)}([0-9]{1,2}))?`;
  return new RegExp(`^(?:${plain}|${grouped})${decimals}$`);
}

/**
 * Cents of the decimal part: one digit counts for tens of cents.
 * @param {string | undefined} digits
 * @returns {number}
 */
function decimalCents(digits) {
  if (digits === undefined) {
    return 0;
  }
  return digits.length === 1 ? Number(digits) * 10 : Number(digits);
}

/**
 * Amount cell to integer cents.
 * @param {string} cell trimmed, non-empty
 * @param {string} decimalSeparator `.` or `,`
 * @returns {import('./conversion-result.mjs').ConversionResult}
 */
export function convertMoneyCell(cell, decimalSeparator) {
  const match = amountPatternFor(decimalSeparator).exec(cell);
  if (match === null) {
    return conversionFailure(RowErrorCode.INVALID_MONEY);
  }
  const integerDigits = (match[1] ?? match[2]).replace(/[^0-9]/g, '');
  return convertedValue(Number(integerDigits) * 100 + decimalCents(match[4]));
}
