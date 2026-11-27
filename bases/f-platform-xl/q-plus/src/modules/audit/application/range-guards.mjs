/**
 * Range checks that follow the shape check.
 */
import { auditOutOfRange } from '../errors/audit-error.mjs';

/**
 * `OUT_OF_RANGE` when both instants are present and `from > to` (§5).
 * @param {{from?: string, to?: string}} filters
 */
export function ensureInstantRange(filters) {
  if (filters.from !== undefined && filters.to !== undefined && filters.from > filters.to) {
    throw auditOutOfRange('from is after to');
  }
}

/**
 * `OUT_OF_RANGE` when `from_seq > to_seq`.
 * @param {{from_seq: number, to_seq: number}} range
 */
export function ensureSeqRange(range) {
  if (range.from_seq > range.to_seq) {
    throw auditOutOfRange('from_seq is after to_seq');
  }
}
