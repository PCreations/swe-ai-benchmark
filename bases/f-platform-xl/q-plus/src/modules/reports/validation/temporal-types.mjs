import { isRealCalendarDay, isSupportedYear } from '../time/calendar.mjs';
import { isExistingIsoWeek } from '../time/iso-week.mjs';
import { looksRelative, parseRelativeValue } from '../time/relative-values.mjs';
import { DATE_PATTERN, INSTANT_PATTERN, MONTH_PATTERN, WEEK_PATTERN } from './patterns.mjs';

/** Absolute and relative temporal argument types (doc §2.3, §2.4). */

/** @returns {boolean} true for a real 'AAAA-MM-JJ' date of 2000–2099 */
export function isAbsoluteDate(value) {
  const match = typeof value === 'string' ? DATE_PATTERN.exec(value) : null;
  if (match === null) return false;
  const year = Number(match[1]);
  return isSupportedYear(year) && isRealCalendarDay(year, Number(match[2]), Number(match[3]));
}

/** @returns {boolean} true for 'AAAA-MM', month 01–12, year 2000–2099 */
export function isAbsoluteMonth(value) {
  const match = typeof value === 'string' ? MONTH_PATTERN.exec(value) : null;
  if (match === null) return false;
  const month = Number(match[2]);
  return isSupportedYear(Number(match[1])) && month >= 1 && month <= 12;
}

/** @returns {boolean} true for an existing ISO week of ISO year 2000–2099 */
export function isAbsoluteWeek(value) {
  const match = typeof value === 'string' ? WEEK_PATTERN.exec(value) : null;
  if (match === null) return false;
  return isSupportedYear(Number(match[1])) && isExistingIsoWeek(value);
}

/** @returns {boolean} true for a valid 'AAAA-MM-JJTHH:MM:SSZ' instant of 2000–2099 */
export function isAbsoluteInstant(value) {
  const match = typeof value === 'string' ? INSTANT_PATTERN.exec(value) : null;
  if (match === null) return false;
  const [year, month, day, hours, minutes, seconds] = match.slice(1).map(Number);
  if (!isSupportedYear(year) || !isRealCalendarDay(year, month, day)) return false;
  return hours <= 23 && minutes <= 59 && seconds <= 59;
}

const ABSOLUTE_CHECKS = Object.freeze({
  date: isAbsoluteDate,
  month: isAbsoluteMonth,
  week: isAbsoluteWeek,
});

/**
 * Builds the argument type of a temporal kind: absolute form or relative value.
 * @returns {{ name: string, temporalKind: string, accepts: (value: unknown) => boolean }}
 */
export function temporalType(kind) {
  return Object.freeze({
    name: kind,
    temporalKind: kind,
    accepts: (value) => {
      if (looksRelative(value)) return parseRelativeValue(value, kind) !== null;
      return ABSOLUTE_CHECKS[kind](value);
    },
  });
}

export const DATE_TYPE = temporalType('date');
export const MONTH_TYPE = temporalType('month');
export const WEEK_TYPE = temporalType('week');
