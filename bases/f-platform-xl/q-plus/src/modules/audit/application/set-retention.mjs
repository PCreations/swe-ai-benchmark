/**
 * `audit.set_retention` (§6.9).
 */
import { retentionResponse } from '../format/governance-responses.mjs';
import { parseAuditArguments } from '../validation/argument-parser.mjs';
import { SET_RETENTION_SCHEMA } from '../validation/schemas/governance-schemas.mjs';

/**
 * Sets (or clears with `null`) the retention duration; no purge happens here.
 * @param {AuditStore} store
 * @param {unknown} args
 * @returns {object}
 */
export function setRetentionService(store, args) {
  const { org, days } = parseAuditArguments(args, SET_RETENTION_SCHEMA);
  const log = store.write(org);
  const previous = log.retentionDays;
  log.retentionDays = days;
  return retentionResponse(days, previous);
}
