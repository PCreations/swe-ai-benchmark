/**
 * Derived quantities of a shift (§3.3): local start `a`, end `b`, duration,
 * worked time and ISO week of the start date.
 */

import { parseIsoDate } from '../time/gregorian.mjs';
import { isoWeekLabel } from '../time/iso-weeks.mjs';
import { DAY_MINUTES, localMinuteOf, parseEndClock, parseStartClock } from '../time/local-clock.mjs';

/**
 * @typedef {object} ShiftMetrics
 * @property {string} shiftId
 * @property {number} dayNumber        day of start
 * @property {number} startMinute      `a`
 * @property {number} endMinute        `b`
 * @property {number} durationMinutes  1..1440
 * @property {number} workedMinutes    duration - break
 * @property {string} week             ISO week of the start date
 */

/**
 * Duration of a shift: `end - start` when `end > start`, otherwise it ends
 * the next day (`start = end` gives 1440).
 * @param {number} startOfDay
 * @param {number} endOfDay
 * @returns {number}
 */
export function shiftDuration(startOfDay, endOfDay) {
  return endOfDay > startOfDay ? endOfDay - startOfDay : endOfDay + DAY_MINUTES - startOfDay;
}

/**
 * Measures a shift record.
 * @param {ShiftRecord} shift
 * @returns {ShiftMetrics}
 */
export function measureShift(shift) {
  const dayNumber = parseIsoDate(shift.date);
  const startOfDay = parseStartClock(shift.start);
  const durationMinutes = shiftDuration(startOfDay, parseEndClock(shift.end));
  const startMinute = localMinuteOf(dayNumber, startOfDay);
  return {
    shiftId: shift.shift_id,
    dayNumber,
    startMinute,
    endMinute: startMinute + durationMinutes,
    durationMinutes,
    workedMinutes: durationMinutes - shift.break_minutes,
    week: isoWeekLabel(dayNumber),
  };
}

/**
 * True when two half-open shift intervals overlap (contiguous ones do not).
 * @param {ShiftMetrics} left
 * @param {ShiftMetrics} right
 * @returns {boolean}
 */
export function shiftsOverlap(left, right) {
  return left.startMinute < right.endMinute && right.startMinute < left.endMinute;
}

/**
 * Sum of worked minutes.
 * @param {ShiftMetrics[]} metrics
 * @returns {number}
 */
export function totalWorkedMinutes(metrics) {
  return metrics.reduce((sum, item) => sum + item.workedMinutes, 0);
}
