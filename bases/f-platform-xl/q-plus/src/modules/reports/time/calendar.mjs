/**
 * Proleptic Gregorian calendar primitives, computed with integers only
 * (no Date object, no host time zone).
 */

export function isLeapYear(year) {
  return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
}

/** @param {number} month 1..12 */
export function daysInMonth(year, month) {
  if (month === 2) return isLeapYear(year) ? 29 : 28;
  return [4, 6, 9, 11].includes(month) ? 30 : 31;
}

/** Left-pads a non-negative integer with zeros. */
export function padNumber(value, width) {
  return String(value).padStart(width, '0');
}

/**
 * Number of days from 1970-01-01 to the given civil date (may be negative).
 * Algorithm "days_from_civil" (H. Hinnant).
 */
export function daysFromCivil(year, month, day) {
  const y = month <= 2 ? year - 1 : year;
  const era = Math.floor(y / 400);
  const yearOfEra = y - era * 400;
  const shiftedMonth = month > 2 ? month - 3 : month + 9;
  const dayOfYear = Math.floor((153 * shiftedMonth + 2) / 5) + day - 1;
  const dayOfEra = yearOfEra * 365 + Math.floor(yearOfEra / 4) - Math.floor(yearOfEra / 100) + dayOfYear;
  return era * 146097 + dayOfEra - 719468;
}

/**
 * Inverse of daysFromCivil.
 * @param {number} dayNumber days since 1970-01-01
 * @returns {{ year: number, month: number, day: number }}
 */
export function civilFromDays(dayNumber) {
  const z = dayNumber + 719468;
  const era = Math.floor(z / 146097);
  const dayOfEra = z - era * 146097;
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

/**
 * Formats civil date parts as 'AAAA-MM-JJ'.
 * @param {{ year: number, month: number, day: number }} parts
 */
export function formatCivilDate(parts) {
  return `${padNumber(parts.year, 4)}-${padNumber(parts.month, 2)}-${padNumber(parts.day, 2)}`;
}

/**
 * Splits an 'AAAA-MM-JJ' string into numbers (no validation).
 * @returns {{ year: number, month: number, day: number }}
 */
export function parseCivilDate(date) {
  return {
    year: Number(date.slice(0, 4)),
    month: Number(date.slice(5, 7)),
    day: Number(date.slice(8, 10)),
  };
}

/** True when the parts designate a real day of the Gregorian calendar. */
export function isRealCalendarDay(year, month, day) {
  if (month < 1 || month > 12) return false;
  return day >= 1 && day <= daysInMonth(year, month);
}

/** True when a year lies in the range accepted by the module (2000–2099). */
export function isSupportedYear(year) {
  return year >= 2000 && year <= 2099;
}
