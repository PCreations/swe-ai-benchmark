/**
 * Rows returned by the read-only API (§9).
 */

import { splitOvertime } from '../payroll/overtime-split.mjs';

/**
 * Row of `api.employees(org)`.
 * @param {EmployeeRecord} employee
 * @returns {object}
 */
export function renderEmployeeSummary(employee) {
  return {
    employee_id: employee.employee_id,
    name: employee.name,
    status: employee.status,
    contract_minutes: employee.contract_minutes,
    hourly_rate_cents: employee.hourly_rate_cents,
  };
}

/**
 * Row of `api.weeklyHours(org)`, with the current contract.
 * @param {EmployeeRecord} employee
 * @param {{ week: string, worked: number, count: number }} bucket
 * @returns {object}
 */
export function renderWeeklyHours(employee, bucket) {
  const { regular, overtime } = splitOvertime(bucket.worked, employee.contract_minutes);
  return {
    employee_id: employee.employee_id,
    week: bucket.week,
    worked_minutes: bucket.worked,
    regular_minutes: regular,
    overtime_minutes: overtime,
    shift_count: bucket.count,
  };
}
