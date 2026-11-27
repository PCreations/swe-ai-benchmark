/**
 * Shift view (§3.4).
 */

import { measureShift } from '../shifts/shift-metrics.mjs';
import { formatLocalInstant } from '../time/local-clock.mjs';

/**
 * @param {ShiftRecord} shift
 * @param {ShiftMetrics} [metrics] precomputed metrics
 * @returns {object}
 */
export function renderShift(shift, metrics = measureShift(shift)) {
  return {
    shift_id: shift.shift_id,
    employee_id: shift.employee_id,
    date: shift.date,
    start: shift.start,
    end: shift.end,
    starts_at: formatLocalInstant(metrics.startMinute),
    ends_at: formatLocalInstant(metrics.endMinute),
    break_minutes: shift.break_minutes,
    duration_minutes: metrics.durationMinutes,
    worked_minutes: metrics.workedMinutes,
    week: metrics.week,
    skill: shift.skill,
    forced: shift.forced,
  };
}
