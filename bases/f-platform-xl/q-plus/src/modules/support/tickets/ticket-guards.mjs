/**
 * Preconditions shared by ticket operations, each raising its documented code.
 */

import { SUPPORT_ERROR_CODES, refuseWhen } from '../shared/errors.mjs';
import { findTicket } from '../state/org-state.mjs';
import { isActiveStatus, isTerminalStatus } from './ticket-vocabulary.mjs';

/** Maximum number of active tickets per requester and organisation. */
export const MAX_ACTIVE_TICKETS_PER_REQUESTER = 5;

/**
 * The ticket, or `NOT_FOUND`.
 * @param {OrgState} orgState
 * @param {string} ticketId
 * @returns {TicketRecord}
 */
export function requireTicket(orgState, ticketId) {
  const ticket = findTicket(orgState, ticketId);
  refuseWhen(ticket === undefined, SUPPORT_ERROR_CODES.NOT_FOUND, 'unknown ticket');
  return ticket;
}

/**
 * `FAILED_PRECONDITION` when the ticket is closed or cancelled.
 * @param {TicketRecord} ticket
 */
export function requireNotTerminal(ticket) {
  refuseWhen(isTerminalStatus(ticket.status), SUPPORT_ERROR_CODES.FAILED_PRECONDITION, 'terminal ticket');
}

/**
 * `FAILED_PRECONDITION` when the ticket is not new, open or pending.
 * @param {TicketRecord} ticket
 */
export function requireActive(ticket) {
  refuseWhen(!isActiveStatus(ticket.status), SUPPORT_ERROR_CODES.FAILED_PRECONDITION, 'inactive ticket');
}

/**
 * Number of active tickets opened by a requester.
 * @param {OrgState} orgState
 * @param {string} requester
 * @returns {number}
 */
export function activeTicketCount(orgState, requester) {
  return Object.values(orgState.tickets).filter(
    (ticket) => ticket.requester === requester && isActiveStatus(ticket.status),
  ).length;
}
