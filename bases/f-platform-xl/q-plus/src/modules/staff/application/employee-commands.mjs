/**
 * Employee writes (§6.1 to §6.3).
 */

import { requireEmployee, requireFreeEmployeeId, requireStillActive } from '../employees/employee-guards.mjs';
import { applyEmployeeChanges, createEmployeeRecord, markDeparted } from '../employees/employee-record.mjs';
import { renderEmployeeIn } from '../format/employee-view.mjs';
import { requireContractWithinRules } from '../rules/rules-policy.mjs';
import { orderedShiftsOf } from '../state/staff-org.mjs';
import { deleteShifts, putEmployee } from '../state/staff-mutations.mjs';
import { checkArguments } from '../validation/argument-check.mjs';
import { DEACTIVATE_ARGS, HIRE_ARGS, UPDATE_EMPLOYEE_ARGS } from '../validation/employee-schemas.mjs';

/**
 * `staff.hire`.
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function hireEmployee(context, args) {
  const input = checkArguments(args, HIRE_ARGS);
  const orgState = context.org(input.org);
  requireFreeEmployeeId(orgState, input.employee_id);
  requireContractWithinRules(input.contract_minutes, orgState.rules);
  const employee = createEmployeeRecord(input, context.at);
  putEmployee(orgState, employee);
  context.persist(input.org, orgState);
  return { ok: true, ...renderEmployeeIn(orgState, employee) };
}

/**
 * `staff.update_employee`: existing shifts are not re-checked (a shift
 * requiring a removed skill stays in place).
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function updateEmployee(context, args) {
  const input = checkArguments(args, UPDATE_EMPLOYEE_ARGS);
  const orgState = context.org(input.org);
  const employee = requireEmployee(orgState, input.employee_id);
  requireStillActive(employee);
  requireContractWithinRules(input.contract_minutes, orgState.rules);
  applyEmployeeChanges(employee, input);
  context.persist(input.org, orgState);
  return { ok: true, ...renderEmployeeIn(orgState, employee) };
}

/**
 * Shifts of the employee dated on or after the effective date, in order.
 * @param {StaffOrg} orgState
 * @param {string} employeeId
 * @param {string} effectiveDate
 * @returns {string[]}
 */
export function shiftsFromDate(orgState, employeeId, effectiveDate) {
  return orderedShiftsOf(orgState, employeeId)
    .filter(({ shift }) => shift.date >= effectiveDate)
    .map(({ shift }) => shift.shift_id);
}

/**
 * `staff.deactivate`: removes the shifts dated on or after the effective
 * date; earlier ones stay for past timesheets. No constraint ties the
 * effective date to the request instant.
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function deactivateEmployee(context, args) {
  const input = checkArguments(args, DEACTIVATE_ARGS);
  const orgState = context.org(input.org);
  const employee = requireEmployee(orgState, input.employee_id);
  requireStillActive(employee);
  const removed = shiftsFromDate(orgState, employee.employee_id, input.effective_date);
  deleteShifts(orgState, removed);
  markDeparted(employee, input.effective_date, context.at);
  context.persist(input.org, orgState);
  return {
    ok: true,
    employee_id: employee.employee_id,
    status: employee.status,
    end_date: employee.end_date,
    removed_shifts: removed,
  };
}
