/**
 * Shift creation and modification (§7.1, §7.2).
 */

import { buildCandidateReview, candidateForAdd, candidateForUpdate } from '../shifts/candidate-builders.mjs';
import { reviewCandidate } from '../shifts/candidate-checks.mjs';
import { requireFreeShiftId, requireShift } from '../shifts/shift-guards.mjs';
import { checkArguments } from '../validation/argument-check.mjs';
import { ADD_SHIFT_ARGS, UPDATE_SHIFT_ARGS } from '../validation/shift-schemas.mjs';
import { requireEmployee } from '../employees/employee-guards.mjs';
import { commitShift } from './shift-responses.mjs';

/**
 * `staff.add_shift`: ALREADY_EXISTS, NOT_FOUND, then C1 to C8.
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function addShift(context, args) {
  const input = checkArguments(args, ADD_SHIFT_ARGS);
  const orgState = context.org(input.org);
  requireFreeShiftId(orgState, input.shift_id);
  const employee = requireEmployee(orgState, input.employee_id);
  const candidate = candidateForAdd(input);
  const metrics = reviewCandidate(buildCandidateReview(orgState, candidate, employee, input.force));
  return commitShift(context, input.org, orgState, { candidate, metrics });
}

/**
 * `staff.update_shift`: the candidate is the current shift with the supplied
 * fields replaced; it is fully re-checked and `forced` follows `force`.
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function updateShift(context, args) {
  const input = checkArguments(args, UPDATE_SHIFT_ARGS);
  const orgState = context.org(input.org);
  const current = requireShift(orgState, input.shift_id);
  const employee = requireEmployee(orgState, current.employee_id);
  const candidate = candidateForUpdate(current, input);
  const metrics = reviewCandidate(buildCandidateReview(orgState, candidate, employee, input.force));
  return commitShift(context, input.org, orgState, { candidate, metrics });
}
