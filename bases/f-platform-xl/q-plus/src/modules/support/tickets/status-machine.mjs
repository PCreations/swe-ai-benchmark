/**
 * Ticket state machine (§4): the table of explicit transitions, their extra
 * conditions, and the effects of any status change, explicit or implicit.
 */

import { SUPPORT_ERROR_CODES, refuseWhen } from '../shared/errors.mjs';
import { closeRunningPause, openPause } from './pause-ledger.mjs';
import { isPausingStatus } from './ticket-vocabulary.mjs';

/** Explicit transitions allowed by `support.transition`. */
export const TRANSITION_TABLE = Object.freeze({
  new: Object.freeze(['open', 'pending', 'resolved', 'cancelled']),
  open: Object.freeze(['pending', 'resolved', 'cancelled']),
  pending: Object.freeze(['open', 'resolved', 'cancelled']),
  resolved: Object.freeze(['open', 'closed']),
  closed: Object.freeze([]),
  cancelled: Object.freeze([]),
});

/**
 * @param {string} from
 * @param {string} to
 * @returns {boolean}
 */
export function isListedTransition(from, to) {
  return TRANSITION_TABLE[from].includes(to);
}

/**
 * Checks an explicit transition in the documented order (after NOT_FOUND):
 * same status, unlisted transition, missing assignee, missing first response.
 * @param {TicketRecord} ticket
 * @param {string} target
 */
export function assertExplicitTransition(ticket, target) {
  const { FAILED_PRECONDITION, CONFLICT } = SUPPORT_ERROR_CODES;
  refuseWhen(target === ticket.status, CONFLICT, 'same status');
  refuseWhen(!isListedTransition(ticket.status, target), FAILED_PRECONDITION, 'transition not allowed');
  refuseWhen(target === 'open' && ticket.assignee === null, FAILED_PRECONDITION, 'no assignee');
  refuseWhen(target === 'resolved' && ticket.first_response_at === null, FAILED_PRECONDITION, 'no first response');
}

/**
 * Applies the effects of a status change `S -> T` at `now`, in the
 * documented order. Conditions are not checked here.
 * @param {TicketRecord} ticket
 * @param {string} target
 * @param {number} now
 */
export function applyStatusChange(ticket, target, now) {
  const source = ticket.status;
  if (isPausingStatus(source)) {
    closeRunningPause(ticket, now);
  }
  if (isPausingStatus(target)) {
    openPause(ticket, now);
  }
  if (target === 'resolved') {
    ticket.resolved_at = now;
  }
  if (target === 'open' && source === 'resolved') {
    ticket.resolved_at = null;
    ticket.reopen_count += 1;
  }
  recordTerminalInstant(ticket, target, now);
  ticket.status = target;
}

/**
 * Sets `closed_at` or `cancelled_at` when entering a terminal status.
 * @param {TicketRecord} ticket
 * @param {string} target
 * @param {number} now
 */
function recordTerminalInstant(ticket, target, now) {
  if (target === 'closed') {
    ticket.closed_at = now;
  } else if (target === 'cancelled') {
    ticket.cancelled_at = now;
  }
}
