/**
 * Comments of a ticket (§3.4) and their side effects (§8.6).
 */

import { applyStatusChange } from './status-machine.mjs';

/** Maximum number of comments per ticket. */
export const MAX_COMMENTS_PER_TICKET = 200;

/**
 * @typedef {object} CommentRecord
 * @property {number} seq
 * @property {string} author
 * @property {string} author_kind
 * @property {string} visibility
 * @property {string} body
 * @property {number} at
 */

/**
 * True when the comment is a public answer from an agent.
 * @param {{ author_kind: string, visibility: string }} comment
 * @returns {boolean}
 */
export function isPublicAgentAnswer(comment) {
  return comment.author_kind === 'agent' && comment.visibility === 'public';
}

/**
 * True when a requester comment reopens the ticket (status pending/resolved).
 * @param {{ author_kind: string }} comment
 * @param {string} status
 * @returns {boolean}
 */
export function reopensTicket(comment, status) {
  return comment.author_kind === 'requester' && (status === 'pending' || status === 'resolved');
}

/**
 * Appends a comment and applies its effects, in the documented order.
 * @param {TicketRecord} ticket
 * @param {{ author: string, author_kind: string, visibility: string, body: string }} input
 * @param {number} now
 * @returns {CommentRecord}
 */
export function appendComment(ticket, input, now) {
  const comment = {
    seq: ticket.comments.length + 1,
    author: input.author,
    author_kind: input.author_kind,
    visibility: input.visibility,
    body: input.body,
    at: now,
  };
  ticket.comments.push(comment);
  if (isPublicAgentAnswer(comment) && ticket.first_response_at === null) {
    ticket.first_response_at = now;
  }
  if (reopensTicket(comment, ticket.status)) {
    applyStatusChange(ticket, 'open', now);
  }
  ticket.updated_at = now;
  return comment;
}

/**
 * Comments in `seq` order, optionally filtered on visibility.
 * @param {TicketRecord} ticket
 * @param {string | undefined} visibility
 * @returns {CommentRecord[]}
 */
export function commentsWithVisibility(ticket, visibility) {
  const all = [...ticket.comments].sort((x, y) => x.seq - y.seq);
  return visibility === undefined ? all : all.filter((comment) => comment.visibility === visibility);
}
