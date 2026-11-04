/**
 * The three kinds of violation reported by `staff.violations` (§8.3).
 */

/** Violation type names, in their code point order. */
export const VIOLATION_TYPES = Object.freeze({
  MAX_SHIFT: 'max_shift',
  REST: 'rest',
  WEEKLY_MAX: 'weekly_max',
});

/**
 * A shift longer than the current `max_shift_minutes`.
 * @param {string} employeeId
 * @param {ShiftMetrics} metrics
 * @param {LabourRules} rules
 * @returns {Violation}
 */
export function maxShiftViolation(employeeId, metrics, rules) {
  return {
    type: VIOLATION_TYPES.MAX_SHIFT,
    employee_id: employeeId,
    shift_id: metrics.shiftId,
    minutes: metrics.durationMinutes,
    limit: rules.max_shift_minutes,
  };
}

/**
 * Insufficient rest before a shift, imputed to the following shift.
 * @param {string} employeeId
 * @param {ShiftMetrics} metrics
 * @param {number} gap minutes between the predecessor's end and this start
 * @param {LabourRules} rules
 * @returns {Violation}
 */
export function restViolation(employeeId, metrics, gap, rules) {
  return {
    type: VIOLATION_TYPES.REST,
    employee_id: employeeId,
    shift_id: metrics.shiftId,
    minutes: gap,
    limit: rules.min_rest_minutes,
  };
}

/**
 * A weekly total above `max_weekly_minutes`; not tied to a shift.
 * @param {string} employeeId
 * @param {number} total
 * @param {LabourRules} rules
 * @returns {Violation}
 */
export function weeklyMaxViolation(employeeId, total, rules) {
  return {
    type: VIOLATION_TYPES.WEEKLY_MAX,
    employee_id: employeeId,
    shift_id: null,
    minutes: total,
    limit: rules.max_weekly_minutes,
  };
}
