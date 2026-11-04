/**
 * Seq-ordered pagination of `audit.query` (§6.4).
 */
import { formatQueryCursor } from '../validation/query-cursor.mjs';

/**
 * Events in the requested order (input is by increasing seq).
 * @param {AuditEvent[]} events
 * @param {'asc'|'desc'} order
 * @returns {AuditEvent[]}
 */
export function orderEvents(events, order) {
  return order === 'asc' ? [...events] : [...events].reverse();
}

/**
 * Whether an event lies strictly beyond a cursor seq in the given order.
 * @param {number} seq
 * @param {{order: string, seq: number}} cursor
 * @returns {boolean}
 */
export function isBeyondCursor(seq, cursor) {
  return cursor.order === 'asc' ? seq > cursor.seq : seq < cursor.seq;
}

/**
 * Cuts one page of ordered events.
 * @param {AuditEvent[]} ordered
 * @param {{order: 'asc'|'desc', limit: number, cursor?: {order: string, seq: number}}} request
 * @returns {{events: AuditEvent[], nextCursor: string|null}}
 */
export function pageOfEvents(ordered, request) {
  const remaining = request.cursor === undefined
    ? ordered
    : ordered.filter((event) => isBeyondCursor(event.seq, request.cursor));
  const events = remaining.slice(0, request.limit);
  const hasMore = remaining.length > events.length && events.length > 0;
  return {
    events,
    nextCursor: hasMore ? formatQueryCursor(request.order, events[events.length - 1].seq) : null,
  };
}
