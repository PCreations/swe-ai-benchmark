import { civilFromDays, daysFromCivil, formatCivilDate, parseCivilDate } from './calendar.mjs';

/** Day-level arithmetic on 'AAAA-MM-JJ' strings. */

/**
 * @param {string} date 'AAAA-MM-JJ'
 * @returns {number} days since 1970-01-01
 */
export function dateToDayNumber(date) {
  const parts = parseCivilDate(date);
  return daysFromCivil(parts.year, parts.month, parts.day);
}

/**
 * @param {number} dayNumber days since 1970-01-01
 * @returns {string} 'AAAA-MM-JJ'
 */
export function dayNumberToDate(dayNumber) {
  return formatCivilDate(civilFromDays(dayNumber));
}

/** The date `days` days after `date` (negative to go back). */
export function addDaysToDate(date, days) {
  return dayNumberToDate(dateToDayNumber(date) + days);
}

/** Day of the week with Monday = 0 … Sunday = 6 (1970-01-01 was a Thursday). */
export function weekdayMondayZero(dayNumber) {
  return (((dayNumber + 3) % 7) + 7) % 7;
}

/** Calendar year of a date string. */
export function yearOfDate(date) {
  return Number(date.slice(0, 4));
}
