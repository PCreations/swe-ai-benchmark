/**
 * Read-only API for other modules (§9). Never mutates, bypasses the protocol.
 */

import { renderEmployeeSummary, renderWeeklyHours } from '../format/report-rows.mjs';
import { compareByCodePoints } from '../shared/text-order.mjs';
import { employeesInIdOrder, orderedShiftsOf } from '../state/staff-org.mjs';

/**
 * Worked minutes and shift count per ISO week, weeks by code points (which
 * is chronological for four-digit years).
 * @param {Array<{ metrics: ShiftMetrics }>} ordered
 * @returns {Array<{ week: string, worked: number, count: number }>}
 */
export function groupByWeek(ordered) {
  const byWeek = new Map();
  for (const { metrics } of ordered) {
    const bucket = byWeek.get(metrics.week) ?? { week: metrics.week, worked: 0, count: 0 };
    bucket.worked += metrics.workedMinutes;
    bucket.count += 1;
    byWeek.set(metrics.week, bucket);
  }
  return [...byWeek.values()].sort((x, y) => compareByCodePoints(x.week, y.week));
}

/**
 * Weekly hours rows of one employee (weeks with at least one shift).
 * @param {StaffOrg} orgState
 * @param {EmployeeRecord} employee
 * @returns {object[]}
 */
export function weeklyHoursOf(orgState, employee) {
  return groupByWeek(orderedShiftsOf(orgState, employee.employee_id)).map((bucket) => renderWeeklyHours(employee, bucket));
}

/**
 * Builds the `api` object: `orgs()`, `employees(org)`, `weeklyHours(org)`.
 * @param {StaffStore} store
 * @returns {{ orgs: Function, employees: Function, weeklyHours: Function }}
 */
export function createStaffApi(store) {
  const rosterOf = (org) => (store.isKnown(org) ? employeesInIdOrder(store.read(org)) : []);
  return Object.freeze({
    orgs: () => store.knownOrgs(),
    employees: (org) => rosterOf(org).map(renderEmployeeSummary),
    weeklyHours: (org) => rosterOf(org).flatMap((employee) => weeklyHoursOf(store.read(org), employee)),
  });
}
