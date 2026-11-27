/**
 * Response of `staff.violations` (§8.3).
 */

/**
 * @param {string} week
 * @param {Violation[]} found sorted violations
 * @returns {object}
 */
export function renderViolations(week, found) {
  return {
    ok: true,
    week,
    count: found.length,
    violations: found.map((violation) => ({
      type: violation.type,
      employee_id: violation.employee_id,
      shift_id: violation.shift_id,
      minutes: violation.minutes,
      limit: violation.limit,
    })),
  };
}
