/**
 * The employee record (§3.2), stored as plain JSON.
 */

/**
 * @typedef {object} EmployeeRecord
 * @property {string} employee_id
 * @property {string} name
 * @property {'active' | 'inactive'} status
 * @property {number} contract_minutes
 * @property {number} hourly_rate_cents
 * @property {string[]} skills
 * @property {string} hired_at
 * @property {string | null} end_date
 * @property {string | null} deactivated_at
 */

/** Fields `update_employee` may replace. */
export const EDITABLE_EMPLOYEE_KEYS = Object.freeze(['name', 'contract_minutes', 'hourly_rate_cents', 'skills']);

/**
 * A newly hired, active employee.
 * @param {{ employee_id: string, name: string, contract_minutes: number, hourly_rate_cents: number, skills: string[] }} input
 * @param {string} at request instant
 * @returns {EmployeeRecord}
 */
export function createEmployeeRecord(input, at) {
  return {
    employee_id: input.employee_id,
    name: input.name,
    status: 'active',
    contract_minutes: input.contract_minutes,
    hourly_rate_cents: input.hourly_rate_cents,
    skills: [...input.skills],
    hired_at: at,
    end_date: null,
    deactivated_at: null,
  };
}

/**
 * Replaces the supplied editable fields (`skills` replaces the whole list).
 * @param {EmployeeRecord} employee
 * @param {Record<string, unknown>} changes undefined fields are kept
 */
export function applyEmployeeChanges(employee, changes) {
  for (const key of EDITABLE_EMPLOYEE_KEYS) {
    if (changes[key] !== undefined) {
      employee[key] = Array.isArray(changes[key]) ? [...changes[key]] : changes[key];
    }
  }
}

/**
 * Records a definitive departure.
 * @param {EmployeeRecord} employee
 * @param {string} effectiveDate first day without work
 * @param {string} at request instant
 */
export function markDeparted(employee, effectiveDate, at) {
  employee.status = 'inactive';
  employee.end_date = effectiveDate;
  employee.deactivated_at = at;
}

/**
 * @param {EmployeeRecord} employee
 * @returns {boolean}
 */
export function isActiveEmployee(employee) {
  return employee.status === 'active';
}

/**
 * @param {EmployeeRecord} employee
 * @param {string} skill
 * @returns {boolean}
 */
export function hasSkill(employee, skill) {
  return employee.skills.includes(skill);
}
