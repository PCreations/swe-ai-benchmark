/**
 * Escalations: manual (§8.8) and automatic on SLA breach (§8.9).
 */

import { renderSlaBlock } from '../format/sla-view.mjs';
import { SUPPORT_ERROR_CODES, refuseWhen } from '../shared/errors.mjs';
import { ticketsInIdOrder } from '../state/org-state.mjs';
import { AUTO_ESCALATION_REASON, applyEscalation, hasEscalationHeadroom } from '../tickets/escalation-ledger.mjs';
import { requireActive, requireTicket } from '../tickets/ticket-guards.mjs';
import { isActiveStatus } from '../tickets/ticket-vocabulary.mjs';
import { validateArguments } from '../validation/arguments-validator.mjs';
import { RUN_ESCALATIONS_SCHEMA } from '../validation/query-schemas.mjs';
import { ESCALATE_SCHEMA } from '../validation/ticket-schemas.mjs';

/**
 * `support.escalate`.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function escalateTicket(context, args) {
  const input = validateArguments(args, ESCALATE_SCHEMA);
  const orgState = context.orgState(input.org);
  const ticket = requireTicket(orgState, input.ticket_id);
  requireActive(ticket);
  refuseWhen(!hasEscalationHeadroom(ticket), SUPPORT_ERROR_CODES.RESOURCE_EXHAUSTED, 'max level');
  applyEscalation(ticket, 'manual', input.reason, context.now);
  context.commit(input.org, orgState);
  const sla = context.slaEvaluator(orgState).evaluate(ticket, context.now);
  return {
    ok: true,
    ticket_id: ticket.ticket_id,
    escalation_level: ticket.escalation_level,
    priority: ticket.priority,
    sla: renderSlaBlock(sla),
  };
}

/**
 * True when a ticket qualifies for automatic escalation at `now`.
 * @param {TicketRecord} ticket
 * @param {SlaEvaluator} evaluator
 * @param {number} now
 * @returns {boolean}
 */
export function qualifiesForAutoEscalation(ticket, evaluator, now) {
  if (!isActiveStatus(ticket.status) || ticket.auto_escalated || !hasEscalationHeadroom(ticket)) {
    return false;
  }
  return evaluator.evaluate(ticket, now).breached;
}

/**
 * `support.run_escalations`: at most one automatic escalation per ticket in
 * its whole life. The organisation is recorded only if a ticket changed.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function runEscalations(context, args) {
  const input = validateArguments(args, RUN_ESCALATIONS_SCHEMA);
  const orgState = context.orgState(input.org);
  const evaluator = context.slaEvaluator(orgState);
  const escalated = [];
  for (const ticket of ticketsInIdOrder(orgState)) {
    if (qualifiesForAutoEscalation(ticket, evaluator, context.now)) {
      applyEscalation(ticket, 'auto', AUTO_ESCALATION_REASON, context.now);
      escalated.push({
        ticket_id: ticket.ticket_id,
        escalation_level: ticket.escalation_level,
        priority: ticket.priority,
      });
    }
  }
  if (escalated.length > 0) {
    context.commit(input.org, orgState);
  }
  return { ok: true, escalated };
}
