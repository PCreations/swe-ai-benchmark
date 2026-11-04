/**
 * ISO 8601 weeks (§2.5): `'AAAA-Www'`, weeks running Monday to Sunday, the
 * year of a week being the year of its Thursday.
 */

import { civilDateOf, dayNumberOf, mondayBasedWeekday, zeroPad } from './gregorian.mjs';

const ISO_WEEK_PATTERN = /^(\d{4})-W(\d{2})$/;

/**
 * ISO year and week number of a day.
 * @param {number} dayNumber
 * @returns {{ year: number, week: number }}
 */
export function isoWeekOfDay(dayNumber) {
  const thursday = dayNumber - mondayBasedWeekday(dayNumber) + 3;
  const { year } = civilDateOf(thursday);
  const rank = thursday - dayNumberOf(year, 1, 1) + 1;
  return { year, week: Math.floor((rank - 1) / 7) + 1 };
}

/**
 * `'AAAA-Www'` of a day.
 * @param {number} dayNumber
 * @returns {string}
 */
export function isoWeekLabel(dayNumber) {
  const { year, week } = isoWeekOfDay(dayNumber);
  return `${zeroPad(year, 4)}-W${zeroPad(week, 2)}`;
}

/**
 * Monday of an existing ISO week.
 * @param {unknown} text `'AAAA-Www'`
 * @returns {number | null} day number of the Monday, or null if the week does not exist
 */
export function mondayOfIsoWeek(text) {
  const match = typeof text === 'string' ? ISO_WEEK_PATTERN.exec(text) : null;
  if (match === null) {
    return null;
  }
  const year = Number(match[1]);
  const week = Number(match[2]);
  if (year < 1) {
    return null;
  }
  const fourthOfJanuary = dayNumberOf(year, 1, 4);
  const monday = fourthOfJanuary - mondayBasedWeekday(fourthOfJanuary) + 7 * (week - 1);
  return isoWeekLabel(monday) === text ? monday : null;
}
