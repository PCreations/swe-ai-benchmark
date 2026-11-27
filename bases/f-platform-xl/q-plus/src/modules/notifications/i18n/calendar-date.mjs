/**
 * Calendar date argument of the `date` filter (§5.5): `AAAA-MM-JJ`, a valid
 * day of the proleptic Gregorian calendar, years 0001 to 9999.
 *
 * @typedef {{ yearText: string, month: number, day: number }} CalendarDate
 */

const DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;

const DAYS_IN_MONTH = Object.freeze([31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]);

/**
 * @param {number} year
 * @returns {boolean}
 */
export function isLeapYear(year) {
  return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
}

/**
 * @param {number} year
 * @param {number} month 1 to 12
 * @returns {number}
 */
export function daysInMonth(year, month) {
  if (month === 2 && isLeapYear(year)) return 29;
  return DAYS_IN_MONTH[month - 1];
}

/**
 * Parses a calendar date, answering `undefined` when it is not valid. The
 * year keeps its four digits as received.
 * @param {string} text
 * @returns {CalendarDate|undefined}
 */
export function parseCalendarDate(text) {
  const match = DATE_PATTERN.exec(text);
  if (match === null) return undefined;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (year < 1 || month < 1 || month > 12) return undefined;
  if (day < 1 || day > daysInMonth(year, month)) return undefined;
  return { yearText: match[1], month, day };
}
