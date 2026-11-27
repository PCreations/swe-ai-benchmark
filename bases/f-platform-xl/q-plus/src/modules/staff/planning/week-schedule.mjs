/**
 * Model of the weekly schedule (§8.1), shared by the JSON and CSV renderings.
 */

import { isActiveEmployee } from '../employees/employee-record.mjs';
import { splitOvertime } from '../payroll/overtime-split.mjs';
import { employeesInIdOrder, weekShiftsOf } from '../state/staff-org.mjs';

/**
 * @typedef {object} ScheduleRow
 * @property {EmployeeRecord} employee
 * @property {Array<{ shift: ShiftRecord, metrics: ShiftMetrics }>} entries shifts of the week, in order
 * @property {number[]} days worked minutes per weekday, Monday first
 * @property {number} worked
 * @property {number} overtime
 * @property {boolean} overMax
 */

/**
 * Worked minutes per day of the week, by start date.
 * @param {Array<{ metrics: ShiftMetrics }>} entries
 * @param {IsoWeekRef} week
 * @returns {number[]}
 */
export function workedPerWeekday(entries, week) {
  const days = [0, 0, 0, 0, 0, 0, 0];
  for (const { metrics } of entries) {
    days[week.dayIndex(metrics.dayNumber)] += metrics.workedMinutes;
  }
  return days;
}

/**
 * One schedule row.
 * @param {EmployeeRecord} employee
 * @param {Array<{ shift: ShiftRecord, metrics: ShiftMetrics }>} entries
 * @param {IsoWeekRef} week
 * @param {LabourRules} rules
 * @returns {ScheduleRow}
 */
export function buildScheduleRow(employee, entries, week, rules) {
  const days = workedPerWeekday(entries, week);
  const worked = days.reduce((sum, minutes) => sum + minutes, 0);
  const { overtime } = splitOvertime(worked, employee.contract_minutes);
  return { employee, entries, days, worked, overtime, overMax: worked > rules.max_weekly_minutes };
}

/**
 * Active employees plus inactive ones with a shift that week, by id.
 * @param {StaffOrg} orgState
 * @param {IsoWeekRef} week
 * @returns {ScheduleRow[]}
 */
export function buildWeekSchedule(orgState, week) {
  const rows = [];
  for (const employee of employeesInIdOrder(orgState)) {
    const entries = weekShiftsOf(orgState, employee.employee_id, week.label);
    if (isActiveEmployee(employee) || entries.length > 0) {
      rows.push(buildScheduleRow(employee, entries, week, orgState.rules));
    }
  }
  return rows;
}

/**
 * Totals over the rendered rows.
 * @param {ScheduleRow[]} rows
 * @returns {{ worked_minutes: number, overtime_minutes: number, shift_count: number }}
 */
export function scheduleTotals(rows) {
  return rows.reduce(
    (totals, row) => ({
      worked_minutes: totals.worked_minutes + row.worked,
      overtime_minutes: totals.overtime_minutes + row.overtime,
      shift_count: totals.shift_count + row.entries.length,
    }),
    { worked_minutes: 0, overtime_minutes: 0, shift_count: 0 },
  );
}
