/**
 * The ticket record (§3.3), stored as plain JSON. Instants are kept as epoch
 * seconds; pauses as `[start, end | null]` pairs.
 */

/**
 * @typedef {object} TicketRecord
 * @property {string} ticket_id
 * @property {string} title
 * @property {string} requester
 * @property {string} priority
 * @property {string} status
 * @property {string | null} assignee
 * @property {string[]} tags
 * @property {number} escalation_level
 * @property {number} reopen_count
 * @property {number} created_at
 * @property {number} updated_at
 * @property {number | null} first_response_at
 * @property {number | null} resolved_at
 * @property {number | null} closed_at
 * @property {number | null} cancelled_at
 * @property {Array<[number, number | null]>} pauses
 * @property {object[]} comments
 * @property {Array<{ level: number, kind: string, reason: string, at: number }>} escalations
 * @property {boolean} auto_escalated
 */

/**
 * Creates a new ticket in status `new`.
 * @param {{ ticket_id: string, title: string, requester: string, priority: string, tags: string[] }} fields
 * @param {number} now epoch seconds
 * @returns {TicketRecord}
 */
export function createTicketRecord(fields, now) {
  return {
    ticket_id: fields.ticket_id,
    title: fields.title,
    requester: fields.requester,
    priority: fields.priority,
    status: 'new',
    assignee: null,
    tags: [...fields.tags],
    escalation_level: 0,
    reopen_count: 0,
    created_at: now,
    updated_at: now,
    first_response_at: null,
    resolved_at: null,
    closed_at: null,
    cancelled_at: null,
    pauses: [],
    comments: [],
    escalations: [],
    auto_escalated: false,
  };
}

/**
 * Marks the ticket as modified at `now`.
 * @param {TicketRecord} ticket
 * @param {number} now
 */
export function touchTicket(ticket, now) {
  ticket.updated_at = now;
}
