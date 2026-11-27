import { requiredField } from '../../validation/field-schema.mjs';
import { MONTH_TYPE, WEEK_TYPE } from '../../validation/temporal-types.mjs';

/** Parameter specs shared by several reports. */

/** `from_month`, `to_month`: months, mandatory. */
export const MONTH_INTERVAL_SPECS = Object.freeze([
  requiredField('from_month', MONTH_TYPE),
  requiredField('to_month', MONTH_TYPE),
]);

/** `from_week`, `to_week`: weeks, mandatory. */
export const WEEK_INTERVAL_SPECS = Object.freeze([
  requiredField('from_week', WEEK_TYPE),
  requiredField('to_week', WEEK_TYPE),
]);

/**
 * True when a week lies in the inclusive interval [from_week, to_week].
 * @param {{ from_week: string, to_week: string }} params
 */
export function isWeekInParams(week, params) {
  return week >= params.from_week && week <= params.to_week;
}

/**
 * True when a month lies in the inclusive interval [from_month, to_month].
 * @param {{ from_month: string, to_month: string }} params
 */
export function isMonthInParams(month, params) {
  return month >= params.from_month && month <= params.to_month;
}
