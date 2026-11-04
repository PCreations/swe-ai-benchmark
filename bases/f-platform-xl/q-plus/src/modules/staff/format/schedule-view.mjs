/**
 * Responses of `staff.week_schedule` (§8.1).
 */

import { renderScheduleCsv } from '../planning/schedule-csv.mjs';
import { scheduleTotals } from '../planning/week-schedule.mjs';
import { renderShift } from './shift-view.mjs';

/**
 * JSON row of an employee.
 * @param {ScheduleRow} row
 * @returns {object}
 */
export function renderScheduleRow(row) {
  return {
    employee_id: row.employee.employee_id,
    name: row.employee.name,
    status: row.employee.status,
    contract_minutes: row.employee.contract_minutes,
    worked_minutes: row.worked,
    overtime_minutes: row.overtime,
    over_max: row.overMax,
    days: [...row.days],
    shifts: row.entries.map(({ shift, metrics }) => renderShift(shift, metrics)),
  };
}

/**
 * Common header of both formats.
 * @param {IsoWeekRef} week
 * @param {string} format
 * @returns {object}
 */
export function scheduleHeader(week, format) {
  return { ok: true, week: week.label, from: week.fromDate, to: week.toDate, format };
}

/**
 * Renders the schedule rows in the requested format.
 * @param {IsoWeekRef} week
 * @param {ScheduleRow[]} rows
 * @param {'json' | 'csv'} format
 * @returns {object}
 */
export function renderSchedule(week, rows, format) {
  const header = scheduleHeader(week, format);
  if (format === 'csv') {
    return { ...header, csv: renderScheduleCsv(rows) };
  }
  return { ...header, employees: rows.map(renderScheduleRow), totals: scheduleTotals(rows) };
}
