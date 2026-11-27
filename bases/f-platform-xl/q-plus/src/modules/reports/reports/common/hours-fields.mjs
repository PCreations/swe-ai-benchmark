import { isWeekInParams } from './period-params.mjs';

/** Time quantities of weekly hours, shared by staff_hours and payroll_cost. */

/** Summed minute quantities of staff_hours rows, in output order. */
export const HOURS_SUM_FIELDS = Object.freeze(['shift_count', 'worked_minutes', 'regular_minutes', 'overtime_minutes']);

/**
 * Weekly hours whose week lies in the interval of the params.
 * @param {{ from_week: string, to_week: string }} params
 */
export function hoursWithinWeeks(weeklyHours, params) {
  return weeklyHours.filter((hours) => isWeekInParams(hours.week, params));
}
