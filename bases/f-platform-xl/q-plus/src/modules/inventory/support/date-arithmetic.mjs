import {
  civilToDayNumber,
  dayNumberToCivil,
  daysInMonth,
  formatIsoDate,
  splitIsoDate,
} from './calendar.mjs';

/**
 * Date arithmetic of doc §2.6. All dates are `AAAA-MM-JJ` strings.
 */

/**
 * `jours(later, earlier)`: number of days from `earlier` to `later`
 * (negative when `later` precedes `earlier`).
 * @param {string} later
 * @param {string} earlier
 * @returns {number}
 */
export function daysBetween(later, earlier) {
  return civilToDayNumber(splitIsoDate(later)) - civilToDayNumber(splitIsoDate(earlier));
}

/**
 * `d + n`: the date `days` days after `isoDate` (may go past 2099).
 * @param {string} isoDate
 * @param {number} days
 * @returns {string}
 */
export function addDays(isoDate, days) {
  return formatIsoDate(dayNumberToCivil(civilToDayNumber(splitIsoDate(isoDate)) + days));
}

/**
 * `ajout_mois(d, n)`: same day `months` months later, clamped to the last
 * day of the arrival month.
 * @param {string} isoDate
 * @param {number} months non-negative
 * @returns {string}
 */
export function addMonths(isoDate, months) {
  const civil = splitIsoDate(isoDate);
  const monthIndex = civil.month - 1 + months;
  const year = civil.year + Math.floor(monthIndex / 12);
  const month = (monthIndex % 12) + 1;
  const day = Math.min(civil.day, daysInMonth(year, month));
  return formatIsoDate({ year, month, day });
}

/**
 * `mois(start, end)`: whole months elapsed from `start` to `end`; 0 when
 * `end <= start`.
 * @param {string} start
 * @param {string} end
 * @returns {number}
 */
export function monthsElapsed(start, end) {
  if (end <= start) {
    return 0;
  }
  const from = splitIsoDate(start);
  const to = splitIsoDate(end);
  const candidate = (to.year - from.year) * 12 + (to.month - from.month);
  return addMonths(start, candidate) > end ? candidate - 1 : candidate;
}

/**
 * The date part (`today`) of a request instant.
 * @param {string} instant `AAAA-MM-JJTHH:MM:SSZ`
 * @returns {string}
 */
export function dateOfInstant(instant) {
  return instant.slice(0, 10);
}
