/**
 * Explicit status change (§8.4).
 */

import { renderSlaBlock } from '../format/sla-view.mjs';
import { touchTicket } from '../tickets/ticket-record.mjs';
import { requireTicket } from '../tickets/ticket-guards.mjs';
import { applyStatusChange, assertExplicitTransition } from '../tickets/status-machine.mjs';
import { validateArguments } from '../validation/arguments-validator.mjs';
import { TRANSITION_SCHEMA } from '../validation/ticket-schemas.mjs';

/**
 * `support.transition`.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function transitionTicket(context, args) {
  const input = validateArguments(args, TRANSITION_SCHEMA);
  const orgState = context.orgState(input.org);
  const ticket = requireTicket(orgState, input.ticket_id);
  assertExplicitTransition(ticket, input.to);
  const from = ticket.status;
  applyStatusChange(ticket, input.to, context.now);
  touchTicket(ticket, context.now);
  context.commit(input.org, orgState);
  const sla = context.slaEvaluator(orgState).evaluate(ticket, context.now);
  return { ok: true, ticket_id: ticket.ticket_id, from, status: ticket.status, sla: renderSlaBlock(sla) };
}
