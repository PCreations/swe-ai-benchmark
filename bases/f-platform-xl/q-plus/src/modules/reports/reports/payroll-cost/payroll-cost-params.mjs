import { optionalField } from '../../validation/field-schema.mjs';
import { enumType, integerType } from '../../validation/scalar-types.mjs';
import { WEEK_INTERVAL_SPECS } from '../common/period-params.mjs';
import { requireWeekInterval } from '../common/range-checks.mjs';

/** Parameters and checks of `reports.payroll_cost` (doc §5.6). */

/** Longest accepted interval, in weeks. */
export const PAYROLL_COST_MAX_WEEKS = 26;

export const PAYROLL_GROUPINGS = Object.freeze(['week', 'employee']);

export const PAYROLL_COST_PARAM_SPECS = Object.freeze([
  ...WEEK_INTERVAL_SPECS,
  optionalField('overtime_premium_pct', integerType(100, 300), 125),
  optionalField('employer_charge_bp', integerType(0, 10000), 0),
  optionalField('group_by', enumType(PAYROLL_GROUPINGS), 'week'),
]);

/** Step 3: inverted bounds or more than 26 weeks. */
export function checkPayrollCostRange(params) {
  requireWeekInterval(params.from_week, params.to_week, PAYROLL_COST_MAX_WEEKS);
}
