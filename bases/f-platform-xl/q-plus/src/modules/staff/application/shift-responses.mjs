/**
 * Shared ending of the shift write services: storing the accepted candidate
 * and the response with `week_worked_minutes`.
 */

import { renderShift } from '../format/shift-view.mjs';
import { EmployeeWeek } from '../shifts/employee-week.mjs';
import { putShift } from '../state/staff-mutations.mjs';

/**
 * `{ ok, <shift view>, ...extra, week_worked_minutes }` after the effect.
 * @param {StaffOrg} orgState
 * @param {ShiftRecord} shift
 * @param {ShiftMetrics} metrics
 * @param {object} [extra] fields inserted before `week_worked_minutes`
 * @returns {object}
 */
export function shiftWriteResponse(orgState, shift, metrics, extra = {}) {
  return {
    ok: true,
    ...renderShift(shift, metrics),
    ...extra,
    week_worked_minutes: new EmployeeWeek(orgState, shift.employee_id, metrics.week).workedMinutes,
  };
}

/**
 * Stores the accepted candidate, persists, and renders the response.
 * @param {StaffContext} context
 * @param {string} org
 * @param {StaffOrg} orgState
 * @param {{ candidate: ShiftRecord, metrics: ShiftMetrics, extra?: object }} accepted
 * @returns {object}
 */
export function commitShift(context, org, orgState, { candidate, metrics, extra }) {
  putShift(orgState, candidate);
  context.persist(org, orgState);
  return shiftWriteResponse(orgState, candidate, metrics, extra);
}
