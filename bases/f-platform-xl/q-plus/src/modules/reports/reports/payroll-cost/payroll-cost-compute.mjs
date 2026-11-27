import { groupFor, sumCounters } from '../../shared/collections.mjs';
import { compareCodePoints } from '../../shared/ordering.mjs';
import { hoursWithinWeeks } from '../common/hours-fields.mjs';
import { averageHourlyCost, costPayrollCouple, PAYROLL_SUM_FIELDS } from './payroll-line.mjs';

/** Rows and totals of `reports.payroll_cost` (doc §5.6). */

/** Sums of a group of couples, with the average recomputed on the sums. */
export function payrollSums(couples) {
  const sums = sumCounters(couples, PAYROLL_SUM_FIELDS);
  return { ...sums, avg_hourly_cost_cents: averageHourlyCost(sums) };
}

/**
 * Identification fields of a payroll row.
 * @param {object} couple first couple of the group
 */
export function payrollRowKey(couple, groupBy) {
  if (groupBy === 'week') return { week: couple.week };
  return { employee_id: couple.employee_id, name: couple.name };
}

/** One row per week or per employee having at least one couple, ascending. */
export function buildPayrollRows(couples, groupBy) {
  const keyField = groupBy === 'week' ? 'week' : 'employee_id';
  const groups = new Map();
  for (const couple of couples) groupFor(groups, couple[keyField], () => []).push(couple);
  const keys = [...groups.keys()].sort(compareCodePoints);
  return keys.map((key) => {
    const group = groups.get(key);
    return { ...payrollRowKey(group[0], groupBy), ...payrollSums(group) };
  });
}

/** @param {{ org: string }} context */
export function computePayrollCost(params, sources, context) {
  const couples = hoursWithinWeeks(sources.staff.weeklyHours(context.org), params).map((hours) =>
    costPayrollCouple(hours, params),
  );
  return {
    rows: buildPayrollRows(couples, params.group_by),
    sections: {},
    totals: payrollSums(couples),
  };
}
