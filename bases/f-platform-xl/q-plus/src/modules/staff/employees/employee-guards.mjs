/**
 * Preconditions on employees shared by several operations.
 */

import { STAFF_ERROR_CODES, failWhen } from '../shared/staff-errors.mjs';
import { lookupEmployee } from '../state/staff-org.mjs';
import { isActiveEmployee } from './employee-record.mjs';

/**
 * The employee, or `NOT_FOUND`.
 * @param {StaffOrg} orgState
 * @param {string} employeeId
 * @returns {EmployeeRecord}
 */
export function requireEmployee(orgState, employeeId) {
  const employee = lookupEmployee(orgState, employeeId);
  failWhen(employee === undefined, STAFF_ERROR_CODES.NOT_FOUND, 'unknown employee');
  return employee;
}

/**
 * `FAILED_PRECONDITION` unless the employee is active (departure is final).
 * @param {EmployeeRecord} employee
 */
export function requireStillActive(employee) {
  failWhen(!isActiveEmployee(employee), STAFF_ERROR_CODES.FAILED_PRECONDITION, 'inactive employee');
}

/**
 * `ALREADY_EXISTS` when the identifier is taken, active or not.
 * @param {StaffOrg} orgState
 * @param {string} employeeId
 */
export function requireFreeEmployeeId(orgState, employeeId) {
  failWhen(lookupEmployee(orgState, employeeId) !== undefined, STAFF_ERROR_CODES.ALREADY_EXISTS, 'employee exists');
}
