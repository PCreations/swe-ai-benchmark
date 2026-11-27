import { countDistinct, groupFor, pickFields, sumCounters } from '../../shared/collections.mjs';
import { byTextAscending, compareCodePoints, sortedCopy, thenBy } from '../../shared/ordering.mjs';
import { HOURS_SUM_FIELDS, hoursWithinWeeks } from '../common/hours-fields.mjs';

/** Rows, subtotals and totals of `reports.staff_hours` (doc §5.5). */

/** Fields of a detail row, in output order. */
export const STAFF_HOURS_ROW_FIELDS = Object.freeze(['employee_id', 'name', 'week', ...HOURS_SUM_FIELDS]);

/** Weekly hours in the interval, filtered by employee and current status. */
export function selectStaffHours(weeklyHours, params) {
  return hoursWithinWeeks(weeklyHours, params).filter(
    (hours) =>
      (params.employee_id === null || hours.employee_id === params.employee_id) &&
      (params.status === null || hours.status === params.status),
  );
}

/** Groups rows by a key field, keys sorted ascending by code points. */
export function groupRowsBy(rows, field) {
  const groups = new Map();
  for (const row of rows) groupFor(groups, row[field], () => []).push(row);
  return [...groups.entries()].sort((a, b) => compareCodePoints(a[0], b[0]));
}

/** `by_employee` subtotals. */
export function buildEmployeeHoursSubtotals(rows) {
  return groupRowsBy(rows, 'employee_id').map(([employeeId, group]) => ({
    employee_id: employeeId,
    name: group[0].name,
    weeks: group.length,
    ...sumCounters(group, HOURS_SUM_FIELDS),
  }));
}

/** `by_week` subtotals. */
export function buildWeekHoursSubtotals(rows) {
  return groupRowsBy(rows, 'week').map(([week, group]) => ({
    week,
    employees: group.length,
    ...sumCounters(group, HOURS_SUM_FIELDS),
  }));
}

/** @param {{ org: string }} context */
export function computeStaffHours(params, sources, context) {
  const selected = selectStaffHours(sources.staff.weeklyHours(context.org), params);
  const rows = sortedCopy(
    selected.map((hours) => pickFields(hours, STAFF_HOURS_ROW_FIELDS)),
    thenBy(byTextAscending('employee_id'), byTextAscending('week')),
  );
  return {
    rows,
    sections: { by_employee: buildEmployeeHoursSubtotals(rows), by_week: buildWeekHoursSubtotals(rows) },
    totals: { weeks: countDistinct(rows, 'week'), ...sumCounters(rows, HOURS_SUM_FIELDS) },
  };
}
