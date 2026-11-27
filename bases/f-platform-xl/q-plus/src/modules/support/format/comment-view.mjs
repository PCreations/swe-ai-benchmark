/**
 * Rendering of comments (§8.7).
 */

import { formatInstant } from '../time/instants.mjs';

/**
 * @param {CommentRecord} comment
 * @returns {object}
 */
export function renderComment(comment) {
  return {
    seq: comment.seq,
    author: comment.author,
    author_kind: comment.author_kind,
    visibility: comment.visibility,
    body: comment.body,
    at: formatInstant(comment.at),
  };
}
