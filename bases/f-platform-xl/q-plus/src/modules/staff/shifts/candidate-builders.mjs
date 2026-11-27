/**
 * Construction of the candidate shift of each write operation (§4, §7) and
 * of the context in which C1 to C8 are evaluated.
 */

import { otherShiftRecords } from '../state/staff-org.mjs';
import { createShiftRecord, shiftWithChanges } from './shift-record.mjs';

/**
 * `add_shift`: the shift described by the arguments, `forced = force`.
 * @param {Record<string, unknown>} input validated arguments
 * @returns {ShiftRecord}
 */
export function candidateForAdd(input) {
  return createShiftRecord(input);
}

/**
 * `update_shift`: the current shift with the supplied fields replaced; the
 * `forced` flag follows the new `force` (an unforced update clears it).
 * @param {ShiftRecord} current
 * @param {Record<string, unknown>} input validated arguments
 * @returns {ShiftRecord}
 */
export function candidateForUpdate(current, input) {
  return { ...shiftWithChanges(current, input), forced: input.force };
}

/**
 * `reassign_shift`: the same shift given to another employee.
 * @param {ShiftRecord} current
 * @param {string} employeeId new employee
 * @param {boolean} force
 * @returns {ShiftRecord}
 */
export function candidateForReassign(current, employeeId, force) {
  return { ...current, employee_id: employeeId, forced: force };
}

/**
 * The review of a candidate: its employee's other shifts exclude the
 * candidate's own id (the modified shift for update and reassign).
 * @param {StaffOrg} orgState
 * @param {ShiftRecord} candidate
 * @param {EmployeeRecord} employee
 * @param {boolean} force
 * @returns {CandidateReview}
 */
export function buildCandidateReview(orgState, candidate, employee, force) {
  return {
    candidate,
    employee,
    others: otherShiftRecords(orgState, employee.employee_id, candidate.shift_id),
    rules: orgState.rules,
    force,
  };
}
