/**
 * Compact ticket representations: list rows (§8.10) and the reports API rows
 * (§9).
 */

import { formatInstant, formatOptionalInstant } from '../time/instants.mjs';

/**
 * A row of `support.list_tickets`.
 * @param {TicketRecord} ticket
 * @param {TicketSla} sla
 * @returns {object}
 */
export function renderListRow(ticket, sla) {
  return {
    ticket_id: ticket.ticket_id,
    title: ticket.title,
    status: ticket.status,
    priority: ticket.priority,
    assignee: ticket.assignee,
    created_at: formatInstant(ticket.created_at),
    first_response_state: sla.firstResponse.state,
    resolution_state: sla.resolution.state,
    resolution_due: formatOptionalInstant(sla.resolution.due),
  };
}

/**
 * A row of `api.tickets(org, at)`.
 * @param {TicketRecord} ticket
 * @param {TicketSla} sla
 * @returns {object}
 */
export function renderReportRow(ticket, sla) {
  return {
    ticket_id: ticket.ticket_id,
    requester: ticket.requester,
    status: ticket.status,
    priority: ticket.priority,
    assignee: ticket.assignee,
    escalation_level: ticket.escalation_level,
    created_at: formatInstant(ticket.created_at),
    first_response_at: formatOptionalInstant(ticket.first_response_at),
    resolved_at: formatOptionalInstant(ticket.resolved_at),
    first_response: { due: formatInstant(sla.firstResponse.due), state: sla.firstResponse.state },
    resolution: {
      due: formatOptionalInstant(sla.resolution.due),
      state: sla.resolution.state,
      elapsed_minutes: sla.resolution.elapsed_minutes,
    },
    sla_met: !sla.breached,
  };
}
