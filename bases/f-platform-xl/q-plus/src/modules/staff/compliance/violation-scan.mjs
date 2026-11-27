/**
 * Rule violations of a week (§8.3), evaluated with the current rules: rules
 * apply when a shift is laid down, so forced shifts or later rule changes
 * show up here.
 */

import { compareByCodePoints } from '../shared/text-order.mjs';
import { totalWorkedMinutes } from '../shifts/shift-metrics.mjs';
import { employeesInIdOrder, orderedShiftsOf } from '../state/staff-org.mjs';
import { maxShiftViolation, restViolation, weeklyMaxViolation } from './violation-types.mjs';

/**
 * @typedef {object} Violation
 * @property {'max_shift' | 'rest' | 'weekly_max'} type
 * @property {string} employee_id
 * @property {string | null} shift_id
 * @property {number} minutes
 * @property {number} limit
 */

/**
 * Orders violations by type, then shift id, `null` last.
 * @param {Violation} left
 * @param {Violation} right
 * @returns {number}
 */
export function compareViolations(left, right) {
  const byType = compareByCodePoints(left.type, right.type);
  if (byType !== 0 || left.shift_id === right.shift_id) {
    return byType;
  }
  if (left.shift_id === null || right.shift_id === null) {
    return left.shift_id === null ? 1 : -1;
  }
  return compareByCodePoints(left.shift_id, right.shift_id);
}

/**
 * Rest before the shift at `index`: gap to its immediate predecessor in the
 * employee's shift order (whatever its week), or Infinity.
 * @param {Array<{ metrics: ShiftMetrics }>} ordered
 * @param {number} index
 * @returns {number}
 */
export function restBefore(ordered, index) {
  return index > 0 ? ordered[index].metrics.startMinute - ordered[index - 1].metrics.endMinute : Infinity;
}

/**
 * Per-shift violations (max_shift, rest) of the week's shifts.
 * @param {string} employeeId
 * @param {Array<{ metrics: ShiftMetrics }>} ordered all the employee's shifts, in order
 * @param {string} week
 * @param {LabourRules} rules
 * @returns {Violation[]}
 */
export function shiftViolations(employeeId, ordered, week, rules) {
  const found = [];
  ordered.forEach(({ metrics }, index) => {
    if (metrics.week !== week) {
      return;
    }
    if (metrics.durationMinutes > rules.max_shift_minutes) {
      found.push(maxShiftViolation(employeeId, metrics, rules));
    }
    const gap = restBefore(ordered, index);
    if (gap < rules.min_rest_minutes) {
      found.push(restViolation(employeeId, metrics, gap, rules));
    }
  });
  return found;
}

/**
 * All violations of an employee for the week, sorted.
 * @param {StaffOrg} orgState
 * @param {string} employeeId
 * @param {string} week
 * @returns {Violation[]}
 */
export function employeeViolations(orgState, employeeId, week) {
  const { rules } = orgState;
  const ordered = orderedShiftsOf(orgState, employeeId);
  const found = shiftViolations(employeeId, ordered, week, rules);
  const weekMetrics = ordered.filter((entry) => entry.metrics.week === week).map((entry) => entry.metrics);
  const total = totalWorkedMinutes(weekMetrics);
  if (total > rules.max_weekly_minutes) {
    found.push(weeklyMaxViolation(employeeId, total, rules));
  }
  return found.sort(compareViolations);
}

/**
 * Violations of every employee (active or not), by `employee_id`.
 * @param {StaffOrg} orgState
 * @param {string} week
 * @returns {Violation[]}
 */
export function weekViolations(orgState, week) {
  return employeesInIdOrder(orgState).flatMap((employee) => employeeViolations(orgState, employee.employee_id, week));
}
