/**
 * Configuration writes (§7.1 to §7.4): calendar, holidays, SLA policies.
 */

import { hasOverlappingRanges, sortWeeklyRanges } from '../calendar/weekly-ranges.mjs';
import { renderCalendarView } from '../format/calendar-view.mjs';
import {
  ALREADY_EXISTS,
  CONFLICT,
  FAILED_PRECONDITION,
  NOT_FOUND,
  RESOURCE_EXHAUSTED,
  refuseWhen,
} from '../shared/errors.mjs';
import { MAX_HOLIDAYS, holidayCountOf } from '../state/org-state.mjs';
import { validateArguments } from '../validation/arguments-validator.mjs';
import {
  ADD_HOLIDAY_SCHEMA,
  REMOVE_HOLIDAY_SCHEMA,
  SET_CALENDAR_SCHEMA,
  SET_SLA_POLICY_SCHEMA,
} from '../validation/config-schemas.mjs';

/**
 * `support.set_calendar`: replaces the offset and every working range.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function setCalendar(context, args) {
  const input = validateArguments(args, SET_CALENDAR_SCHEMA);
  refuseWhen(hasOverlappingRanges(input.hours), CONFLICT, 'overlapping ranges');
  refuseWhen(input.hours.length === 0, FAILED_PRECONDITION, 'empty calendar');
  const orgState = context.orgState(input.org);
  orgState.utc_offset_minutes = input.utc_offset_minutes;
  orgState.ranges = sortWeeklyRanges(input.hours);
  context.commit(input.org, orgState);
  return { ok: true, ...renderCalendarView(input.org, orgState) };
}

/**
 * `support.add_holiday`.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function addHoliday(context, args) {
  const input = validateArguments(args, ADD_HOLIDAY_SCHEMA);
  const orgState = context.orgState(input.org);
  refuseWhen(Object.hasOwn(orgState.holidays, input.date), ALREADY_EXISTS, 'holiday exists');
  refuseWhen(holidayCountOf(orgState) >= MAX_HOLIDAYS, RESOURCE_EXHAUSTED, 'too many holidays');
  orgState.holidays[input.date] = input.label;
  context.commit(input.org, orgState);
  return { ok: true, date: input.date, label: input.label, holiday_count: holidayCountOf(orgState) };
}

/**
 * `support.remove_holiday`.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function removeHoliday(context, args) {
  const input = validateArguments(args, REMOVE_HOLIDAY_SCHEMA);
  const orgState = context.orgState(input.org);
  refuseWhen(!Object.hasOwn(orgState.holidays, input.date), NOT_FOUND, 'not a holiday');
  delete orgState.holidays[input.date];
  context.commit(input.org, orgState);
  return { ok: true, date: input.date, holiday_count: holidayCountOf(orgState) };
}

/**
 * `support.set_sla_policy`: replaces the targets of one priority.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function setSlaPolicy(context, args) {
  const input = validateArguments(args, SET_SLA_POLICY_SCHEMA);
  const orgState = context.orgState(input.org);
  orgState.policies[input.priority] = {
    first_response_minutes: input.first_response_minutes,
    resolution_minutes: input.resolution_minutes,
  };
  context.commit(input.org, orgState);
  return {
    ok: true,
    priority: input.priority,
    first_response_minutes: input.first_response_minutes,
    resolution_minutes: input.resolution_minutes,
  };
}
