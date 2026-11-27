/**
 * Idempotency comparison (§4.3): two events have the same content when actor, action, severity,
 * target type, target id and data (compared as values) are equal.
 */
import { canonicalize } from '../chain/canonical-json.mjs';
import { eventContentOf } from './audit-event.mjs';

/** Fields compared as strings. */
export const CONTENT_TEXT_FIELDS = Object.freeze(['actor', 'action', 'severity', 'target_type', 'target_id']);

/**
 * Data equality as values: same keys, same values, same types (canonical forms are equal).
 * @param {Record<string, unknown>} left
 * @param {Record<string, unknown>} right
 * @returns {boolean}
 */
export function sameDataValue(left, right) {
  return canonicalize(left) === canonicalize(right);
}

/**
 * Whether a stored event and a new input carry the same content.
 * @param {AuditEvent} existing
 * @param {EventInput} input
 * @returns {boolean}
 */
export function hasSameContent(existing, input) {
  const candidate = eventContentOf(input);
  return CONTENT_TEXT_FIELDS.every((field) => existing[field] === candidate[field])
    && sameDataValue(existing.data, candidate.data);
}
