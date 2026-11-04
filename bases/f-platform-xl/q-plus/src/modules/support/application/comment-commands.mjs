/**
 * Comments: adding (§8.6) and listing (§8.7).
 */

import { renderComment } from '../format/comment-view.mjs';
import { formatOptionalInstant } from '../time/instants.mjs';
import { SUPPORT_ERROR_CODES, refuseWhen } from '../shared/errors.mjs';
import { MAX_COMMENTS_PER_TICKET, appendComment, commentsWithVisibility } from '../tickets/comment-log.mjs';
import { requireNotTerminal, requireTicket } from '../tickets/ticket-guards.mjs';
import { validateArguments } from '../validation/arguments-validator.mjs';
import { COMMENT_SCHEMA, LIST_COMMENTS_SCHEMA } from '../validation/ticket-schemas.mjs';

/**
 * `support.comment`.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function addComment(context, args) {
  const input = validateArguments(args, COMMENT_SCHEMA);
  const orgState = context.orgState(input.org);
  const ticket = requireTicket(orgState, input.ticket_id);
  requireNotTerminal(ticket);
  const full = ticket.comments.length >= MAX_COMMENTS_PER_TICKET;
  refuseWhen(full, SUPPORT_ERROR_CODES.RESOURCE_EXHAUSTED, 'too many comments');
  const comment = appendComment(ticket, input, context.now);
  context.commit(input.org, orgState);
  return {
    ok: true,
    ticket_id: ticket.ticket_id,
    seq: comment.seq,
    status: ticket.status,
    first_response_at: formatOptionalInstant(ticket.first_response_at),
  };
}

/**
 * `support.list_comments`.
 * @param {OperationContext} context
 * @param {unknown} args
 * @returns {object}
 */
export function listComments(context, args) {
  const input = validateArguments(args, LIST_COMMENTS_SCHEMA);
  const ticket = requireTicket(context.orgState(input.org), input.ticket_id);
  const comments = commentsWithVisibility(ticket, input.visibility).map(renderComment);
  return { ok: true, ticket_id: ticket.ticket_id, comments };
}
