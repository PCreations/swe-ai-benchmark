/**
 * Reads of `support` used by the reports (doc §3.2), through the `api`
 * documented in support §9.
 *
 * @typedef {object} TicketFacts
 * @property {string} ticket_id
 * @property {string} status
 * @property {string} priority current priority
 * @property {string | null} assignee
 * @property {number} escalation_level
 * @property {string} created_at
 * @property {string | null} resolved_at
 * @property {string} first_response_state
 * @property {string} resolution_state
 * @property {number} elapsed_minutes resolution elapsed business minutes
 * @property {boolean} sla_met
 * @property {string} created_month first 7 characters of created_at (UTC)
 * @property {string} created_date first 10 characters of created_at
 */

/** Flattens one ticket of `api.tickets` into the facts the reports need. */
export function toTicketFacts(ticket) {
  return {
    ticket_id: ticket.ticket_id,
    status: ticket.status,
    priority: ticket.priority,
    assignee: ticket.assignee,
    escalation_level: ticket.escalation_level,
    created_at: ticket.created_at,
    resolved_at: ticket.resolved_at,
    first_response_state: ticket.first_response.state,
    resolution_state: ticket.resolution.state,
    elapsed_minutes: ticket.resolution.elapsed_minutes,
    sla_met: ticket.sla_met,
    created_month: ticket.created_at.slice(0, 7),
    created_date: ticket.created_at.slice(0, 10),
  };
}

/**
 * @param {object} api support api
 * @returns {{ tickets: (org: string, at: string) => TicketFacts[] }}
 */
export function createSupportReader(api) {
  return Object.freeze({
    tickets: (org, at) => api.tickets(org, at).map(toTicketFacts),
  });
}
