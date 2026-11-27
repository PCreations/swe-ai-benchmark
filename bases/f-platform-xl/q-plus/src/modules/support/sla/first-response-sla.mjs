/**
 * First response SLA (§5.3): measured from creation, never paused, against
 * the target of the current priority.
 */

import { businessDeadline } from '../calendar/business-clock.mjs';
import { breachedOr } from './sla-states.mjs';

/**
 * @typedef {object} FirstResponseSla
 * @property {number} target_minutes
 * @property {number} due epoch seconds
 * @property {string} state met | breached | running | cancelled
 */

/**
 * State of the first response commitment.
 * @param {TicketRecord} ticket
 * @param {number} due
 * @param {number} now
 * @returns {string}
 */
export function firstResponseState(ticket, due, now) {
  if (ticket.first_response_at !== null) {
    return ticket.first_response_at <= due ? 'met' : 'breached';
  }
  if (ticket.status === 'cancelled') {
    return breachedOr(ticket.cancelled_at > due, 'cancelled');
  }
  return breachedOr(now > due, 'running');
}

/**
 * Evaluates the first response SLA at `now`.
 * @param {TicketRecord} ticket
 * @param {BusinessCalendar} calendar
 * @param {SlaPolicy} policy
 * @param {number} now
 * @returns {FirstResponseSla}
 */
export function evaluateFirstResponse(ticket, calendar, policy, now) {
  const targetMinutes = policy.first_response_minutes;
  const due = businessDeadline(calendar, ticket.created_at, targetMinutes * 60, []);
  return { target_minutes: targetMinutes, due, state: firstResponseState(ticket, due, now) };
}
