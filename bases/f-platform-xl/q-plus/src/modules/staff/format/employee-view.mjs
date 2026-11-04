/**
 * Employee view (§3.5).
 */

import { shiftCountOf, shiftCountsByEmployee } from '../state/shift-counts.mjs';

/**
 * @param {EmployeeRecord} employee
 * @param {number} shiftCount number of shifts of the employee, all weeks
 * @returns {object}
 */
export function renderEmployee(employee, shiftCount) {
  return {
    employee_id: employee.employee_id,
    name: employee.name,
    status: employee.status,
    contract_minutes: employee.contract_minutes,
    hourly_rate_cents: employee.hourly_rate_cents,
    skills: [...employee.skills],
    hired_at: employee.hired_at,
    end_date: employee.end_date,
    deactivated_at: employee.deactivated_at,
    shift_count: shiftCount,
  };
}

/**
 * Views of several employees, counting shifts once for the organisation.
 * @param {StaffOrg} orgState
 * @param {EmployeeRecord[]} employees
 * @returns {object[]}
 */
export function renderEmployeesIn(orgState, employees) {
  const counts = shiftCountsByEmployee(orgState);
  return employees.map((employee) => renderEmployee(employee, shiftCountOf(counts, employee.employee_id)));
}

/**
 * View of one employee in its organisation.
 * @param {StaffOrg} orgState
 * @param {EmployeeRecord} employee
 * @returns {object}
 */
export function renderEmployeeIn(orgState, employee) {
  return renderEmployeesIn(orgState, [employee])[0];
}
