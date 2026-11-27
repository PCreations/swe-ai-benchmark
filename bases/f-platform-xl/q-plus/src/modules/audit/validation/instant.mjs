/**
 * Validity of instants (§2.2): Gregorian date of years 2000 to 2099, hours 00–23, minutes and
 * seconds 00–59 (no leap second).
 */
import { INSTANT_PATTERN } from './patterns.mjs';

/**
 * @param {number} year
 * @returns {boolean}
 */
export function isGregorianLeapYear(year) {
  return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
}

/**
 * @param {number} year
 * @param {number} month 1..12
 * @returns {number}
 */
export function monthLength(year, month) {
  const lengths = [31, isGregorianLeapYear(year) ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  return lengths[month - 1];
}

/**
 * @param {number[]} parts year, month, day
 * @returns {boolean}
 */
function isAcceptedDay([year, month, day]) {
  return year >= 2000 && year <= 2099 && month >= 1 && month <= 12 && day >= 1 && day <= monthLength(year, month);
}

/**
 * @param {number[]} parts hours, minutes, seconds
 * @returns {boolean}
 */
function isAcceptedTime([hours, minutes, seconds]) {
  return hours <= 23 && minutes <= 59 && seconds <= 59;
}

/**
 * Whether a value is a valid instant.
 * @param {unknown} value
 * @returns {value is string}
 */
export function isValidInstant(value) {
  const match = typeof value === 'string' ? INSTANT_PATTERN.exec(value) : null;
  if (match === null) {
    return false;
  }
  const numbers = match.slice(1).map(Number);
  return isAcceptedDay(numbers.slice(0, 3)) && isAcceptedTime(numbers.slice(3));
}
