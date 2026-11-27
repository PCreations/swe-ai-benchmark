import { optionalField } from '../../validation/field-schema.mjs';
import { enumType } from '../../validation/scalar-types.mjs';
import { MONTH_INTERVAL_SPECS } from '../common/period-params.mjs';
import { requireMonthInterval } from '../common/range-checks.mjs';

/** Parameters and checks of `reports.sla_compliance` (doc §5.3). */

/** Priorities in their business order (not alphabetical). */
export const PRIORITY_ORDER = Object.freeze(['low', 'normal', 'high', 'urgent']);

/** Longest accepted interval, in months. */
export const SLA_COMPLIANCE_MAX_MONTHS = 24;

export const SLA_COMPLIANCE_PARAM_SPECS = Object.freeze([
  ...MONTH_INTERVAL_SPECS,
  optionalField('priority', enumType(PRIORITY_ORDER)),
]);

/** Step 3: inverted bounds or more than 24 months. */
export function checkSlaComplianceRange(params) {
  requireMonthInterval(params.from_month, params.to_month, SLA_COMPLIANCE_MAX_MONTHS);
}
