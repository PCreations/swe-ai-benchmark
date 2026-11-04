/**
 * Instants and dates (doc §2.3). Pure arithmetic on the proleptic Gregorian calendar: no `Date`,
 * no host time zone.
 */

/** `'AAAA-MM-JJTHH:MM:SSZ'`. */
const INSTANT_SHAPE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z$/;

/** `'AAAA-MM-JJ'`. */
const DATE_SHAPE = /^(\d{4})-(\d{2})-(\d{2})$/;

/** Seconds in one day. */
export const SECONDS_PER_DAY = 86400;

/** Gregorian leap-year rule. */
export function isLeapYear(year) {
  return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
}

/**
 * Number of days of a month.
 * @param {number} year
 * @param {number} month 1 to 12
 * @returns {number}
 */
export function daysInMonth(year, month) {
  if (month === 2) {
    return isLeapYear(year) ? 29 : 28;
  }
  return [4, 6, 9, 11].includes(month) ? 30 : 31;
}

/** Tells whether year/month/day designate an existing calendar day. */
export function isCalendarDay(year, month, day) {
  return month >= 1 && month <= 12 && day >= 1 && day <= daysInMonth(year, month);
}

/**
 * Validates a date `'AAAA-MM-JJ'`.
 * @param {unknown} value
 * @returns {boolean}
 */
export function isValidDate(value) {
  const match = typeof value === 'string' ? DATE_SHAPE.exec(value) : null;
  return match !== null && isCalendarDay(Number(match[1]), Number(match[2]), Number(match[3]));
}

/**
 * Validates an instant `'AAAA-MM-JJTHH:MM:SSZ'` (hours 00–23, minutes and seconds 00–59).
 * @param {unknown} value
 * @returns {boolean}
 */
export function isValidInstant(value) {
  const match = typeof value === 'string' ? INSTANT_SHAPE.exec(value) : null;
  if (match === null) {
    return false;
  }
  const [hours, minutes, seconds] = [match[4], match[5], match[6]].map(Number);
  const clockValid = hours <= 23 && minutes <= 59 && seconds <= 59;
  return clockValid && isCalendarDay(Number(match[1]), Number(match[2]), Number(match[3]));
}

/** The date of an instant: its first ten characters. */
export function dateOfInstant(instant) {
  return instant.slice(0, 10);
}

/**
 * Days elapsed since 1970-01-01 for a civil date (H. Hinnant's algorithm).
 * @param {number} year
 * @param {number} month
 * @param {number} day
 * @returns {number}
 */
export function daysFromCivil(year, month, day) {
  const shiftedYear = month <= 2 ? year - 1 : year;
  const era = Math.floor(shiftedYear / 400);
  const yearOfEra = shiftedYear - era * 400;
  const shiftedMonth = month > 2 ? month - 3 : month + 9;
  const dayOfYear = Math.floor((153 * shiftedMonth + 2) / 5) + day - 1;
  const dayOfEra = yearOfEra * 365 + Math.floor(yearOfEra / 4) - Math.floor(yearOfEra / 100) + dayOfYear;
  return era * 146097 + dayOfEra - 719468;
}

/**
 * Converts a valid instant into seconds since 1970-01-01T00:00:00Z.
 * @param {string} instant
 * @returns {number}
 */
export function instantToEpochSeconds(instant) {
  const [year, month, day, hours, minutes, seconds] = INSTANT_SHAPE.exec(instant).slice(1).map(Number);
  return daysFromCivil(year, month, day) * SECONDS_PER_DAY + hours * 3600 + minutes * 60 + seconds;
}

/** Seconds elapsed from `earlier` to `later` (negative when `later` is before `earlier`). */
export function secondsBetween(later, earlier) {
  return instantToEpochSeconds(later) - instantToEpochSeconds(earlier);
}
