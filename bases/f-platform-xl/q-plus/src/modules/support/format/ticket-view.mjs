/**
 * Rendering of the ticket view (§6) returned by `open_ticket` and
 * `get_ticket`.
 */

import { formatInstant, formatOptionalInstant } from '../time/instants.mjs';
import { renderSlaBlock } from './sla-view.mjs';

/**
 * @param {{ level: number, kind: string, reason: string, at: number }} escalation
 * @returns {object}
 */
export function renderEscalation(escalation) {
  return {
    level: escalation.level,
    kind: escalation.kind,
    reason: escalation.reason,
    at: formatInstant(escalation.at),
  };
}

/**
 * Lifecycle instants of a ticket, formatted.
 * @param {TicketRecord} ticket
 * @returns {object}
 */
export function renderTicketInstants(ticket) {
  return {
    created_at: formatInstant(ticket.created_at),
    updated_at: formatInstant(ticket.updated_at),
    first_response_at: formatOptionalInstant(ticket.first_response_at),
    resolved_at: formatOptionalInstant(ticket.resolved_at),
    closed_at: formatOptionalInstant(ticket.closed_at),
    cancelled_at: formatOptionalInstant(ticket.cancelled_at),
  };
}

/**
 * The complete ticket view, every field present.
 * @param {TicketRecord} ticket
 * @param {TicketSla} sla evaluated at now
 * @returns {object}
 */
export function renderTicketView(ticket, sla) {
  return {
    ticket_id: ticket.ticket_id,
    title: ticket.title,
    requester: ticket.requester,
    priority: ticket.priority,
    status: ticket.status,
    assignee: ticket.assignee,
    tags: [...ticket.tags],
    escalation_level: ticket.escalation_level,
    reopen_count: ticket.reopen_count,
    comment_count: ticket.comments.length,
    ...renderTicketInstants(ticket),
    sla: renderSlaBlock(sla),
    escalations: ticket.escalations.map(renderEscalation),
  };
}
