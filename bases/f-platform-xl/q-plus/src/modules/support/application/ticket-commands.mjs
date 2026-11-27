/**
 * Ticket writes other than comments, transitions and escalations: opening
 * (§8.1), assignment (§8.3) and priority change (§8.5).
 */

import { renderSlaBlock } from '../format/sla-view.mjs';
import { renderTicketView } from '../format/ticket-view.mjs';
import { ALREADY_EXISTS, CONFLICT, RESOURCE_EXHAUSTED, refuseWhen } from '../shared/errors.mjs';
import { findTicket } from '../state/org-state.mjs';
import { createTicketRecord, touchTicket } from '../tickets/ticket-record.mjs';
import {
  MAX_ACTIVE_TICKETS_PER_REQUESTER,
  activeTicketCount,
  requireActive,
  requireNotTerminal,
  requireTicket,
} from '../tickets/ticket-guards.mjs';
import { applyStatusChange } from '../tickets/status-machine.mjs';
import { validateArguments } from '../validation/arguments-validator.mjs';
import { ASSIGN_SCHEMA, OPEN_TICKET_SCHEMA, SET_PRIORITY_SCHEMA } from '../validation/ticket-schemas.mjs';

/**
 * `support.open_ticket`.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function openTicket(context, args) {
  const input = validateArguments(args, OPEN_TICKET_SCHEMA);
  const orgState = context.orgState(input.org);
  refuseWhen(findTicket(orgState, input.ticket_id) !== undefined, ALREADY_EXISTS, 'ticket exists');
  const active = activeTicketCount(orgState, input.requester);
  refuseWhen(active >= MAX_ACTIVE_TICKETS_PER_REQUESTER, RESOURCE_EXHAUSTED, 'too many active tickets');
  const ticket = createTicketRecord(input, context.now);
  orgState.tickets[ticket.ticket_id] = ticket;
  context.commit(input.org, orgState);
  const sla = context.slaEvaluator(orgState).evaluate(ticket, context.now);
  return { ok: true, ...renderTicketView(ticket, sla) };
}

/**
 * `support.assign`: assigns or unassigns; assigning a `new` ticket opens it.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function assignTicket(context, args) {
  const input = validateArguments(args, ASSIGN_SCHEMA);
  const orgState = context.orgState(input.org);
  const ticket = requireTicket(orgState, input.ticket_id);
  requireNotTerminal(ticket);
  refuseWhen(input.assignee === ticket.assignee, CONFLICT, 'same assignee');
  ticket.assignee = input.assignee;
  if (ticket.status === 'new' && input.assignee !== null) {
    applyStatusChange(ticket, 'open', context.now);
  }
  touchTicket(ticket, context.now);
  context.commit(input.org, orgState);
  return { ok: true, ticket_id: ticket.ticket_id, assignee: ticket.assignee, status: ticket.status };
}

/**
 * `support.set_priority`: SLA targets follow the new priority retroactively.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function setTicketPriority(context, args) {
  const input = validateArguments(args, SET_PRIORITY_SCHEMA);
  const orgState = context.orgState(input.org);
  const ticket = requireTicket(orgState, input.ticket_id);
  requireActive(ticket);
  refuseWhen(input.priority === ticket.priority, CONFLICT, 'same priority');
  ticket.priority = input.priority;
  touchTicket(ticket, context.now);
  context.commit(input.org, orgState);
  const sla = context.slaEvaluator(orgState).evaluate(ticket, context.now);
  return { ok: true, ticket_id: ticket.ticket_id, priority: ticket.priority, sla: renderSlaBlock(sla) };
}
