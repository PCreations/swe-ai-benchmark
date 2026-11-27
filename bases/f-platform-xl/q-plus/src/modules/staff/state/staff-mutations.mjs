/**
 * The only functions that write into an organisation state. Services call
 * them after every check has passed, so a failed operation has no effect.
 */

/**
 * Inserts or replaces an employee.
 * @param {StaffOrg} orgState
 * @param {EmployeeRecord} employee
 */
export function putEmployee(orgState, employee) {
  orgState.employees[employee.employee_id] = employee;
}

/**
 * Inserts or replaces a shift.
 * @param {StaffOrg} orgState
 * @param {ShiftRecord} shift
 */
export function putShift(orgState, shift) {
  orgState.shifts[shift.shift_id] = shift;
}

/**
 * Deletes shifts by identifier.
 * @param {StaffOrg} orgState
 * @param {string[]} shiftIds
 */
export function deleteShifts(orgState, shiftIds) {
  for (const shiftId of shiftIds) {
    delete orgState.shifts[shiftId];
  }
}

/**
 * Replaces the rules.
 * @param {StaffOrg} orgState
 * @param {LabourRules} rules
 */
export function replaceRules(orgState, rules) {
  orgState.rules = rules;
}
