/**
 * The shifts of one employee in one ISO week, with their totals: the unit of
 * the timesheet, the weekly load check and `week_worked_minutes`. Every
 * minute of a shift counts in the week of its start date.
 */

import { weekShiftsOf } from '../state/staff-org.mjs';
import { totalWorkedMinutes } from './shift-metrics.mjs';

/** One employee's week. */
export class EmployeeWeek {
  /**
   * @param {StaffOrg} orgState
   * @param {string} employeeId
   * @param {string} week ISO week label
   */
  constructor(orgState, employeeId, week) {
    this.employeeId = employeeId;
    this.week = week;
    /** @type {Array<{ shift: ShiftRecord, metrics: ShiftMetrics }>} */
    this.entries = weekShiftsOf(orgState, employeeId, week);
  }

  /** Total worked minutes of the week. */
  get workedMinutes() {
    return totalWorkedMinutes(this.entries.map((entry) => entry.metrics));
  }

  /** Shift identifiers, in shift order. */
  get shiftIds() {
    return this.entries.map((entry) => entry.shift.shift_id);
  }
}
