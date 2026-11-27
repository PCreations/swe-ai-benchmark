/**
 * Ticket reads: single ticket (§8.2) and paginated list (§8.10).
 */

import { renderListRow } from '../format/ticket-summaries.mjs';
import { renderTicketView } from '../format/ticket-view.mjs';
import { compareCodePoints } from '../shared/ordering.mjs';
import { ticketsInIdOrder } from '../state/org-state.mjs';
import { requireTicket } from '../tickets/ticket-guards.mjs';
import { validateArguments } from '../validation/arguments-validator.mjs';
import { LIST_TICKETS_SCHEMA } from '../validation/query-schemas.mjs';
import { GET_TICKET_SCHEMA } from '../validation/ticket-schemas.mjs';

/**
 * `support.get_ticket`.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function getTicket(context, args) {
  const input = validateArguments(args, GET_TICKET_SCHEMA);
  const orgState = context.orgState(input.org);
  const ticket = requireTicket(orgState, input.ticket_id);
  const sla = context.slaEvaluator(orgState).evaluate(ticket, context.now);
  return { ok: true, ...renderTicketView(ticket, sla) };
}

/**
 * True when the ticket passes the equality filters of the request.
 * @param {TicketRecord} ticket
 * @param {{ status?: string, priority?: string, assignee?: string }} filters
 * @returns {boolean}
 */
export function matchesEqualityFilters(ticket, filters) {
  return (
    (filters.status === undefined || ticket.status === filters.status) &&
    (filters.priority === undefined || ticket.priority === filters.priority) &&
    (filters.assignee === undefined || ticket.assignee === filters.assignee)
  );
}

/**
 * Tickets after the cursor that pass every filter, with their SLA.
 * @param {OperationContext} context
 * @param {Record<string, unknown>} input validated arguments
 * @returns {Array<{ ticket: object, sla: object }>}
 */
export function selectListedTickets(context, input) {
  const orgState = context.orgState(input.org);
  const evaluator = context.slaEvaluator(orgState);
  const afterCursor = ticketsInIdOrder(orgState).filter(
    (ticket) => input.cursor === undefined || compareCodePoints(ticket.ticket_id, input.cursor) > 0,
  );
  return afterCursor
    .filter((ticket) => matchesEqualityFilters(ticket, input))
    .map((ticket) => ({ ticket, sla: evaluator.evaluate(ticket, context.now) }))
    .filter(({ sla }) => input.breached === undefined || sla.breached === input.breached);
}

/**
 * `support.list_tickets`: keyset pagination on `ticket_id`.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function listTickets(context, args) {
  const input = validateArguments(args, LIST_TICKETS_SCHEMA);
  const selected = selectListedTickets(context, input);
  const page = selected.slice(0, input.limit);
  const hasMore = selected.length > page.length;
  return {
    ok: true,
    tickets: page.map(({ ticket, sla }) => renderListRow(ticket, sla)),
    next_cursor: hasMore ? page[page.length - 1].ticket.ticket_id : null,
  };
}
