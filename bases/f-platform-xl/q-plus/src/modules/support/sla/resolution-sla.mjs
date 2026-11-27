/**
 * Resolution SLA (§5.4): measured from creation in business time, suspended
 * during pauses, against the target of the current priority.
 */

import { businessDeadline, businessSecondsBetween } from '../calendar/business-clock.mjs';
import { pausesClosedAt, pausesStartedBefore } from '../tickets/pause-ledger.mjs';
import { breachedOr } from './sla-states.mjs';

/**
 * @typedef {object} ResolutionSla
 * @property {number} target_minutes
 * @property {number | null} due epoch seconds, null while pending
 * @property {string} state met | breached | running | paused | cancelled
 * @property {number} elapsed_minutes
 */

/**
 * Reference instant and pauses used for the measure, per status.
 * @param {TicketRecord} ticket
 * @param {number} now
 * @returns {{ reference: number, pauses: Array<[number, number]> }}
 */
export function resolutionBasis(ticket, now) {
  if (ticket.status === 'resolved' || ticket.status === 'closed') {
    const kept = pausesStartedBefore(ticket.pauses, ticket.resolved_at);
    return { reference: ticket.resolved_at, pauses: pausesClosedAt(kept, now) };
  }
  if (ticket.status === 'cancelled') {
    return { reference: ticket.cancelled_at, pauses: pausesClosedAt(ticket.pauses, now) };
  }
  return { reference: now, pauses: pausesClosedAt(ticket.pauses, now) };
}

/**
 * State of the resolution commitment given the elapsed business seconds.
 * @param {string} status
 * @param {number} elapsed
 * @param {number} target seconds
 * @returns {string}
 */
export function resolutionState(status, elapsed, target) {
  const late = elapsed > target;
  switch (status) {
    case 'resolved':
    case 'closed':
      return breachedOr(late, 'met');
    case 'cancelled':
      return breachedOr(late, 'cancelled');
    case 'pending':
      return breachedOr(late, 'paused');
    default:
      return breachedOr(late, 'running');
  }
}

/**
 * Evaluates the resolution SLA at `now`.
 * @param {TicketRecord} ticket
 * @param {BusinessCalendar} calendar
 * @param {SlaPolicy} policy
 * @param {number} now
 * @returns {ResolutionSla}
 */
export function evaluateResolution(ticket, calendar, policy, now) {
  const targetMinutes = policy.resolution_minutes;
  const target = targetMinutes * 60;
  const { reference, pauses } = resolutionBasis(ticket, now);
  const elapsed = businessSecondsBetween(calendar, ticket.created_at, reference, pauses);
  const due = ticket.status === 'pending' ? null : businessDeadline(calendar, ticket.created_at, target, pauses);
  return {
    target_minutes: targetMinutes,
    due,
    state: resolutionState(ticket.status, elapsed, target),
    elapsed_minutes: Math.floor(elapsed / 60),
  };
}
