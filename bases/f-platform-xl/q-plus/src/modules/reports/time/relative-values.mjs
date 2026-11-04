import { isSupportedYear } from './calendar.mjs';
import { addDaysToDate, yearOfDate } from './day-arithmetic.mjs';
import { dateOfInstant, monthOfInstant } from './instant.mjs';
import { isoWeekOfDate, isoYearOfWeek, mondayOfDate } from './iso-week.mjs';
import { lastDayOfMonth, shiftMonth } from './month-arithmetic.mjs';

/**
 * Relative temporal values (doc §2.4): `@today[-N]`, `@eom[-N]`,
 * `@month[-N]`, `@week[-N]`.
 */

/** Anchor → temporal kind it can stand for, and the upper bound of N. */
export const RELATIVE_ANCHORS = Object.freeze({
  today: Object.freeze({ kind: 'date', maxOffset: 3660 }),
  eom: Object.freeze({ kind: 'date', maxOffset: 120 }),
  month: Object.freeze({ kind: 'month', maxOffset: 120 }),
  week: Object.freeze({ kind: 'week', maxOffset: 520 }),
});

const RELATIVE_PATTERN = /^@(today|eom|month|week)(?:-([1-9][0-9]{0,3}))?$/;

/** True for any string starting with '@' (it must then be a valid relative value). */
export function looksRelative(value) {
  return typeof value === 'string' && value.startsWith('@');
}

/**
 * Parses a relative value for a given temporal kind.
 * @returns {{ anchor: string, offset: number } | null} null when malformed
 */
export function parseRelativeValue(value, kind) {
  const match = RELATIVE_PATTERN.exec(value);
  if (match === null) return null;
  const anchor = RELATIVE_ANCHORS[match[1]];
  const offset = match[2] === undefined ? 0 : Number(match[2]);
  if (anchor.kind !== kind || offset > anchor.maxOffset) return null;
  return { anchor: match[1], offset };
}

/**
 * Resolves a parsed relative value against the request instant.
 * @param {{ anchor: string, offset: number }} parsed
 * @returns {{ value: string, year: number }} the resolved value and the year
 *   to check against 2000–2099 (ISO year for a week)
 */
export function resolveRelativeValue(parsed, at) {
  const today = dateOfInstant(at);
  if (parsed.anchor === 'today') {
    const date = addDaysToDate(today, -parsed.offset);
    return { value: date, year: yearOfDate(date) };
  }
  if (parsed.anchor === 'eom') {
    const date = lastDayOfMonth(shiftMonth(monthOfInstant(at), -parsed.offset));
    return { value: date, year: yearOfDate(date) };
  }
  if (parsed.anchor === 'month') {
    const month = shiftMonth(monthOfInstant(at), -parsed.offset);
    return { value: month, year: Number(month.slice(0, 4)) };
  }
  const week = isoWeekOfDate(addDaysToDate(mondayOfDate(today), -7 * parsed.offset));
  return { value: week, year: isoYearOfWeek(week) };
}

/**
 * Resolves a temporal argument: absolute values are returned unchanged.
 * @param {string} value absolute or relative (already validated)
 * @returns {{ value: string, inRange: boolean }}
 */
export function resolveTemporalValue(value, kind, at) {
  if (!looksRelative(value)) return { value, inRange: true };
  const resolved = resolveRelativeValue(parseRelativeValue(value, kind), at);
  return { value: resolved.value, inRange: isSupportedYear(resolved.year) };
}
