/**
 * JSONL export of events (§6.6 `jsonl`): one canonical event view per line, each followed by
 * `\n`; an empty export is the empty string.
 */
import { canonicalize } from '../chain/canonical-json.mjs';
import { toEventView } from './event-view.mjs';

/**
 * One JSONL line, without its terminator.
 * @param {AuditEvent} event
 * @returns {string}
 */
export function jsonlLine(event) {
  return canonicalize(toEventView(event));
}

/**
 * Whole JSONL content.
 * @param {AuditEvent[]} events
 * @returns {string}
 */
export function renderEventsJsonl(events) {
  return events.map((event) => `${jsonlLine(event)}\n`).join('');
}
