/**
 * Proleptic Gregorian calendar primitives, computed with integer arithmetic
 * only (no `Date`, no host time zone).
 */

const ISO_DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;
const ISO_INSTANT_PATTERN = /^(\d{4}-\d{2}-\d{2})T\d{2}:\d{2}:\d{2}Z$/;
const FIRST_ACCEPTED_YEAR = 2000;
const LAST_ACCEPTED_YEAR = 2099;

/**
 * @typedef {{ year: number, month: number, day: number }} CivilDate
 */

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
 * Splits an `AAAA-MM-JJ` string into numbers, without checking validity.
 * @param {string} isoDate
 * @returns {CivilDate}
 */
export function splitIsoDate(isoDate) {
  return {
    year: Number(isoDate.slice(0, 4)),
    month: Number(isoDate.slice(5, 7)),
    day: Number(isoDate.slice(8, 10)),
  };
}

/**
 * Formats a civil date as `AAAA-MM-JJ` (years beyond 9999 are not expected).
 * @param {CivilDate} civil
 * @returns {string}
 */
export function formatIsoDate(civil) {
  const pad = (value, width) => String(value).padStart(width, '0');
  return `${pad(civil.year, 4)}-${pad(civil.month, 2)}-${pad(civil.day, 2)}`;
}

/**
 * True when the parts designate a real day of the Gregorian calendar.
 * @param {CivilDate} civil
 * @returns {boolean}
 */
export function isRealCivilDate(civil) {
  if (civil.month < 1 || civil.month > 12 || civil.day < 1) {
    return false;
  }
  return civil.day <= daysInMonth(civil.year, civil.month);
}

/**
 * Checks the documented date type: `AAAA-MM-JJ`, real day, year 2000..2099.
 * @param {unknown} value
 * @returns {boolean}
 */
export function isAcceptedIsoDate(value) {
  if (typeof value !== 'string' || !ISO_DATE_PATTERN.test(value)) {
    return false;
  }
  const civil = splitIsoDate(value);
  return civil.year >= FIRST_ACCEPTED_YEAR && civil.year <= LAST_ACCEPTED_YEAR && isRealCivilDate(civil);
}

/**
 * Checks the documented instant type: `AAAA-MM-JJTHH:MM:SSZ` whose date part
 * is an accepted date. The time part is only checked for its shape.
 * @param {unknown} value
 * @returns {boolean}
 */
export function isAcceptedInstant(value) {
  if (typeof value !== 'string') {
    return false;
  }
  const match = ISO_INSTANT_PATTERN.exec(value);
  return match !== null && isAcceptedIsoDate(match[1]);
}

/**
 * Day number of a civil date (days since 0000-03-01, Howard Hinnant's
 * algorithm). Only differences between day numbers are meaningful.
 * @param {CivilDate} civil
 * @returns {number}
 */
export function civilToDayNumber(civil) {
  const year = civil.month <= 2 ? civil.year - 1 : civil.year;
  const era = Math.floor(year / 400);
  const yearOfEra = year - era * 400;
  const shiftedMonth = (civil.month + 9) % 12;
  const dayOfYear = Math.floor((153 * shiftedMonth + 2) / 5) + civil.day - 1;
  const dayOfEra = yearOfEra * 365 + Math.floor(yearOfEra / 4) - Math.floor(yearOfEra / 100) + dayOfYear;
  return era * 146097 + dayOfEra;
}

/**
 * Inverse of {@link civilToDayNumber}.
 * @param {number} dayNumber
 * @returns {CivilDate}
 */
export function dayNumberToCivil(dayNumber) {
  const era = Math.floor(dayNumber / 146097);
  const dayOfEra = dayNumber - era * 146097;
  const yearOfEra = Math.floor(
    (dayOfEra - Math.floor(dayOfEra / 1460) + Math.floor(dayOfEra / 36524) - Math.floor(dayOfEra / 146096)) / 365,
  );
  const dayOfYear = dayOfEra - (365 * yearOfEra + Math.floor(yearOfEra / 4) - Math.floor(yearOfEra / 100));
  const shiftedMonth = Math.floor((5 * dayOfYear + 2) / 153);
  const day = dayOfYear - Math.floor((153 * shiftedMonth + 2) / 5) + 1;
  const month = shiftedMonth < 10 ? shiftedMonth + 3 : shiftedMonth - 9;
  const year = yearOfEra + era * 400 + (month <= 2 ? 1 : 0);
  return { year, month, day };
}
