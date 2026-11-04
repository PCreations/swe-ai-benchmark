/**
 * Employee reads (§6.4, §6.5).
 */

import { renderEmployeeIn, renderEmployeesIn } from '../format/employee-view.mjs';
import { keysetPage } from '../shared/keyset-page.mjs';
import { employeesInIdOrder } from '../state/staff-org.mjs';
import { checkArguments } from '../validation/argument-check.mjs';
import { GET_EMPLOYEE_ARGS, LIST_EMPLOYEES_ARGS } from '../validation/employee-schemas.mjs';
import { requireEmployee } from '../employees/employee-guards.mjs';

/**
 * `staff.get_employee`.
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function getEmployee(context, args) {
  const input = checkArguments(args, GET_EMPLOYEE_ARGS);
  const orgState = context.org(input.org);
  return { ok: true, ...renderEmployeeIn(orgState, requireEmployee(orgState, input.employee_id)) };
}

/**
 * True when the employee passes the optional status and skill filters.
 * @param {EmployeeRecord} employee
 * @param {{ status?: string, skill?: string }} filters
 * @returns {boolean}
 */
export function matchesEmployeeFilters(employee, filters) {
  return (
    (filters.status === undefined || employee.status === filters.status) &&
    (filters.skill === undefined || employee.skills.includes(filters.skill))
  );
}

/**
 * `staff.list_employees`: keyset pagination on `employee_id`.
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function listEmployees(context, args) {
  const input = checkArguments(args, LIST_EMPLOYEES_ARGS);
  const orgState = context.org(input.org);
  const page = keysetPage(employeesInIdOrder(orgState), {
    keyOf: (employee) => employee.employee_id,
    cursor: input.cursor,
    limit: input.limit,
    filter: (employee) => matchesEmployeeFilters(employee, input),
  });
  return {
    ok: true,
    employees: renderEmployeesIn(orgState, page.items),
    next_cursor: page.nextCursor,
  };
}
