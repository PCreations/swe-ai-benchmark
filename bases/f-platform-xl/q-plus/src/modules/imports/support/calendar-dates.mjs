/**
 * Calendar checks used when converting date cells (doc §4).
 */

const MIN_IMPORT_YEAR = 2000;
const MAX_IMPORT_YEAR = 2099;

/**
 * @param {number} year
 * @returns {boolean}
 */
function isGregorianLeapYear(year) {
  return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
}

/**
 * Number of days of a month of the Gregorian calendar.
 * @param {number} year
 * @param {number} month 1..12
 * @returns {number}
 */
export function monthLength(year, month) {
  if (month === 2) {
    return isGregorianLeapYear(year) ? 29 : 28;
  }
  return [4, 6, 9, 11].includes(month) ? 30 : 31;
}

/**
 * True for a real day whose year is between 2000 and 2099.
 * @param {number} year
 * @param {number} month
 * @param {number} day
 * @returns {boolean}
 */
export function isAcceptedCalendarDay(year, month, day) {
  if (year < MIN_IMPORT_YEAR || year > MAX_IMPORT_YEAR || month < 1 || month > 12) {
    return false;
  }
  return day >= 1 && day <= monthLength(year, month);
}

/**
 * Formats a day as `AAAA-MM-JJ`.
 * @param {number} year
 * @param {number} month
 * @param {number} day
 * @returns {string}
 */
export function formatCalendarDay(year, month, day) {
  return `${String(year).padStart(4, '0')}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
}
