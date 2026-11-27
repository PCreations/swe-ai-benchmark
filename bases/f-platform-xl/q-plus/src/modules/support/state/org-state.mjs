/**
 * State of one organisation: calendar, holidays, SLA policies and tickets.
 * Plain JSON data so that it can be persisted as is.
 */

import { BusinessCalendar } from '../calendar/business-calendar.mjs';
import { DEFAULT_WEEKLY_RANGES } from '../calendar/weekly-ranges.mjs';
import { sortByTextKey } from '../shared/ordering.mjs';
import { createDefaultPolicyTable } from '../sla/sla-policies.mjs';

/**
 * @typedef {object} OrgState
 * @property {number} utc_offset_minutes
 * @property {WorkingRange[]} ranges
 * @property {Record<string, string>} holidays local date -> label
 * @property {Record<string, SlaPolicy>} policies
 * @property {Record<string, object>} tickets ticket_id -> ticket record
 */

/** Maximum number of holidays per organisation. */
export const MAX_HOLIDAYS = 100;

/**
 * An organisation with every default value.
 * @returns {OrgState}
 */
export function createEmptyOrgState() {
  return {
    utc_offset_minutes: 0,
    ranges: DEFAULT_WEEKLY_RANGES.map((range) => ({ ...range })),
    holidays: {},
    policies: createDefaultPolicyTable(),
    tickets: {},
  };
}

/**
 * The business calendar of an organisation.
 * @param {OrgState} orgState
 * @returns {BusinessCalendar}
 */
export function calendarOfOrg(orgState) {
  return new BusinessCalendar({
    offsetMinutes: orgState.utc_offset_minutes,
    ranges: orgState.ranges,
    holidayDates: Object.keys(orgState.holidays),
  });
}

/**
 * Number of holidays of an organisation.
 * @param {OrgState} orgState
 * @returns {number}
 */
export function holidayCountOf(orgState) {
  return Object.keys(orgState.holidays).length;
}

/**
 * Looks a ticket up.
 * @param {OrgState} orgState
 * @param {string} ticketId
 * @returns {object | undefined}
 */
export function findTicket(orgState, ticketId) {
  return Object.prototype.hasOwnProperty.call(orgState.tickets, ticketId) ? orgState.tickets[ticketId] : undefined;
}

/**
 * Every ticket of the organisation, sorted by `ticket_id` code points.
 * @param {OrgState} orgState
 * @returns {object[]}
 */
export function ticketsInIdOrder(orgState) {
  return sortByTextKey(Object.values(orgState.tickets), (ticket) => ticket.ticket_id);
}
