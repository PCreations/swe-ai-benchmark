/**
 * Invariants linking employees' contracts to the organisation rules
 * (§3.2): an active employee never has a contract above the weekly maximum.
 */

import { isActiveEmployee } from '../employees/employee-record.mjs';
import { STAFF_ERROR_CODES, failWhen } from '../shared/staff-errors.mjs';

/**
 * True when a contract would exceed the weekly maximum of the rules.
 * @param {number} contractMinutes
 * @param {LabourRules} rules
 * @returns {boolean}
 */
export function contractExceedsRules(contractMinutes, rules) {
  return contractMinutes > rules.max_weekly_minutes;
}

/**
 * True when lowering the weekly maximum would break the invariant for an
 * active employee.
 * @param {Iterable<EmployeeRecord>} employees
 * @param {number} newMaxWeekly
 * @returns {boolean}
 */
export function maximumBelowActiveContract(employees, newMaxWeekly) {
  for (const employee of employees) {
    if (isActiveEmployee(employee) && employee.contract_minutes > newMaxWeekly) {
      return true;
    }
  }
  return false;
}

/**
 * `OUT_OF_RANGE` when a contract would exceed the current weekly maximum
 * (checked by `hire` and by `update_employee` when a contract is supplied).
 * @param {number | undefined} contractMinutes undefined when not supplied
 * @param {LabourRules} rules
 */
export function requireContractWithinRules(contractMinutes, rules) {
  const exceeds = contractMinutes !== undefined && contractExceedsRules(contractMinutes, rules);
  failWhen(exceeds, STAFF_ERROR_CODES.OUT_OF_RANGE, 'contract above weekly maximum');
}
