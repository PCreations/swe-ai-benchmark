/**
 * Manual and automatic escalation (§8.8, §8.9).
 */

import { raisedPriority } from './ticket-vocabulary.mjs';

/** Highest escalation level. */
export const MAX_ESCALATION_LEVEL = 3;

/** Reason recorded by automatic escalations. */
export const AUTO_ESCALATION_REASON = 'sla_breach';

/**
 * True when the ticket can still be escalated.
 * @param {TicketRecord} ticket
 * @returns {boolean}
 */
export function hasEscalationHeadroom(ticket) {
  return ticket.escalation_level < MAX_ESCALATION_LEVEL;
}

/**
 * Raises the escalation level and the priority, records the escalation.
 * The status is unchanged.
 * @param {TicketRecord} ticket
 * @param {'manual' | 'auto'} kind
 * @param {string} reason
 * @param {number} now
 */
export function applyEscalation(ticket, kind, reason, now) {
  ticket.escalation_level += 1;
  ticket.priority = raisedPriority(ticket.priority);
  ticket.escalations.push({ level: ticket.escalation_level, kind, reason, at: now });
  if (kind === 'auto') {
    ticket.auto_escalated = true;
  }
  ticket.updated_at = now;
}
