/**
 * `audit.release_hold` (§6.12).
 */
import { auditNotFound } from '../errors/audit-error.mjs';
import { releaseHoldResponse } from '../format/governance-responses.mjs';
import { parseAuditArguments } from '../validation/argument-parser.mjs';
import { RELEASE_HOLD_SCHEMA } from '../validation/schemas/governance-schemas.mjs';

/**
 * Releases a legal hold; its identifier becomes free again.
 * @param {AuditStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function releaseHoldService(store, args) {
  const { org, hold_id: holdId } = parseAuditArguments(args, RELEASE_HOLD_SCHEMA);
  const log = store.read(org);
  if (!log.holds.has(holdId)) {
    throw auditNotFound(`hold ${holdId}`);
  }
  log.holds.delete(holdId);
  return releaseHoldResponse(holdId, log.holds.size);
}
