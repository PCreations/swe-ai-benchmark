/**
 * Gregorian calendar checks for the `date` and `period` formats (§2.2): year 2000 to 2099.
 */
import { DATE_PATTERN, PERIOD_PATTERN } from './patterns.mjs';

/** First accepted year. */
export const MIN_YEAR = 2000;

/** Last accepted year. */
export const MAX_YEAR = 2099;

/**
 * @param {number} year
 * @returns {boolean}
 */
export function isLeapYear(year) {
  return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
}

/**
 * @param {number} year
 * @param {number} month 1..12
 * @returns {number}
 */
export function daysInMonth(year, month) {
  const lengths = [31, isLeapYear(year) ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  return lengths[month - 1];
}

/**
 * @param {number} year
 * @param {number} month
 * @returns {boolean}
 */
function isAcceptedMonth(year, month) {
  return year >= MIN_YEAR && year <= MAX_YEAR && month >= 1 && month <= 12;
}

/**
 * A valid `AAAA-MM-JJ` date of years 2000..2099.
 * @param {unknown} value
 * @returns {value is string}
 */
export function isValidDate(value) {
  if (typeof value !== 'string') {
    return false;
  }
  const match = DATE_PATTERN.exec(value);
  if (match === null) {
    return false;
  }
  const [year, month, day] = [Number(match[1]), Number(match[2]), Number(match[3])];
  return isAcceptedMonth(year, month) && day >= 1 && day <= daysInMonth(year, month);
}

/**
 * A valid `AAAA-MM` period of years 2000..2099.
 * @param {unknown} value
 * @returns {value is string}
 */
export function isValidPeriod(value) {
  if (typeof value !== 'string') {
    return false;
  }
  const match = PERIOD_PATTERN.exec(value);
  return match !== null && isAcceptedMonth(Number(match[1]), Number(match[2]));
}
