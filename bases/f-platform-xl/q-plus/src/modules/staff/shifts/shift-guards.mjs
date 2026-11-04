/**
 * Preconditions on shift identifiers shared by the shift operations.
 */

import { STAFF_ERROR_CODES, failWhen } from '../shared/staff-errors.mjs';
import { lookupShift } from '../state/staff-org.mjs';

/**
 * The shift, or `NOT_FOUND`.
 * @param {StaffOrg} orgState
 * @param {string} shiftId
 * @returns {ShiftRecord}
 */
export function requireShift(orgState, shiftId) {
  const shift = lookupShift(orgState, shiftId);
  failWhen(shift === undefined, STAFF_ERROR_CODES.NOT_FOUND, 'unknown shift');
  return shift;
}

/**
 * `ALREADY_EXISTS` when the identifier is taken anywhere in the
 * organisation, whatever the employee.
 * @param {StaffOrg} orgState
 * @param {string} shiftId
 */
export function requireFreeShiftId(orgState, shiftId) {
  failWhen(lookupShift(orgState, shiftId) !== undefined, STAFF_ERROR_CODES.ALREADY_EXISTS, 'shift exists');
}

/**
 * `CONFLICT` when a reassignment targets the current employee.
 * @param {ShiftRecord} shift
 * @param {string} employeeId
 */
export function requireDifferentOwner(shift, employeeId) {
  failWhen(shift.employee_id === employeeId, STAFF_ERROR_CODES.CONFLICT, 'already assigned');
}
