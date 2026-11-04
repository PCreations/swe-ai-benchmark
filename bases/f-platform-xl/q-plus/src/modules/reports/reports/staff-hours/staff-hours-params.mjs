import { failNotFound } from '../../shared/reports-error.mjs';
import { optionalField } from '../../validation/field-schema.mjs';
import { EMPLOYEE_ID_TYPE, enumType } from '../../validation/scalar-types.mjs';
import { WEEK_INTERVAL_SPECS } from '../common/period-params.mjs';
import { requireWeekInterval } from '../common/range-checks.mjs';

/** Parameters and checks of `reports.staff_hours` (doc §5.5). */

/** Longest accepted interval, in weeks. */
export const STAFF_HOURS_MAX_WEEKS = 26;

export const STAFF_HOURS_PARAM_SPECS = Object.freeze([
  ...WEEK_INTERVAL_SPECS,
  optionalField('employee_id', EMPLOYEE_ID_TYPE),
  optionalField('status', enumType(['active', 'inactive'])),
]);

/** Step 3: inverted bounds or more than 26 weeks. */
export function checkStaffHoursRange(params) {
  requireWeekInterval(params.from_week, params.to_week, STAFF_HOURS_MAX_WEEKS);
}

/**
 * Step 4: NOT_FOUND when `employee_id` is given and unknown in the org.
 * @param {{ org: string }} context
 */
export function checkStaffEmployeeExists(params, sources, context) {
  if (params.employee_id === null) return;
  const employees = sources.staff.employees(context.org);
  if (!employees.some((employee) => employee.employee_id === params.employee_id)) failNotFound();
}
