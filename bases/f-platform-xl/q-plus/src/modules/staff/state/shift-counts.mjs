/**
 * Number of shifts per employee, computed in one pass over the organisation
 * (used by employee views, whose `shift_count` spans every week).
 */

/**
 * @param {StaffOrg} orgState
 * @returns {Map<string, number>}
 */
export function shiftCountsByEmployee(orgState) {
  const counts = new Map();
  for (const shift of Object.values(orgState.shifts)) {
    counts.set(shift.employee_id, (counts.get(shift.employee_id) ?? 0) + 1);
  }
  return counts;
}

/**
 * Shift count of one employee from a precomputed map.
 * @param {Map<string, number>} counts
 * @param {string} employeeId
 * @returns {number}
 */
export function shiftCountOf(counts, employeeId) {
  return counts.get(employeeId) ?? 0;
}
