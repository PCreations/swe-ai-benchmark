/**
 * Weekly reads: schedule (§8.1), timesheet (§8.2) and violations (§8.3).
 */

import { weekViolations } from '../compliance/violation-scan.mjs';
import { renderSchedule } from '../format/schedule-view.mjs';
import { renderTimesheet } from '../format/timesheet-view.mjs';
import { renderViolations } from '../format/violations-view.mjs';
import { computeWeeklyPay } from '../payroll/pay-calculator.mjs';
import { buildWeekSchedule } from '../planning/week-schedule.mjs';
import { EmployeeWeek } from '../shifts/employee-week.mjs';
import { IsoWeekRef } from '../time/iso-week-ref.mjs';
import { checkArguments } from '../validation/argument-check.mjs';
import { TIMESHEET_ARGS, VIOLATIONS_ARGS, WEEK_SCHEDULE_ARGS } from '../validation/report-schemas.mjs';
import { requireEmployee } from '../employees/employee-guards.mjs';

/**
 * `staff.week_schedule`.
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function weekSchedule(context, args) {
  const input = checkArguments(args, WEEK_SCHEDULE_ARGS);
  const week = new IsoWeekRef(input.week);
  return renderSchedule(week, buildWeekSchedule(context.org(input.org), week), input.format);
}

/**
 * `staff.timesheet`: the current contract, tier size and rate apply; an
 * inactive employee is allowed.
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function timesheet(context, args) {
  const input = checkArguments(args, TIMESHEET_ARGS);
  const orgState = context.org(input.org);
  const employee = requireEmployee(orgState, input.employee_id);
  const week = new EmployeeWeek(orgState, employee.employee_id, input.week);
  const pay = computeWeeklyPay({
    worked: week.workedMinutes,
    contract: employee.contract_minutes,
    tier1Size: orgState.rules.overtime_tier1_minutes,
    rateCents: employee.hourly_rate_cents,
  });
  return renderTimesheet(employee, input.week, week.workedMinutes, pay, week.shiftIds);
}

/**
 * `staff.violations`.
 * @param {StaffContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function violations(context, args) {
  const input = checkArguments(args, VIOLATIONS_ARGS);
  return renderViolations(input.week, weekViolations(context.org(input.org), input.week));
}
