/**
 * Parser of the `hours` argument of `support.set_calendar`: 0 to 28 objects
 * `{ day, start, end }` with `start < end`.
 */

import { rejectArgument } from '../shared/errors.mjs';
import { WEEKDAY_CODES, parseQuarterClock, weekdayIndexOfCode } from '../time/day-clock.mjs';
import { validateArguments } from './arguments-validator.mjs';
import { enumParser } from './field-parsers.mjs';
import { requiredField } from './field-specs.mjs';

/** Maximum number of ranges in one calendar. */
export const MAX_HOUR_RANGES = 28;

/**
 * @typedef {object} WorkingRange
 * @property {number} day   weekday index, Monday = 0
 * @property {number} start minutes since local midnight
 * @property {number} end   minutes since local midnight, exclusive (1440 allowed)
 */

/**
 * @param {unknown} value
 * @returns {number}
 */
function parseRangeStart(value) {
  const minutes = parseQuarterClock(value, { allowEndOfDay: false });
  if (minutes === null) {
    rejectArgument('invalid start');
  }
  return minutes;
}

/**
 * @param {unknown} value
 * @returns {number}
 */
function parseRangeEnd(value) {
  const minutes = parseQuarterClock(value, { allowEndOfDay: true });
  if (minutes === null) {
    rejectArgument('invalid end');
  }
  return minutes;
}

const RANGE_SCHEMA = Object.freeze({
  fields: {
    day: requiredField(enumParser(WEEKDAY_CODES)),
    start: requiredField(parseRangeStart),
    end: requiredField(parseRangeEnd),
  },
  crossChecks: [(values) => values.start < values.end],
});

/**
 * Parses one element of `hours`.
 * @param {unknown} element
 * @returns {WorkingRange}
 */
function parseRangeElement(element) {
  const values = validateArguments(element, RANGE_SCHEMA);
  return { day: weekdayIndexOfCode(values.day), start: values.start, end: values.end };
}

/**
 * Parses the full `hours` array (order preserved).
 * @param {unknown} value
 * @returns {WorkingRange[]}
 */
export function parseWorkingHours(value) {
  if (!Array.isArray(value) || value.length > MAX_HOUR_RANGES) {
    rejectArgument('hours must be an array of at most 28 ranges');
  }
  return value.map(parseRangeElement);
}
