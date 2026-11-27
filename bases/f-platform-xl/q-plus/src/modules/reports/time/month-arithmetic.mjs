import { daysInMonth, formatCivilDate, padNumber, parseCivilDate } from './calendar.mjs';

/** Arithmetic on months 'AAAA-MM' and the `ajout_mois` rule of inventory §2.6. */

/**
 * A month as a single integer: year × 12 + (month − 1).
 * @param {string} month 'AAAA-MM'
 */
export function monthOrdinal(month) {
  return Number(month.slice(0, 4)) * 12 + Number(month.slice(5, 7)) - 1;
}

/** Inverse of monthOrdinal. */
export function monthFromOrdinal(ordinal) {
  const year = Math.floor(ordinal / 12);
  return `${padNumber(year, 4)}-${padNumber(ordinal - year * 12 + 1, 2)}`;
}

/** The month `count` months after `month` (negative to go back). */
export function shiftMonth(month, count) {
  return monthFromOrdinal(monthOrdinal(month) + count);
}

/** Number of months of the inclusive interval [first, last] (doc §2.9). */
export function monthSpanLength(first, last) {
  return monthOrdinal(last) - monthOrdinal(first) + 1;
}

/** Every month from first to last inclusive, ascending. */
export function enumerateMonths(first, last) {
  const months = [];
  for (let ordinal = monthOrdinal(first); ordinal <= monthOrdinal(last); ordinal += 1) {
    months.push(monthFromOrdinal(ordinal));
  }
  return months;
}

/** Last calendar day of a month, as 'AAAA-MM-JJ'. */
export function lastDayOfMonth(month) {
  const year = Number(month.slice(0, 4));
  const monthNumber = Number(month.slice(5, 7));
  return `${month}-${padNumber(daysInMonth(year, monthNumber), 2)}`;
}

/** First instant of a month, 'AAAA-MM-01T00:00:00Z'. */
export function monthStartInstant(month) {
  return `${month}-01T00:00:00Z`;
}

/**
 * `ajout_mois(d, n)`: same day of the month n months later, clamped to the
 * last day of the arrival month.
 * @param {string} date 'AAAA-MM-JJ'
 */
export function addMonthsClamped(date, count) {
  const parts = parseCivilDate(date);
  const target = shiftMonth(date.slice(0, 7), count);
  const year = Number(target.slice(0, 4));
  const month = Number(target.slice(5, 7));
  const day = Math.min(parts.day, daysInMonth(year, month));
  return formatCivilDate({ year, month, day });
}
