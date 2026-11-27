import { padNumber } from './calendar.mjs';
import { addDaysToDate, dateToDayNumber, dayNumberToDate, weekdayMondayZero } from './day-arithmetic.mjs';

/** ISO 8601 weeks 'AAAA-Www' (rules of staff §2.5). */

/** The Monday of the ISO week containing a date. */
export function mondayOfDate(date) {
  const dayNumber = dateToDayNumber(date);
  return dayNumberToDate(dayNumber - weekdayMondayZero(dayNumber));
}

/** ISO week of a date: the year is the one of the week's Thursday. */
export function isoWeekOfDate(date) {
  const thursday = addDaysToDate(mondayOfDate(date), 3);
  const year = thursday.slice(0, 4);
  const rank = dateToDayNumber(thursday) - dateToDayNumber(`${year}-01-01`) + 1;
  return `${year}-W${padNumber(Math.floor((rank - 1) / 7) + 1, 2)}`;
}

/**
 * The Monday of week 'AAAA-Www': Monday of the week of January 4th plus
 * 7 × (ww − 1) days. The week is not checked for existence.
 */
export function mondayOfIsoWeek(week) {
  const year = week.slice(0, 4);
  const number = Number(week.slice(6, 8));
  return addDaysToDate(mondayOfDate(`${year}-01-04`), 7 * (number - 1));
}

/**
 * True when 'AAAA-Www' designates an existing ISO week (2026-W53 exists,
 * 2025-W53 does not).
 */
export function isExistingIsoWeek(week) {
  const number = Number(week.slice(6, 8));
  if (number < 1) return false;
  return isoWeekOfDate(mondayOfIsoWeek(week)) === week;
}

/** ISO year of a week string. */
export function isoYearOfWeek(week) {
  return Number(week.slice(0, 4));
}

/** Number of weeks of the inclusive interval [first, last] (doc §2.9). */
export function weekSpanLength(first, last) {
  const days = dateToDayNumber(mondayOfIsoWeek(last)) - dateToDayNumber(mondayOfIsoWeek(first));
  return days / 7 + 1;
}

/**
 * The month of an ISO week is the month of its Thursday (doc §3.3).
 * @returns {string} 'AAAA-MM'
 */
export function monthOfIsoWeek(week) {
  return addDaysToDate(mondayOfIsoWeek(week), 3).slice(0, 7);
}
