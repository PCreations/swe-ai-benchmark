/**
 * Argument schemas of the planning, timesheet and violation reads (§8).
 */

import { mandatory, optional } from './argument-fields.mjs';
import { oneOf, parseIsoWeek, parseStaffIdentifier } from './value-parsers.mjs';

/** Output formats of the weekly schedule. */
export const SCHEDULE_FORMATS = Object.freeze(['json', 'csv']);

/** `staff.week_schedule` */
export const WEEK_SCHEDULE_ARGS = Object.freeze({
  fields: {
    org: mandatory(parseStaffIdentifier),
    week: mandatory(parseIsoWeek),
    format: optional(oneOf(SCHEDULE_FORMATS), 'json'),
  },
});

/** `staff.timesheet` */
export const TIMESHEET_ARGS = Object.freeze({
  fields: {
    org: mandatory(parseStaffIdentifier),
    employee_id: mandatory(parseStaffIdentifier),
    week: mandatory(parseIsoWeek),
  },
});

/** `staff.violations` */
export const VIOLATIONS_ARGS = Object.freeze({
  fields: { org: mandatory(parseStaffIdentifier), week: mandatory(parseIsoWeek) },
});
