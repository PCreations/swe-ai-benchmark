/**
 * Error codes each operation may answer with (§11). The handler registry
 * checks every refusal against this table: a code outside it is a bug and is
 * raised instead of being sent to the caller.
 */

const ARG = 'INVALID_ARGUMENT';
const SHIFT_CHECK_CODES = Object.freeze(['FAILED_PRECONDITION', 'OUT_OF_RANGE', 'CONFLICT', 'RESOURCE_EXHAUSTED']);

/** Operation name -> documented error codes. */
export const STAFF_OPERATION_ERRORS = Object.freeze({
  'staff.set_rules': Object.freeze([ARG, 'FAILED_PRECONDITION']),
  'staff.get_rules': Object.freeze([ARG]),
  'staff.hire': Object.freeze([ARG, 'ALREADY_EXISTS', 'OUT_OF_RANGE']),
  'staff.update_employee': Object.freeze([ARG, 'NOT_FOUND', 'FAILED_PRECONDITION', 'OUT_OF_RANGE']),
  'staff.deactivate': Object.freeze([ARG, 'NOT_FOUND', 'FAILED_PRECONDITION']),
  'staff.get_employee': Object.freeze([ARG, 'NOT_FOUND']),
  'staff.list_employees': Object.freeze([ARG]),
  'staff.add_shift': Object.freeze([ARG, 'ALREADY_EXISTS', 'NOT_FOUND', ...SHIFT_CHECK_CODES]),
  'staff.update_shift': Object.freeze([ARG, 'NOT_FOUND', ...SHIFT_CHECK_CODES]),
  'staff.reassign_shift': Object.freeze([ARG, 'NOT_FOUND', ...SHIFT_CHECK_CODES]),
  'staff.remove_shift': Object.freeze([ARG, 'NOT_FOUND']),
  'staff.week_schedule': Object.freeze([ARG]),
  'staff.timesheet': Object.freeze([ARG, 'NOT_FOUND']),
  'staff.violations': Object.freeze([ARG]),
});

/**
 * True when the code is documented for the operation.
 * @param {string} operation
 * @param {string} code
 * @returns {boolean}
 */
export function isDocumentedStaffError(operation, code) {
  return (STAFF_OPERATION_ERRORS[operation] ?? []).includes(code);
}
