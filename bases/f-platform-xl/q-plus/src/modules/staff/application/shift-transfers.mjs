/**
 * Shift reassignment and removal (§7.3, §7.4).
 */

import { buildCandidateReview, candidateForReassign } from '../shifts/candidate-builders.mjs';
import { reviewCandidate } from '../shifts/candidate-checks.mjs';
import { requireDifferentOwner, requireShift } from '../shifts/shift-guards.mjs';
import { measureShift } from '../shifts/shift-metrics.mjs';
import { deleteShifts } from '../state/staff-mutations.mjs';
import { checkArguments } from '../validation/argument-check.mjs';
import { REASSIGN_SHIFT_ARGS, REMOVE_SHIFT_ARGS } from '../validation/shift-schemas.mjs';
import { requireEmployee } from '../employees/employee-guards.mjs';
import { commitShift } from './shift-responses.mjs';

/**
 * `staff.reassign_shift`: unknown shift, unknown employee, same employee,
 * then C1 to C8 for the new employee.
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function reassignShift(context, args) {
  const input = checkArguments(args, REASSIGN_SHIFT_ARGS);
  const orgState = context.org(input.org);
  const current = requireShift(orgState, input.shift_id);
  const employee = requireEmployee(orgState, input.employee_id);
  requireDifferentOwner(current, employee.employee_id);
  const candidate = candidateForReassign(current, employee.employee_id, input.force);
  const metrics = reviewCandidate(buildCandidateReview(orgState, candidate, employee, input.force));
  const extra = { previous_employee_id: current.employee_id };
  return commitShift(context, input.org, orgState, { candidate, metrics, extra });
}

/**
 * `staff.remove_shift`: allowed even for an inactive employee.
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function removeShift(context, args) {
  const input = checkArguments(args, REMOVE_SHIFT_ARGS);
  const orgState = context.org(input.org);
  const shift = requireShift(orgState, input.shift_id);
  deleteShifts(orgState, [shift.shift_id]);
  context.persist(input.org, orgState);
  return { ok: true, shift_id: shift.shift_id, employee_id: shift.employee_id, week: measureShift(shift).week };
}
