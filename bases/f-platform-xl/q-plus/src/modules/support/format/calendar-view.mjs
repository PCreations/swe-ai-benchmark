/**
 * Rendering of an organisation's calendar (§7.5).
 */

import { sortWeeklyRanges, totalWeeklyMinutes } from '../calendar/weekly-ranges.mjs';
import { sortByTextKey } from '../shared/ordering.mjs';
import { listPolicies } from '../sla/sla-policies.mjs';
import { WEEKDAY_CODES, formatClock } from '../time/day-clock.mjs';

/**
 * @param {WorkingRange} range
 * @returns {{ day: string, start: string, end: string }}
 */
export function renderWorkingRange(range) {
  return { day: WEEKDAY_CODES[range.day], start: formatClock(range.start), end: formatClock(range.end) };
}

/**
 * Holidays sorted by date.
 * @param {Record<string, string>} holidays
 * @returns {Array<{ date: string, label: string }>}
 */
export function renderHolidays(holidays) {
  const dates = sortByTextKey(Object.keys(holidays), (date) => date);
  return dates.map((date) => ({ date, label: holidays[date] }));
}

/**
 * The calendar response body (without `ok`).
 * @param {string} org
 * @param {OrgState} orgState
 * @returns {object}
 */
export function renderCalendarView(org, orgState) {
  return {
    org,
    utc_offset_minutes: orgState.utc_offset_minutes,
    hours: sortWeeklyRanges(orgState.ranges).map(renderWorkingRange),
    weekly_minutes: totalWeeklyMinutes(orgState.ranges),
    holidays: renderHolidays(orgState.holidays),
    policies: listPolicies(orgState.policies),
  };
}
