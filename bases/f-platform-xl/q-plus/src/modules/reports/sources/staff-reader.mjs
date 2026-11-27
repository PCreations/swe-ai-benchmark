/**
 * Reads of `staff` used by the reports (doc §3.3), through the `api`
 * documented in staff §9.
 *
 * @typedef {object} EmployeeFacts
 * @property {string} employee_id
 * @property {string} name
 * @property {string} status
 * @property {number} contract_minutes
 * @property {number} hourly_rate_cents
 *
 * @typedef {object} WeeklyHours
 * @property {string} employee_id
 * @property {string} name current name of the employee
 * @property {string} status current status of the employee
 * @property {number} hourly_rate_cents current rate of the employee
 * @property {string} week
 * @property {number} shift_count
 * @property {number} worked_minutes
 * @property {number} regular_minutes
 * @property {number} overtime_minutes
 */

/**
 * Joins one weekly-hours element with the current facts of its employee.
 * @param {object} hours element of `api.weeklyHours`
 */
export function joinWeeklyHours(hours, employee) {
  return {
    employee_id: hours.employee_id,
    name: employee.name,
    status: employee.status,
    hourly_rate_cents: employee.hourly_rate_cents,
    week: hours.week,
    shift_count: hours.shift_count,
    worked_minutes: hours.worked_minutes,
    regular_minutes: hours.regular_minutes,
    overtime_minutes: hours.overtime_minutes,
  };
}

/** Weekly hours of every employee, joined with the employee facts. */
export function readWeeklyHours(api, org) {
  const employees = new Map(api.employees(org).map((employee) => [employee.employee_id, employee]));
  return api.weeklyHours(org).map((hours) => joinWeeklyHours(hours, employees.get(hours.employee_id)));
}

/**
 * @param {object} api staff api
 * @returns {object} the staff reader
 */
export function createStaffReader(api) {
  return Object.freeze({
    /** @returns {EmployeeFacts[]} */
    employees: (org) => api.employees(org),
    /** @returns {WeeklyHours[]} */
    weeklyHours: (org) => readWeeklyHours(api, org),
  });
}
